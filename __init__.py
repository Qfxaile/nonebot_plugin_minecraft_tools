from __future__ import annotations

import asyncio
import json
import re
import string
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from nonebot import get_bots, get_driver, logger, on_message, on_type
from nonebot.adapters.minecraft import (
    Bot as MinecraftBot,
    PlayerCommandEvent,
    PlayerJoinEvent,
    PlayerQuitEvent,
)
from nonebot.adapters.onebot.v11 import Bot as OneBotV11Bot
from nonebot.adapters.onebot.v11 import GroupMessageEvent
from nonebot.adapters.onebot.v11.permission import GROUP
from nonebot.plugin import PluginMetadata


__plugin_meta__ = PluginMetadata(
    name="Minecraft Tools",
    description="连接 Minecraft 鹊桥服务与 QQ，提供命令翻译和玩家状态监控。",
    usage=(
        "配置 MINECRAFT_TOOL_TARGETS 后自动推送玩家加入、退出通知；"
        "在目标 QQ 群发送 /MC状态 可查询在线人数和玩家名单。"
    ),
)


PLUGIN_DIR = Path(__file__).parent
TRANSLATIONS_FILE = PLUGIN_DIR / "command_translations.json"

CONFIG_KEY_TARGETS = "minecraft_tool_targets"
CONFIG_KEY_FILE = "minecraft_tool_config"
CONFIG_KEY_MONITOR_ENABLED = "minecraft_monitor_enabled"
CONFIG_KEY_POLL_INTERVAL = "minecraft_poll_interval"

DEFAULT_POLL_INTERVAL = 5.0
MIN_POLL_INTERVAL = 1.0

LEGACY_CONFIG_KEY_TARGETS = "mc_command_forward_targets"
LEGACY_CONFIG_KEY_FILE = "mc_command_forward_config"

PLAYER_COUNT_PATTERNS = (
    re.compile(
        r"There are\s+(?P<count>\d+)\s+of a max of\s+\d+\s+players online",
        re.IGNORECASE,
    ),
    re.compile(r"当前有\s*(?P<count>\d+)\s*名玩家在线"),
    re.compile(r"在线玩家(?:数量)?[：:]?\s*(?P<count>\d+)"),
)
MINECRAFT_COLOR_CODE = re.compile(r"§[0-9A-FK-OR]", re.IGNORECASE)


@dataclass
class ServerPlayerState:
    """保存单个 Minecraft 服务器的玩家状态。"""

    available: bool = False
    online_count: int = 0
    players: set[str] = field(default_factory=set)
    names_complete: bool = False
    initialized: bool = False


SERVER_STATES: dict[str, ServerPlayerState] = {}
POLL_STATES: dict[str, ServerPlayerState] = {}
GROUP_MESSAGE_QUEUES: dict[int, asyncio.Queue[str]] = {}
GROUP_MESSAGE_WORKERS: dict[int, asyncio.Task[None]] = {}
MONITOR_TASK: asyncio.Task[None] | None = None


def _parse_group_ids(value: Any) -> list[int]:
    """将单个服务器配置的群号整理为不重复的整数列表。"""
    if value is None:
        return []

    raw_group_ids = value if isinstance(value, (list, tuple, set)) else [value]
    group_ids: list[int] = []

    for raw_group_id in raw_group_ids:
        try:
            group_id = int(raw_group_id)
        except (TypeError, ValueError):
            logger.warning(f"忽略无效的 QQ 群号配置: {raw_group_id!r}")
            continue

        if group_id not in group_ids:
            group_ids.append(group_id)

    return group_ids


def _parse_targets(raw_targets: Any) -> dict[str, list[int]]:
    """解析服务器名称到 QQ 群号列表的映射。"""
    if not raw_targets:
        return {}

    if isinstance(raw_targets, str):
        try:
            raw_targets = json.loads(raw_targets)
        except json.JSONDecodeError as exc:
            logger.error(f"MINECRAFT_TOOL_TARGETS 不是合法 JSON: {exc}")
            return {}

    if not isinstance(raw_targets, dict):
        logger.error("MINECRAFT_TOOL_TARGETS 必须是 JSON 对象或字典")
        return {}

    targets: dict[str, list[int]] = {}
    for raw_server_name, raw_group_ids in raw_targets.items():
        server_name = str(raw_server_name).strip()
        if not server_name:
            logger.warning("忽略空服务器名的 Minecraft 工具配置")
            continue

        group_ids = _parse_group_ids(raw_group_ids)
        if group_ids:
            targets[server_name] = group_ids

    return targets


def _load_targets_from_file(config_file: str | Path | None) -> dict[str, list[int]]:
    """从独立 JSON 文件读取服务器到群号的映射。"""
    if not config_file:
        return {}

    path = Path(config_file)
    if not path.is_absolute():
        path = Path.cwd() / path

    if not path.exists():
        logger.warning(f"Minecraft 工具配置文件不存在: {path}")
        return {}

    try:
        with path.open("r", encoding="utf-8") as file:
            data = json.load(file)
    except (OSError, json.JSONDecodeError) as exc:
        logger.error(f"读取 Minecraft 工具配置文件失败: {exc}")
        return {}

    return _parse_targets(data)


def load_targets() -> dict[str, list[int]]:
    """读取新配置，并兼容原 MC 命令转发配置项。"""
    config = get_driver().config
    config_file = getattr(config, CONFIG_KEY_FILE, None) or getattr(
        config, LEGACY_CONFIG_KEY_FILE, None
    )
    file_targets = _load_targets_from_file(config_file)
    if file_targets:
        return file_targets

    raw_targets = getattr(config, CONFIG_KEY_TARGETS, None) or getattr(
        config, LEGACY_CONFIG_KEY_TARGETS, None
    )
    return _parse_targets(raw_targets)


def monitor_enabled() -> bool:
    """返回玩家监控是否启用，默认启用。"""
    raw_value = getattr(get_driver().config, CONFIG_KEY_MONITOR_ENABLED, True)
    if isinstance(raw_value, str):
        return raw_value.strip().lower() not in {"0", "false", "no", "off"}
    return bool(raw_value)


def get_poll_interval() -> float:
    """读取轮询间隔，非法配置回退到默认值。"""
    raw_value = getattr(
        get_driver().config,
        CONFIG_KEY_POLL_INTERVAL,
        DEFAULT_POLL_INTERVAL,
    )
    try:
        interval = float(raw_value)
    except (TypeError, ValueError):
        logger.warning(
            f"MINECRAFT_POLL_INTERVAL 配置无效: {raw_value!r}，"
            f"使用默认值 {DEFAULT_POLL_INTERVAL:g} 秒"
        )
        return DEFAULT_POLL_INTERVAL

    if interval < MIN_POLL_INTERVAL:
        logger.warning(
            f"MINECRAFT_POLL_INTERVAL 不能小于 {MIN_POLL_INTERVAL:g} 秒，"
            f"使用 {MIN_POLL_INTERVAL:g} 秒"
        )
        return MIN_POLL_INTERVAL
    return interval


def get_target_group_ids(
    targets: dict[str, list[int]], server_name: str
) -> list[int]:
    """获取指定服务器和通配配置对应的目标群。"""
    group_ids: list[int] = []
    for candidate_server in (server_name, "*"):
        for group_id in targets.get(candidate_server, []):
            if group_id not in group_ids:
                group_ids.append(group_id)
    return group_ids


def load_command_translations() -> dict[str, str]:
    """读取命令中文翻译映射。"""
    try:
        with TRANSLATIONS_FILE.open("r", encoding="utf-8") as file:
            raw_translations = json.load(file)
    except (OSError, json.JSONDecodeError) as exc:
        logger.error(f"读取 MC 命令翻译文件失败: {exc}")
        return {}

    if not isinstance(raw_translations, dict):
        logger.error("MC 命令翻译文件必须是 JSON 对象")
        return {}

    translations: dict[str, str] = {}
    for raw_command, raw_description in raw_translations.items():
        command = str(raw_command).strip().lower().lstrip("/")
        description = str(raw_description).strip()
        if command and description:
            translations[command] = description
    return translations


def _format_translation_template(template: str, words: list[str]) -> str | None:
    """用完整命令词序号填充翻译模板，参数不足时返回 None。"""
    formatter = string.Formatter()
    field_names = [
        field_name
        for _, field_name, _, _ in formatter.parse(template)
        if field_name is not None and field_name != ""
    ]

    try:
        indexes = [int(field_name) for field_name in field_names]
    except ValueError:
        logger.warning(f"命令翻译模板包含不支持的占位符: {template}")
        return None

    if any(index < 0 or index >= len(words) for index in indexes):
        return None
    return template.format(*words)


def translate_command(command: str, translations: dict[str, str]) -> str | None:
    """按最长命令前缀匹配中文模板。"""
    normalized_command = command.strip().lower().lstrip("/")
    if not normalized_command:
        return None

    words = command.strip().lstrip("/").split()
    for command_prefix in sorted(translations, key=len, reverse=True):
        if (
            normalized_command == command_prefix
            or normalized_command.startswith(f"{command_prefix} ")
        ):
            return _format_translation_template(translations[command_prefix], words)
    return None


def format_command_message(event: PlayerCommandEvent) -> str:
    """优先显示中文命令说明，无法匹配时回退到原始命令。"""
    player_name = event.player.nickname
    raw_command = event.command.strip()
    command = raw_command[1:] if raw_command.startswith("/") else raw_command
    translated_command = translate_command(command, load_command_translations())
    command_text = translated_command or f"/{command}"
    return f"[MC命令] {player_name} 执行了：{command_text}"


def _get_onebot() -> OneBotV11Bot | None:
    """获取当前连接的 OneBot V11 实例。"""
    return next(
        (bot for bot in get_bots().values() if isinstance(bot, OneBotV11Bot)),
        None,
    )


def _get_minecraft_bots() -> list[MinecraftBot]:
    """获取所有已连接的 Minecraft 服务器实例。"""
    return [
        bot for bot in get_bots().values() if isinstance(bot, MinecraftBot)
    ]


def _find_minecraft_bot(server_name: str) -> MinecraftBot | None:
    """按服务器名查找 Minecraft Bot，单服环境下允许自动匹配。"""
    minecraft_bots = _get_minecraft_bots()
    for bot in minecraft_bots:
        if bot.self_id == server_name:
            return bot
    if len(minecraft_bots) == 1:
        return minecraft_bots[0]
    return None


async def _send_group_message(group_id: int, message: str) -> bool:
    """尝试向指定 QQ 群发送一次消息，并返回是否成功。"""
    onebot = _get_onebot()
    if onebot is None:
        return False

    try:
        await onebot.send_group_msg(group_id=group_id, message=message)
    except Exception as exc:
        logger.debug(f"发送 Minecraft 消息到 QQ 群 {group_id} 失败: {exc}")
        return False
    return True


async def _group_message_worker(
    group_id: int,
    message_queue: asyncio.Queue[str],
) -> None:
    """按入队顺序发送群消息，失败时持续重试当前消息。"""
    while True:
        message = await message_queue.get()
        failed_attempts = 0
        try:
            while not await _send_group_message(group_id, message):
                failed_attempts += 1
                if failed_attempts == 1 or failed_attempts % 12 == 0:
                    logger.warning(
                        f"Minecraft 消息发送到 QQ 群 {group_id} 失败，"
                        f"将在 {get_poll_interval():g} 秒后继续重试"
                    )
                await asyncio.sleep(get_poll_interval())
        finally:
            message_queue.task_done()


def _ensure_group_message_worker(group_id: int) -> asyncio.Queue[str]:
    """确保目标群存在唯一的可靠发送队列和后台任务。"""
    message_queue = GROUP_MESSAGE_QUEUES.setdefault(group_id, asyncio.Queue())
    worker = GROUP_MESSAGE_WORKERS.get(group_id)
    if worker is None or worker.done():
        GROUP_MESSAGE_WORKERS[group_id] = asyncio.create_task(
            _group_message_worker(group_id, message_queue),
            name=f"minecraft-message-worker-{group_id}",
        )
    return message_queue


async def _broadcast_to_targets(server_name: str, message: str) -> None:
    """将消息加入服务器对应目标群的可靠发送队列。"""
    group_ids = get_target_group_ids(load_targets(), server_name)
    if not group_ids:
        logger.debug(f"服务器 {server_name} 未配置 Minecraft 工具目标群")
        return

    for group_id in group_ids:
        await _ensure_group_message_worker(group_id).put(message)


def _parse_list_response(response: str) -> tuple[int | None, set[str], bool]:
    """解析常见服务端 `list` 命令输出。"""
    text = MINECRAFT_COLOR_CODE.sub("", response).strip()
    online_count: int | None = None

    for pattern in PLAYER_COUNT_PATTERNS:
        match = pattern.search(text)
        if match:
            online_count = int(match.group("count"))
            break

    names_text = ""
    for separator in ("：", ":"):
        if separator in text:
            names_text = text.rsplit(separator, 1)[1].strip()
            break

    players = {
        name.strip()
        for name in re.split(r"[,，]", names_text)
        if name.strip()
    }

    if online_count == 0:
        return 0, set(), True

    names_complete = online_count is not None and len(players) == online_count
    return online_count, players, names_complete


def _update_state_from_event(
    event: PlayerCommandEvent | PlayerJoinEvent | PlayerQuitEvent,
) -> ServerPlayerState:
    """Minecraft 事件到达时记录服务器连接状态。"""
    state = SERVER_STATES.setdefault(event.server_name, ServerPlayerState())
    state.available = True
    return state


async def sync_server_state(
    bot: MinecraftBot,
    server_name: str,
    *,
    refresh_names: bool,
) -> ServerPlayerState:
    """通过已连接的 Minecraft Bot 和 RCON 同步服务器状态。"""
    state = SERVER_STATES.setdefault(server_name, ServerPlayerState())
    state.available = True

    if refresh_names:
        try:
            response = await bot.send_rcon_command(command="list")
            count, players, names_complete = _parse_list_response(str(response))
            if count is not None:
                state.online_count = count
            if names_complete or players:
                state.players = players
            state.names_complete = names_complete
        except Exception as exc:
            logger.debug(f"服务器 {server_name} 无法通过 list 同步玩家名单: {exc}")

    state.online_count = max(state.online_count, len(state.players))
    state.initialized = True
    return state


def _format_player_names(state: ServerPlayerState) -> str:
    """格式化玩家名单，并明确标识名单是否完整。"""
    if not state.players:
        return "暂无玩家在线" if state.online_count == 0 else "名单同步中"

    names = ", ".join(sorted(state.players, key=str.casefold))
    if not state.names_complete:
        return f"{names}（已知名单）"
    return names


def format_status_card(state: ServerPlayerState) -> str:
    """生成用于手动查询的状态卡片。"""
    lines = [
        "🟢 服务可用" if state.available else "🔴 服务无法连接",
    ]
    if state.available:
        lines.extend(
            (
                f"👥 当前在线：{state.online_count} 人",
                f"🎲 玩家：{_format_player_names(state)}",
            )
        )
    return "\n".join(lines)


def format_change_card(
    state: ServerPlayerState,
    player_name: str,
    joined: bool,
) -> str:
    """生成玩家加入或退出时的通知卡片。"""
    change = (
        f"📈 {player_name} 加入了服务器"
        if joined
        else f"📉 {player_name} 离开了服务器"
    )
    return "\n".join(
        (
            change,
            f"👥 当前在线：{state.online_count} 人",
            f"🎲 玩家：{_format_player_names(state)}",
        )
    )


def _copy_server_state(state: ServerPlayerState) -> ServerPlayerState:
    """复制状态快照，供轮询前后比较使用。"""
    return ServerPlayerState(
        available=state.available,
        online_count=state.online_count,
        players=set(state.players),
        names_complete=state.names_complete,
        initialized=state.initialized,
    )


def _remember_event_state(
    server_name: str,
    state: ServerPlayerState,
) -> None:
    """事件通知已入队后同步轮询基线，避免下一次轮询重复通知。"""
    previous_poll_state = POLL_STATES.get(server_name)
    if previous_poll_state is None or previous_poll_state.available:
        POLL_STATES[server_name] = _copy_server_state(state)


def _poll_state_changed(
    previous: ServerPlayerState,
    current: ServerPlayerState,
) -> bool:
    """判断服务可用性、在线人数或玩家名单是否发生变化。"""
    return (
        previous.available != current.available
        or previous.online_count != current.online_count
        or previous.players != current.players
    )


def format_poll_change_card(
    previous: ServerPlayerState,
    current: ServerPlayerState,
) -> str:
    """生成轮询发现状态变化时的通知卡片。"""
    if not current.available:
        return "🔴 Minecraft 服务连接失效"

    if not previous.available:
        title_lines = ["🟢 Minecraft 服务已恢复"]
    else:
        joined_players = current.players - previous.players
        left_players = previous.players - current.players
        title_lines: list[str] = []
        if joined_players:
            names = "、".join(sorted(joined_players, key=str.casefold))
            title_lines.append(f"📈 {names} 加入了服务器")
        if left_players:
            names = "、".join(sorted(left_players, key=str.casefold))
            title_lines.append(f"📉 {names} 离开了服务器")
        if not title_lines:
            title_lines.append(
                "🔄 在线人数发生变化："
                f"{previous.online_count} → {current.online_count}"
            )

    return "\n".join(
        (
            *title_lines,
            f"👥 当前在线：{current.online_count} 人",
            f"🎲 玩家：{_format_player_names(current)}",
        )
    )


def _monitored_server_names() -> list[str]:
    """汇总显式配置、当前连接和历史已知的服务器名称。"""
    server_names = [name for name in load_targets() if name != "*"]
    for server_name in (
        [bot.self_id for bot in _get_minecraft_bots()] + list(SERVER_STATES)
    ):
        if server_name not in server_names:
            server_names.append(server_name)
    return server_names


async def poll_server_state(server_name: str) -> ServerPlayerState:
    """主动轮询单个服务器，并在状态变化时加入通知队列。"""
    state = SERVER_STATES.setdefault(server_name, ServerPlayerState())
    previous = _copy_server_state(
        POLL_STATES.get(server_name, ServerPlayerState())
    )
    bot = _find_minecraft_bot(server_name)

    if bot is None:
        state.available = False
        state.initialized = True
    else:
        try:
            response = await bot.send_rcon_command(command="list")
            count, players, names_complete = _parse_list_response(str(response))
            if count is None:
                raise ValueError("无法从 list 命令输出解析在线人数")
        except Exception as exc:
            state.available = False
            state.initialized = True
            logger.debug(f"轮询 Minecraft 服务器 {server_name} 失败: {exc}")
        else:
            state.available = True
            state.online_count = count
            state.players = players
            state.names_complete = names_complete
            state.initialized = True

    if not previous.initialized:
        # 首次成功轮询只建立基线；首次即失效则需要主动告警一次。
        if not state.available:
            await _broadcast_to_targets(
                server_name,
                format_poll_change_card(previous, state),
            )
        POLL_STATES[server_name] = _copy_server_state(state)
        return state

    if _poll_state_changed(previous, state):
        await _broadcast_to_targets(
            server_name,
            format_poll_change_card(previous, state),
        )
    POLL_STATES[server_name] = _copy_server_state(state)
    return state


async def poll_all_servers_once() -> None:
    """轮询全部目标服务器，单服异常不会影响其他服务器。"""
    for server_name in _monitored_server_names():
        try:
            await poll_server_state(server_name)
        except Exception:
            logger.exception(f"轮询 Minecraft 服务器 {server_name} 时出现未预期错误")


async def _monitor_loop() -> None:
    """按配置间隔持续轮询 Minecraft 服务状态。"""
    while True:
        await asyncio.sleep(get_poll_interval())
        if monitor_enabled():
            await poll_all_servers_once()


def _servers_for_group(group_id: int) -> list[str]:
    """获取当前 QQ 群有权查询的服务器名称。"""
    targets = load_targets()
    server_names = [
        server_name
        for server_name, group_ids in targets.items()
        if server_name != "*" and group_id in group_ids
    ]

    if group_id in targets.get("*", []):
        connected_names = [bot.self_id for bot in _get_minecraft_bots()]
        known_names = list(SERVER_STATES)
        for server_name in connected_names + known_names:
            if server_name not in server_names:
                server_names.append(server_name)
    return server_names


def _group_has_target_config(group_id: int) -> bool:
    """判断 QQ 群是否出现在任意 Minecraft 目标配置中。"""
    return any(group_id in group_ids for group_ids in load_targets().values())


def _mc_status_rule(event: GroupMessageEvent) -> bool:
    """识别 MC 状态查询，并优先于 mcqq 的普通消息转发处理。"""
    return event.get_plaintext().strip().casefold() == "/mc状态".casefold()


@get_driver().on_startup
async def start_minecraft_monitor() -> None:
    """启动 Minecraft 状态轮询任务。"""
    global MONITOR_TASK
    if MONITOR_TASK is None or MONITOR_TASK.done():
        MONITOR_TASK = asyncio.create_task(
            _monitor_loop(),
            name="minecraft-state-monitor",
        )
        logger.info(
            f"Minecraft 状态轮询已启动，间隔 {get_poll_interval():g} 秒"
        )


@get_driver().on_shutdown
async def stop_minecraft_background_tasks() -> None:
    """停止轮询和可靠发送后台任务。"""
    global MONITOR_TASK
    tasks = [
        task
        for task in (MONITOR_TASK, *GROUP_MESSAGE_WORKERS.values())
        if task is not None and not task.done()
    ]
    for task in tasks:
        task.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)

    MONITOR_TASK = None
    GROUP_MESSAGE_WORKERS.clear()
    GROUP_MESSAGE_QUEUES.clear()


mc_command_matcher = on_type(PlayerCommandEvent, priority=4, block=False)
mc_join_matcher = on_type(PlayerJoinEvent, priority=3, block=True)
mc_quit_matcher = on_type(PlayerQuitEvent, priority=3, block=True)
mc_status_matcher = on_message(
    rule=_mc_status_rule,
    permission=GROUP,
    priority=1,
    block=True,
)


@mc_command_matcher.handle()
async def handle_player_command(event: PlayerCommandEvent):
    """翻译并转发 Minecraft 玩家执行的命令。"""
    _update_state_from_event(event)
    await _broadcast_to_targets(event.server_name, format_command_message(event))


@mc_join_matcher.handle()
async def handle_player_join(bot: MinecraftBot, event: PlayerJoinEvent):
    """记录玩家加入事件并推送状态变化。"""
    if not monitor_enabled():
        return

    event_state = _update_state_from_event(event)
    state = await sync_server_state(
        bot,
        event.server_name,
        refresh_names=not event_state.initialized,
    )
    player_was_known = event.player.nickname in state.players
    state.players.add(event.player.nickname)

    if not player_was_known:
        if state.names_complete:
            state.online_count = len(state.players)
        else:
            state.online_count = max(state.online_count + 1, len(state.players))
    state.names_complete = len(state.players) == state.online_count

    message = format_change_card(
        state,
        event.player.nickname,
        joined=True,
    )
    _remember_event_state(event.server_name, state)
    await _broadcast_to_targets(event.server_name, message)


@mc_quit_matcher.handle()
async def handle_player_quit(bot: MinecraftBot, event: PlayerQuitEvent):
    """记录玩家退出事件并推送状态变化。"""
    if not monitor_enabled():
        return

    event_state = _update_state_from_event(event)
    was_initialized = event_state.initialized
    state = await sync_server_state(
        bot,
        event.server_name,
        refresh_names=not was_initialized,
    )
    state.players.discard(event.player.nickname)

    if was_initialized:
        if state.names_complete:
            state.online_count = len(state.players)
        else:
            state.online_count = max(state.online_count - 1, len(state.players))
    else:
        state.online_count = max(state.online_count, len(state.players))
    if state.online_count == 0:
        state.players.clear()
    state.names_complete = len(state.players) == state.online_count

    message = format_change_card(
        state,
        event.player.nickname,
        joined=False,
    )
    _remember_event_state(event.server_name, state)
    await _broadcast_to_targets(event.server_name, message)


@mc_status_matcher.handle()
async def handle_mc_status(event: GroupMessageEvent):
    """在配置的 QQ 群中查询服务器当前玩家状态。"""
    server_names = _servers_for_group(event.group_id)
    if not server_names:
        if _group_has_target_config(event.group_id):
            await mc_status_matcher.finish("🔴 当前没有已连接的鹊桥服务器。")
        await mc_status_matcher.finish(
            "⚠️ 当前群未配置 Minecraft 服务器，请检查 MINECRAFT_TOOL_TARGETS。"
        )

    cards: list[str] = []
    for server_name in server_names:
        bot = _find_minecraft_bot(server_name)
        if bot is None:
            cards.append(
                "\n".join(
                    (
                        "🔴 服务无法连接",
                    )
                )
            )
            continue

        state = await sync_server_state(bot, server_name, refresh_names=True)
        cards.append(format_status_card(state))

    await mc_status_matcher.finish("\n\n".join(cards))

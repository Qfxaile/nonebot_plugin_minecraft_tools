from __future__ import annotations

import asyncio
import re
from collections.abc import Awaitable, Callable
from typing import Any

from nonebot import logger, on_message, on_type
from nonebot.adapters.minecraft import (
    Bot as MinecraftBot,
    PlayerCommandEvent,
    PlayerJoinEvent,
    PlayerQuitEvent,
)
from nonebot.adapters.onebot.v11 import GroupMessageEvent
from nonebot.adapters.onebot.v11 import MessageSegment
from nonebot.adapters.onebot.v11.permission import GROUP

from .bots import find_minecraft_bot, get_minecraft_bots, sync_server_state
from .config import load_targets, monitor_enabled
from .formatters import (
    format_change_card,
    format_command_message,
    format_duration,
    format_status_card,
)
from .messages import broadcast_to_targets
from .monitor import remember_event_state
from .playtime import (
    end_session,
    get_playtime,
    get_playtimes,
    get_servers,
    start_session,
)
from .playtime_cards import (
    PlaytimeCardSection,
    build_playtime_card_player,
    render_playtime_card,
)
from .state import PLAYER_QUIT_EVENTS, SERVER_STATES, ServerPlayerState


BroadcastMessage = Callable[[str, str], Awaitable[None]]
MonitorEnabled = Callable[[], bool]


def update_state_from_event(
    event: PlayerCommandEvent | PlayerJoinEvent | PlayerQuitEvent,
) -> ServerPlayerState:
    """Minecraft 事件到达时记录服务器连接状态。"""

    state = SERVER_STATES.setdefault(event.server_name, ServerPlayerState())
    state.available = True
    return state


def servers_for_group(group_id: int) -> list[str]:
    """获取当前 QQ 群有权查询的服务器名称。"""

    targets = load_targets()
    server_names = [
        server_name
        for server_name, group_ids in targets.items()
        if server_name != "*" and group_id in group_ids
    ]

    if group_id in targets.get("*", []):
        known_server_names = [bot.self_id for bot in get_minecraft_bots()]
        known_server_names.extend(SERVER_STATES)
        try:
            known_server_names.extend(get_servers())
        except Exception:
            logger.exception("读取 Minecraft 游玩时长服务器列表失败")
        for server_name in known_server_names:
            if server_name not in server_names:
                server_names.append(server_name)
    return server_names


def group_has_target_config(group_id: int) -> bool:
    """判断 QQ 群是否出现在任意 Minecraft 目标配置中。"""

    return any(group_id in group_ids for group_ids in load_targets().values())


def mc_status_rule(event: GroupMessageEvent) -> bool:
    """识别 MC 状态查询，并优先于 mcqq 的普通消息转发处理。"""

    return event.get_plaintext().strip().casefold() == "/mc状态".casefold()


mc_command_matcher = on_type(PlayerCommandEvent, priority=4, block=False)
mc_join_matcher = on_type(PlayerJoinEvent, priority=3, block=True)
mc_quit_matcher = on_type(PlayerQuitEvent, priority=3, block=True)
mc_status_matcher = on_message(
    rule=mc_status_rule,
    permission=GROUP,
    priority=1,
    block=True,
)


def mc_playtime_rule(event: GroupMessageEvent) -> bool:
    """识别游玩时长查询命令。"""

    text = event.get_plaintext().strip()
    return bool(
        re.fullmatch(
            r"/(?:本次|今日|本周|本月|总)MC时长|/MC时长(?:\s+.+)?",
            text,
            flags=re.IGNORECASE,
        )
    )


mc_playtime_matcher = on_message(
    rule=mc_playtime_rule,
    permission=GROUP,
    priority=1,
    block=True,
)


async def process_player_command(
    event: PlayerCommandEvent,
    *,
    broadcast: BroadcastMessage = broadcast_to_targets,
) -> None:
    """翻译并转发 Minecraft 玩家执行的命令。"""

    update_state_from_event(event)
    await broadcast(event.server_name, format_command_message(event))


async def process_player_join(
    bot: MinecraftBot,
    event: PlayerJoinEvent,
    *,
    is_monitor_enabled: MonitorEnabled = monitor_enabled,
    broadcast: BroadcastMessage = broadcast_to_targets,
) -> None:
    """记录玩家加入事件并推送状态变化。"""

    if not is_monitor_enabled():
        return

    event_state = update_state_from_event(event)
    state = await sync_server_state(
        bot,
        event.server_name,
        refresh_names=not event_state.initialized,
    )
    try:
        await asyncio.to_thread(
            start_session,
            event.server_name,
            event.player.nickname,
        )
    except Exception:
        logger.exception(f"记录玩家 {event.player.nickname} 上线时间失败")
    player_was_known = event.player.nickname in state.players
    state.players.add(event.player.nickname)

    if not player_was_known:
        if state.names_complete:
            state.online_count = len(state.players)
        else:
            state.online_count = max(state.online_count + 1, len(state.players))
    state.names_complete = len(state.players) == state.online_count
    PLAYER_QUIT_EVENTS.setdefault(event.server_name, set()).discard(
        event.player.nickname
    )

    remember_event_state(event.server_name, state)
    await broadcast(
        event.server_name,
        format_change_card(state, event.player.nickname, joined=True),
    )


async def process_player_quit(
    bot: MinecraftBot,
    event: PlayerQuitEvent,
    *,
    is_monitor_enabled: MonitorEnabled = monitor_enabled,
    broadcast: BroadcastMessage = broadcast_to_targets,
) -> None:
    """记录玩家退出事件并推送状态变化。"""

    if not is_monitor_enabled():
        return

    event_state = update_state_from_event(event)
    was_initialized = event_state.initialized
    state = await sync_server_state(
        bot,
        event.server_name,
        refresh_names=not was_initialized,
    )
    try:
        session_duration = await asyncio.to_thread(
            end_session,
            event.server_name,
            event.player.nickname,
        )
    except Exception:
        session_duration = None
        logger.exception(f"记录玩家 {event.player.nickname} 下线时间失败")

    quit_events = PLAYER_QUIT_EVENTS.setdefault(event.server_name, set())
    if (
        event.player.nickname in quit_events
        and event.player.nickname not in state.players
    ):
        remember_event_state(event.server_name, state)
        return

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
    quit_events.add(event.player.nickname)

    remember_event_state(event.server_name, state)
    await broadcast(
        event.server_name,
        format_change_card(
            state,
            event.player.nickname,
            joined=False,
            session_duration=session_duration,
        ),
    )


@mc_command_matcher.handle()
async def handle_player_command(event: PlayerCommandEvent) -> None:
    """接收 NoneBot 命令事件并交给业务处理函数。"""

    await process_player_command(event)


@mc_join_matcher.handle()
async def handle_player_join(bot: MinecraftBot, event: PlayerJoinEvent) -> None:
    """接收 NoneBot 玩家加入事件并交给业务处理函数。"""

    await process_player_join(bot, event)


@mc_quit_matcher.handle()
async def handle_player_quit(bot: MinecraftBot, event: PlayerQuitEvent) -> None:
    """接收 NoneBot 玩家退出事件并交给业务处理函数。"""

    await process_player_quit(bot, event)


@mc_status_matcher.handle()
async def handle_mc_status(event: GroupMessageEvent) -> Any:
    """在配置的 QQ 群中查询服务器当前玩家状态。"""

    server_names = await asyncio.to_thread(servers_for_group, event.group_id)
    if not server_names:
        if group_has_target_config(event.group_id):
            await mc_status_matcher.finish("🔴 当前没有已连接的鹊桥服务器。")
        await mc_status_matcher.finish(
            "⚠️ 当前群未配置 Minecraft 服务器，请检查 MINECRAFT_TOOL_TARGETS。"
        )

    cards: list[str] = []
    for server_name in server_names:
        bot = find_minecraft_bot(server_name)
        if bot is None:
            cards.append("🔴 服务无法连接")
            continue
        state = await sync_server_state(bot, server_name, refresh_names=True)
        cards.append(format_status_card(state))

    await mc_status_matcher.finish("\n\n".join(cards))


def _playtime_message(
    server_name: str,
    player_name: str,
    *,
    period: str | None,
) -> str:
    stats = get_playtime(server_name, player_name)
    return _playtime_message_from_stats(player_name, stats, period=period)


def _playtime_message_from_stats(
    player_name: str,
    stats: dict[str, Any],
    *,
    period: str | None,
) -> str:
    """将已经读取的时长统计格式化为文字，避免图片和文字重复查询数据库。"""

    if period is not None:
        return f"{player_name}：{format_duration(float(stats[period]))}"
    return "\n".join(
        (
            f"🎮 {player_name}",
            f"本次在线时长：{format_duration(float(stats['current']))}"
            + ("（在线中）" if stats["online"] else ""),
            f"今日总时长：{format_duration(float(stats['today']))}",
            f"本周总时长：{format_duration(float(stats['week']))}",
            f"本月总时长：{format_duration(float(stats['month']))}",
            f"总时长：{format_duration(float(stats['total']))}",
        )
    )


def build_playtime_result(
    server_names: list[str],
    *,
    player_name: str | None = None,
    period: str | None = None,
) -> tuple[str, str, list[PlaytimeCardSection]]:
    """构建游玩时长文字回退内容、图片标题和分区数据。"""

    period_title = {
        "current": "本次 MC 时长",
        "today": "今日 MC 时长",
        "week": "本周 MC 时长",
        "month": "本月 MC 时长",
        "total": "总 MC 时长",
    }.get(period)
    sections: list[str] = []
    card_sections: list[PlaytimeCardSection] = []
    for server_name in server_names:
        state_players = SERVER_STATES.get(server_name, ServerPlayerState()).players
        try:
            stats_by_player = get_playtimes(server_name, state_players)
            players = set(stats_by_player)
        except Exception:
            logger.exception(f"读取服务器 {server_name} 游玩时长失败")
            sections.append(f"[{server_name}]\n游玩时长数据读取失败")
            card_sections.append(
                PlaytimeCardSection(server_name, message="游玩时长数据读取失败")
            )
            continue
        players.update(state_players)
        selected_player = None
        if player_name:
            selected_player = next(
                (
                    known_player
                    for known_player in players
                    if known_player.casefold() == player_name.casefold()
                ),
                None,
            )
            if selected_player is None:
                sections.append(f"[{server_name}]\n未找到玩家：{player_name}")
                card_sections.append(
                    PlaytimeCardSection(
                        server_name,
                        message=f"未找到玩家：{player_name}",
                    )
                )
                continue
        if not players:
            sections.append(f"[{server_name}]\n暂无玩家统计数据")
            card_sections.append(
                PlaytimeCardSection(server_name, message="暂无玩家统计数据")
            )
            continue
        try:
            if selected_player:
                stats = stats_by_player[selected_player]
                sections.append(
                    f"[{server_name}]\n"
                    f"{_playtime_message_from_stats(selected_player, stats, period=None)}"
                )
                card_sections.append(
                    PlaytimeCardSection(
                        server_name,
                        players=(
                            build_playtime_card_player(
                                selected_player,
                                stats,
                                period=None,
                            ),
                        ),
                    )
                )
                continue
            heading = f"[{server_name}]"
            if period_title:
                heading = f"{heading} {period_title}"
            lines = [heading]
            card_players = []
            for current_player in sorted(players, key=str.casefold):
                stats = stats_by_player[current_player]
                if period == "current" and not stats["online"]:
                    continue
                lines.append(
                    _playtime_message_from_stats(current_player, stats, period=period)
                )
                card_players.append(
                    build_playtime_card_player(
                        current_player,
                        stats,
                        period=period,
                    )
                )
            if period == "current" and not card_players:
                sections.append(f"{heading}\n当前没有在线玩家")
                card_sections.append(
                    PlaytimeCardSection(server_name, message="当前没有在线玩家")
                )
                continue
            sections.append("\n".join(lines))
            card_sections.append(
                PlaytimeCardSection(server_name, players=tuple(card_players))
            )
        except Exception:
            logger.exception(f"计算服务器 {server_name} 游玩时长失败")
            sections.append(f"[{server_name}]\n游玩时长数据读取失败")
            card_sections.append(
                PlaytimeCardSection(server_name, message="游玩时长数据读取失败")
            )

    if player_name:
        card_title = f"{player_name} 的 MC 时长"
    elif period_title:
        card_title = f"{period_title}排名"
    else:
        card_title = "MC 时长排名"
    return "\n\n".join(sections), card_title, card_sections


@mc_playtime_matcher.handle()
async def handle_mc_playtime(event: GroupMessageEvent) -> Any:
    """查询所有玩家或指定玩家的游玩时长。"""

    text = event.get_plaintext().strip()
    command_parts = text.split(maxsplit=1)
    command = command_parts[0].casefold()
    player_name = command_parts[1].strip() if len(command_parts) == 2 else None
    period = {
        "/本次mc时长": "current",
        "/今日mc时长": "today",
        "/本周mc时长": "week",
        "/本月mc时长": "month",
        "/总mc时长": "total",
    }.get(command)
    server_names = await asyncio.to_thread(servers_for_group, event.group_id)
    if not server_names:
        await mc_playtime_matcher.finish(
            "⚠️ 当前群未配置 Minecraft 服务器，请检查 MINECRAFT_TOOL_TARGETS。"
        )

    text_message, card_title, card_sections = await asyncio.to_thread(
        build_playtime_result,
        server_names,
        player_name=player_name,
        period=period,
    )
    image_data = await render_playtime_card(card_title, card_sections)
    if image_data is None:
        await mc_playtime_matcher.finish(text_message)
    await mc_playtime_matcher.finish(MessageSegment.image(image_data))


__all__ = ["build_playtime_result"]

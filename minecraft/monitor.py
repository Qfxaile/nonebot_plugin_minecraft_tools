from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable

from nonebot import get_driver

from ..core import state as runtime_state
from ..core.config import (
    RCON_COMMAND_TIMEOUT,
    SERVER_NAME,
    get_poll_interval,
    get_presence_window,
    load_rcon_config,
    monitor_enabled,
)
from ..core.log import logger
from ..core.state import POLL_STATES, SERVER_STATES, ServerPlayerState, copy_server_state
from ..qq.messages import broadcast_to_group, enqueue_presence_notice
from ..reporting.formatters import format_poll_change_card
from .player_names import parse_list_response
from .playtime import (
    close_all_sessions,
    get_configured_policy_settings,
    get_current_session_durations,
    get_minecraft_account_owners,
    get_policy_operator_user_ids,
    recover_stale_sessions,
    sync_online_players,
)
from .policy import (
    PolicySyncResult,
    build_deop_commands,
    build_policy_commands,
    synchronize_policy,
)
from .rcon import RconAuthenticationError, RconClient


ExecuteList = Callable[[], Awaitable[str]]
BroadcastMessage = Callable[[str], Awaitable[None]]
POLL_LOCK = asyncio.Lock()
RCON_CLIENT: RconClient | None = None
RCON_CLIENT_SETTINGS: tuple[str, int, str] | None = None


def _log_rcon_connecting(host: str, port: int, reconnecting: bool) -> None:
    """记录 RCON 正在建立 TCP 连接。"""

    action = "正在重新连接" if reconnecting else "正在连接"
    logger.info(f"Minecraft RCON {action}: {host}:{port}")


def _log_rcon_connected(host: str, port: int, reconnected: bool) -> None:
    """记录新 RCON 连接已完成鉴权。"""

    action = "已重新连接并完成鉴权" if reconnected else "已连接并完成鉴权"
    logger.info(f"Minecraft RCON {action}: {host}:{port}")


def _log_rcon_retry(attempt: int, error: Exception) -> None:
    """记录 RCON 操作失败后的立即重试。"""

    logger.warning(f"Minecraft RCON 操作失败: {error}，正在进行第 {attempt} 次重试")


async def _get_rcon_client() -> RconClient:
    """按当前配置创建或复用唯一的持久 RCON 客户端。"""

    global RCON_CLIENT, RCON_CLIENT_SETTINGS

    settings = load_rcon_config()
    current_settings = (settings.host, settings.port, settings.password)
    if RCON_CLIENT is not None and RCON_CLIENT_SETTINGS != current_settings:
        await close_rcon_client()
    if RCON_CLIENT is None:
        RCON_CLIENT = RconClient(
            settings.host,
            settings.port,
            settings.password,
            timeout=RCON_COMMAND_TIMEOUT,
            on_connecting=_log_rcon_connecting,
            on_connected=_log_rcon_connected,
            on_retry=_log_rcon_retry,
        )
        RCON_CLIENT_SETTINGS = current_settings
    return RCON_CLIENT


async def execute_list_command() -> str:
    """使用当前配置直接通过 RCON 执行 `list`。"""

    client = await _get_rcon_client()
    return await client.list_players()


async def broadcast_chat_to_minecraft(message: str) -> None:
    """复用当前持久连接，将 QQ 文本广播到 Minecraft。"""

    client = await _get_rcon_client()
    await client.broadcast_chat(message)


async def execute_admin_command(command: str) -> str:
    """复用当前持久连接执行一次管理员命令。"""

    client = await _get_rcon_client()
    return await client.execute_command(command)


async def _reconcile_server_policy(
    *,
    players: set[str] | None = None,
    previous_players: set[str] | None = None,
    force_all_players: bool = True,
    force_rules: bool = True,
) -> PolicySyncResult:
    """在已持有轮询锁时协调当前服务器策略。"""

    state = SERVER_STATES.setdefault(SERVER_NAME, ServerPlayerState())
    if not state.available:
        return PolicySyncResult(0, 0, 0)

    current_players = set(state.players if players is None else players)
    prior_players = set() if previous_players is None else set(previous_players)
    operator_user_ids = await asyncio.to_thread(get_policy_operator_user_ids)
    settings = await asyncio.to_thread(get_configured_policy_settings)
    account_owners = await asyncio.to_thread(
        get_minecraft_account_owners,
        current_players,
    )
    commands = build_policy_commands(
        current_players,
        operator_user_ids,
        account_owners,
        settings,
        check_all_players=force_all_players,
        check_rules=force_rules,
        previous_players=prior_players,
    )
    return await synchronize_policy(
        commands,
        execute_command=execute_admin_command,
    )


async def reconcile_server_policy(
    *,
    players: set[str] | None = None,
    force_all_players: bool = True,
    force_rules: bool = True,
) -> PolicySyncResult:
    """在轮询锁内立即协调持久化策略。"""

    async with POLL_LOCK:
        state = SERVER_STATES.setdefault(SERVER_NAME, ServerPlayerState())
        return await _reconcile_server_policy(
            players=players,
            previous_players=set(state.players),
            force_all_players=force_all_players,
            force_rules=force_rules,
        )


async def revoke_server_operator(qq_user_id: int) -> PolicySyncResult:
    """立即撤销指定 QQ 用户在线绑定账号的 OP。"""

    async with POLL_LOCK:
        state = SERVER_STATES.setdefault(SERVER_NAME, ServerPlayerState())
        if not state.available:
            return PolicySyncResult(0, 0, 0)
        current_players = set(state.players)
        account_owners = await asyncio.to_thread(
            get_minecraft_account_owners,
            current_players,
        )
        commands = build_deop_commands(
            current_players,
            qq_user_id,
            account_owners,
        )
        return await synchronize_policy(
            commands,
            execute_command=execute_admin_command,
        )


async def close_rcon_client() -> None:
    """关闭并清除当前持久 RCON 客户端。"""

    global RCON_CLIENT, RCON_CLIENT_SETTINGS

    client = RCON_CLIENT
    RCON_CLIENT = None
    RCON_CLIENT_SETTINGS = None
    if client is not None:
        await client.close()
        logger.info("Minecraft RCON 持久连接已关闭")


async def _read_complete_player_list(
    execute_list: ExecuteList,
) -> tuple[int, set[str]]:
    """执行 `list` 并只接受人数与名单完全一致的结果。"""

    response = await execute_list()
    count, players, names_complete = parse_list_response(str(response))
    if count is None:
        raise ValueError("无法从 list 命令输出解析在线人数")
    if not names_complete:
        raise ValueError("list 命令返回的玩家名单不完整")
    return count, players


def poll_state_changed(
    previous: ServerPlayerState,
    current: ServerPlayerState,
) -> bool:
    """判断服务可用性或完整玩家名单是否发生变化。"""

    return (
        previous.available != current.available
        or previous.online_count != current.online_count
        or previous.players != current.players
    )


async def _truncate_pending_sessions() -> bool:
    """尝试完成失联会话截断；失败时保留标记供后续轮询重试。"""

    if not runtime_state.SESSION_TRUNCATION_PENDING:
        return True
    try:
        await asyncio.to_thread(close_all_sessions)
    except Exception:
        logger.exception("按最后成功观测时间关闭游玩会话失败")
        return False
    runtime_state.SESSION_TRUNCATION_PENDING = False
    return True


async def poll_server_state(
    *,
    execute_list: ExecuteList = execute_list_command,
    broadcast: BroadcastMessage = broadcast_to_group,
) -> ServerPlayerState:
    """轮询唯一服务器，并在状态变化时加入通知队列。"""

    async with POLL_LOCK:
        return await _poll_server_state(execute_list=execute_list, broadcast=broadcast)


async def _poll_server_state(
    *,
    execute_list: ExecuteList,
    broadcast: BroadcastMessage,
) -> ServerPlayerState:
    """在持有轮询锁时处理一次状态转换。"""

    state = SERVER_STATES.setdefault(SERVER_NAME, ServerPlayerState())
    previous = copy_server_state(POLL_STATES.get(SERVER_NAME, ServerPlayerState()))
    left_player_durations: dict[str, float] = {}
    observed_at = None
    logger.debug("开始执行 Minecraft RCON 玩家状态轮询")

    try:
        count, players = await _read_complete_player_list(execute_list)
    except Exception as exc:
        if previous.initialized and previous.available:
            runtime_state.SESSION_TRUNCATION_PENDING = True
        await _truncate_pending_sessions()
        state.available = False
        state.initialized = True
        if isinstance(exc, RconAuthenticationError):
            logger.error(f"Minecraft RCON 鉴权失败: {exc}")
        elif not previous.initialized or previous.available:
            logger.warning(f"Minecraft RCON 轮询失败，服务已标记为不可用: {exc}")
        else:
            logger.debug(f"Minecraft RCON 轮询仍然失败: {exc}")
    else:
        observed_at = time.monotonic()
        logger.debug(
            f"Minecraft RCON 轮询成功，在线 {count} 人: "
            f"{', '.join(sorted(players)) if players else '无'}"
        )
        sessions_ready = await _truncate_pending_sessions()
        if not sessions_ready:
            state.available = False
            state.initialized = True
        else:
            state.available = True
            state.online_count = count
            state.players = players
            state.names_complete = True
            state.initialized = True

            if previous.initialized and not previous.available:
                logger.info(f"Minecraft 服务连接已恢复，当前在线 {count} 人")

            joined_players = (
                players - previous.players if previous.initialized else set()
            )
            left_players = (
                previous.players - players if previous.initialized else set()
            )
            for player_name in sorted(joined_players):
                logger.info(
                    f"Minecraft 玩家 {player_name} 已进入服务器，当前在线 {count} 人"
                )
            for player_name in sorted(left_players):
                logger.info(
                    f"Minecraft 玩家 {player_name} 已离开服务器，当前在线 {count} 人"
                )

            if left_players:
                try:
                    left_player_durations = await asyncio.to_thread(
                        get_current_session_durations,
                        SERVER_NAME,
                        left_players,
                        at_last_seen=previous.initialized and not previous.available,
                    )
                except Exception:
                    logger.exception("批量读取离线玩家游玩时长失败")

            try:
                sync_kwargs = {"names_complete": True}
                if previous.initialized and not previous.available:
                    sync_kwargs["end_missing_at_last_seen"] = True
                await asyncio.to_thread(
                    sync_online_players,
                    SERVER_NAME,
                    players,
                    **sync_kwargs,
                )
            except Exception:
                logger.exception("记录 Minecraft 游玩时长失败")

            try:
                await _reconcile_server_policy(
                    players=players,
                    previous_players=(
                        previous.players if previous.initialized else set()
                    ),
                    force_all_players=(
                        not previous.initialized or not previous.available
                    ),
                    force_rules=(
                        not previous.initialized or not previous.available
                    ),
                )
            except Exception:
                logger.exception("协调 Minecraft 服务器策略失败")

    if not previous.initialized:
        if state.available:
            logger.info(f"Minecraft 首次轮询完成，当前在线 {state.online_count} 人")
        if not state.available:
            await broadcast(format_poll_change_card(previous, state))
        POLL_STATES[SERVER_NAME] = copy_server_state(state)
        return state

    if poll_state_changed(previous, state):
        changed_players = state.players ^ previous.players
        window = get_presence_window() if broadcast is broadcast_to_group else 0
        if (
            window
            and observed_at is not None
            and previous.available
            and state.available
            and changed_players
        ):
            for player in sorted(changed_players, key=str.casefold):
                enqueue_presence_notice(
                    player,
                    format_poll_change_card(
                        previous, state, left_player_durations, player=player
                    ),
                    window,
                    joined=player in state.players,
                    observed_at=observed_at,
                )
        else:
            if previous.available != state.available:
                runtime_state.PRESENCE_WINDOW.clear()
            await broadcast(
                format_poll_change_card(previous, state, left_player_durations)
            )
    POLL_STATES[SERVER_NAME] = copy_server_state(state)
    return state


async def query_server_state(
    *,
    execute_list: ExecuteList = execute_list_command,
) -> ServerPlayerState:
    """立即读取状态，但不消费自动通知基线或变更游玩会话。"""

    async with POLL_LOCK:
        state = SERVER_STATES.setdefault(SERVER_NAME, ServerPlayerState())
        logger.debug("收到 Minecraft 状态主动查询，正在执行 RCON list")
        try:
            count, players = await _read_complete_player_list(execute_list)
        except Exception as exc:
            state.available = False
            state.initialized = True
            logger.warning(f"Minecraft RCON 主动查询失败: {exc}")
        else:
            state.available = True
            state.online_count = count
            state.players = players
            state.names_complete = True
            state.initialized = True
            logger.debug(f"Minecraft RCON 主动查询成功，在线 {count} 人")
        return state


async def poll_all_servers_once() -> None:
    """兼容旧函数名；当前仅轮询唯一配置的服务器。"""

    try:
        await poll_server_state()
    except Exception:
        logger.exception("轮询 Minecraft 服务时出现未预期错误")


async def monitor_loop() -> None:
    """按配置间隔持续轮询 Minecraft 服务状态。"""

    while True:
        await asyncio.sleep(get_poll_interval())
        if monitor_enabled():
            await poll_all_servers_once()


@get_driver().on_startup
async def start_minecraft_monitor() -> None:
    """恢复遗留会话并启动唯一的 RCON 轮询任务。"""

    interval = get_poll_interval()
    enabled = monitor_enabled()
    try:
        settings = load_rcon_config()
    except ValueError as exc:
        logger.error(f"Minecraft RCON 监听配置无效: {exc}")
    else:
        logger.info(
            f"Minecraft RCON 监听准备启动: {settings.host}:{settings.port}，"
            f"轮询间隔 {interval:g} 秒"
        )
    if not enabled:
        logger.warning("Minecraft RCON 自动监听当前已关闭")

    try:
        await asyncio.to_thread(recover_stale_sessions)
    except Exception:
        runtime_state.SESSION_TRUNCATION_PENDING = True
        logger.exception("恢复 Minecraft 游玩时长会话失败")
    else:
        runtime_state.SESSION_TRUNCATION_PENDING = False
        logger.info("Minecraft 遗留游玩会话恢复完成")

    if runtime_state.MONITOR_TASK is None or runtime_state.MONITOR_TASK.done():
        runtime_state.MONITOR_TASK = asyncio.create_task(
            monitor_loop(),
            name="minecraft-rcon-monitor",
        )
        logger.info("Minecraft RCON 监听任务已启动")
    else:
        logger.debug("Minecraft RCON 监听任务已存在，跳过重复启动")


@get_driver().on_shutdown
async def stop_minecraft_background_tasks() -> None:
    """停止轮询和消息发送后台任务。"""

    logger.info("正在停止 Minecraft RCON 监听和消息后台任务")

    tasks = [
        task
        for task in (
            runtime_state.MONITOR_TASK,
            *runtime_state.GROUP_MESSAGE_WORKERS.values(),
            *runtime_state.PRESENCE_RECALL_TASKS,
        )
        if task is not None and not task.done()
    ]
    for task in tasks:
        task.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)

    try:
        await close_rcon_client()
    except Exception:
        logger.exception("关闭持久 RCON 连接失败")

    try:
        await asyncio.to_thread(close_all_sessions)
    except Exception:
        logger.exception("关闭 Minecraft 游玩时长会话失败")

    runtime_state.MONITOR_TASK = None
    runtime_state.GROUP_MESSAGE_WORKERS.clear()
    runtime_state.GROUP_MESSAGE_QUEUES.clear()
    runtime_state.GROUP_MESSAGE_PENDING.clear()
    runtime_state.GROUP_MESSAGE_RECENT.clear()
    runtime_state.PRESENCE_RECALL_TASKS.clear()
    runtime_state.PRESENCE_WINDOW.clear()
    runtime_state.SESSION_TRUNCATION_PENDING = False
    logger.info("Minecraft RCON 监听和消息后台任务已停止")

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable

from nonebot import get_driver, logger

from . import state as runtime_state
from .config import (
    RCON_COMMAND_TIMEOUT,
    SERVER_NAME,
    get_poll_interval,
    load_rcon_config,
    monitor_enabled,
)
from .formatters import format_poll_change_card, parse_list_response
from .messages import broadcast_to_group
from .playtime import (
    close_all_sessions,
    get_current_session_duration,
    recover_stale_sessions,
    sync_online_players,
)
from .rcon import RconClient
from .state import POLL_STATES, SERVER_STATES, ServerPlayerState, copy_server_state


ExecuteList = Callable[[], Awaitable[str]]
BroadcastMessage = Callable[[str], Awaitable[None]]
POLL_LOCK = asyncio.Lock()
RCON_CLIENT: RconClient | None = None
RCON_CLIENT_SETTINGS: tuple[str, int, str] | None = None


async def execute_list_command() -> str:
    """使用当前配置直接通过 RCON 执行 `list`。"""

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
        )
        RCON_CLIENT_SETTINGS = current_settings
    return await RCON_CLIENT.list_players()


async def close_rcon_client() -> None:
    """关闭并清除当前持久 RCON 客户端。"""

    global RCON_CLIENT, RCON_CLIENT_SETTINGS

    client = RCON_CLIENT
    RCON_CLIENT = None
    RCON_CLIENT_SETTINGS = None
    if client is not None:
        await client.close()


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

    try:
        count, players = await _read_complete_player_list(execute_list)
    except Exception as exc:
        if previous.initialized and previous.available:
            runtime_state.SESSION_TRUNCATION_PENDING = True
        await _truncate_pending_sessions()
        state.available = False
        state.initialized = True
        logger.debug(f"RCON 轮询 Minecraft 服务失败: {exc}")
    else:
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

            for player_name in previous.players - players:
                try:
                    duration = await asyncio.to_thread(
                        get_current_session_duration,
                        SERVER_NAME,
                        player_name,
                        at_last_seen=previous.initialized and not previous.available,
                    )
                except Exception:
                    logger.exception(f"读取玩家 {player_name} 游玩时长失败")
                    continue
                if duration is not None:
                    left_player_durations[player_name] = duration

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

    if not previous.initialized:
        if not state.available:
            await broadcast(format_poll_change_card(previous, state))
        POLL_STATES[SERVER_NAME] = copy_server_state(state)
        return state

    if poll_state_changed(previous, state):
        await broadcast(
            format_poll_change_card(
                previous,
                state,
                left_player_durations=left_player_durations,
            )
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
        try:
            count, players = await _read_complete_player_list(execute_list)
        except Exception as exc:
            state.available = False
            state.initialized = True
            logger.debug(f"RCON 查询 Minecraft 服务失败: {exc}")
        else:
            state.available = True
            state.online_count = count
            state.players = players
            state.names_complete = True
            state.initialized = True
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

    try:
        await asyncio.to_thread(recover_stale_sessions)
    except Exception:
        runtime_state.SESSION_TRUNCATION_PENDING = True
        logger.exception("恢复 Minecraft 游玩时长会话失败")
    else:
        runtime_state.SESSION_TRUNCATION_PENDING = False

    if runtime_state.MONITOR_TASK is None or runtime_state.MONITOR_TASK.done():
        runtime_state.MONITOR_TASK = asyncio.create_task(
            monitor_loop(),
            name="minecraft-rcon-monitor",
        )


@get_driver().on_shutdown
async def stop_minecraft_background_tasks() -> None:
    """停止轮询和消息发送后台任务。"""

    tasks = [
        task
        for task in (
            runtime_state.MONITOR_TASK,
            *runtime_state.GROUP_MESSAGE_WORKERS.values(),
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
    runtime_state.SESSION_TRUNCATION_PENDING = False

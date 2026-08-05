from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable

from nonebot import get_driver, logger
from nonebot.adapters.minecraft import Bot as MinecraftBot

from . import state as runtime_state
from .bots import find_minecraft_bot, get_minecraft_bots
from .config import (
    RCON_COMMAND_TIMEOUT,
    get_poll_interval,
    load_targets,
    monitor_enabled,
)
from .formatters import format_poll_change_card, parse_list_response
from .messages import broadcast_to_targets
from .playtime import (
    close_all_sessions,
    get_current_session_duration,
    recover_stale_sessions,
    sync_online_players,
)
from .state import (
    PLAYER_QUIT_EVENTS,
    POLL_STATES,
    SERVER_STATES,
    ServerPlayerState,
    copy_server_state,
)


FindMinecraftBot = Callable[[str], MinecraftBot | None]
BroadcastMessage = Callable[[str, str], Awaitable[None]]


def remember_event_state(server_name: str, state: ServerPlayerState) -> None:
    """事件通知已入队后同步轮询基线，避免下一次轮询重复通知。"""

    previous_poll_state = POLL_STATES.get(server_name)
    if previous_poll_state is None or previous_poll_state.available:
        POLL_STATES[server_name] = copy_server_state(state)


def poll_state_changed(
    previous: ServerPlayerState,
    current: ServerPlayerState,
) -> bool:
    """判断服务可用性、在线人数或玩家名单是否发生变化。"""

    return (
        previous.available != current.available
        or previous.online_count != current.online_count
        or previous.players != current.players
    )


def monitored_server_names() -> list[str]:
    """汇总显式配置、当前连接和历史已知的服务器名称。"""

    server_names = [name for name in load_targets() if name != "*"]
    known_server_names = [bot.self_id for bot in get_minecraft_bots()]
    known_server_names.extend(SERVER_STATES)
    for server_name in known_server_names:
        if server_name not in server_names:
            server_names.append(server_name)
    return server_names


async def poll_server_state(
    server_name: str,
    *,
    find_bot: FindMinecraftBot = find_minecraft_bot,
    broadcast: BroadcastMessage = broadcast_to_targets,
) -> ServerPlayerState:
    """主动轮询单个服务器，并在状态变化时加入通知队列。"""

    state = SERVER_STATES.setdefault(server_name, ServerPlayerState())
    previous = copy_server_state(POLL_STATES.get(server_name, ServerPlayerState()))
    left_player_durations: dict[str, float] = {}
    bot = find_bot(server_name)

    if bot is None:
        state.available = False
        state.initialized = True
    else:
        try:
            response = await asyncio.wait_for(
                bot.send_rcon_command(command="list"),
                timeout=RCON_COMMAND_TIMEOUT,
            )
            count, players, names_complete = parse_list_response(str(response))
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
            for player_name in previous.players - players:
                try:
                    duration = await asyncio.to_thread(
                        get_current_session_duration,
                        server_name,
                        player_name,
                        at_last_seen=previous.initialized and not previous.available,
                    )
                except Exception:
                    logger.exception(f"读取玩家 {player_name} 游玩时长失败")
                    continue
                if duration is not None:
                    left_player_durations[player_name] = duration
            try:
                sync_kwargs = {
                    "names_complete": names_complete,
                }
                if previous.initialized and not previous.available:
                    sync_kwargs["end_missing_at_last_seen"] = True
                await asyncio.to_thread(
                    sync_online_players,
                    server_name,
                    players,
                    **sync_kwargs,
                )
            except Exception:
                logger.exception(f"记录服务器 {server_name} 游玩时长失败")
            quit_events = PLAYER_QUIT_EVENTS.get(server_name)
            if quit_events is not None:
                quit_events.difference_update(players)
                if not quit_events:
                    PLAYER_QUIT_EVENTS.pop(server_name, None)

    if not previous.initialized:
        # 首次成功轮询只建立基线；首次即失效则需要主动告警一次。
        if not state.available:
            await broadcast(server_name, format_poll_change_card(previous, state))
        POLL_STATES[server_name] = copy_server_state(state)
        return state

    if poll_state_changed(previous, state):
        await broadcast(
            server_name,
            format_poll_change_card(
                previous,
                state,
                left_player_durations=left_player_durations,
            ),
        )
    POLL_STATES[server_name] = copy_server_state(state)
    return state


async def poll_all_servers_once() -> None:
    """轮询全部目标服务器，单服异常不会影响其他服务器。"""

    for server_name in monitored_server_names():
        try:
            await poll_server_state(server_name)
        except Exception:
            logger.exception(f"轮询 Minecraft 服务器 {server_name} 时出现未预期错误")


async def monitor_loop() -> None:
    """按配置间隔持续轮询 Minecraft 服务状态。"""

    while True:
        await asyncio.sleep(get_poll_interval())
        if monitor_enabled():
            await poll_all_servers_once()


@get_driver().on_startup
async def start_minecraft_monitor() -> None:
    """启动 Minecraft 状态轮询任务。"""

    monitor_task = runtime_state.MONITOR_TASK
    if monitor_task is None or monitor_task.done():
        try:
            await asyncio.to_thread(recover_stale_sessions)
        except Exception:
            logger.exception("恢复 Minecraft 游玩时长会话失败")
        runtime_state.MONITOR_TASK = asyncio.create_task(
            monitor_loop(),
            name="minecraft-state-monitor",
        )
        logger.info(f"Minecraft 状态轮询已启动，间隔 {get_poll_interval():g} 秒")


@get_driver().on_shutdown
async def stop_minecraft_background_tasks() -> None:
    """停止轮询和可靠发送后台任务。"""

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
        await asyncio.to_thread(close_all_sessions)
    except Exception:
        logger.exception("关闭 Minecraft 游玩时长会话失败")

    runtime_state.MONITOR_TASK = None
    runtime_state.GROUP_MESSAGE_WORKERS.clear()
    runtime_state.GROUP_MESSAGE_QUEUES.clear()
    runtime_state.GROUP_MESSAGE_PENDING.clear()
    runtime_state.GROUP_MESSAGE_RECENT.clear()
    runtime_state.PLAYER_QUIT_EVENTS.clear()

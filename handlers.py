from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from nonebot import on_message, on_type
from nonebot.adapters.minecraft import (
    Bot as MinecraftBot,
    PlayerCommandEvent,
    PlayerJoinEvent,
    PlayerQuitEvent,
)
from nonebot.adapters.onebot.v11 import GroupMessageEvent
from nonebot.adapters.onebot.v11.permission import GROUP

from .bots import find_minecraft_bot, get_minecraft_bots, sync_server_state
from .config import load_targets, monitor_enabled
from .formatters import format_change_card, format_command_message, format_status_card
from .messages import broadcast_to_targets
from .monitor import remember_event_state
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
        format_change_card(state, event.player.nickname, joined=False),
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

    server_names = servers_for_group(event.group_id)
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

from __future__ import annotations

from nonebot import get_bots, logger
from nonebot.adapters.minecraft import Bot as MinecraftBot
from nonebot.adapters.onebot.v11 import Bot as OneBotV11Bot

from .formatters import parse_list_response
from .playtime import sync_online_players
from .state import SERVER_STATES, ServerPlayerState


def get_onebot() -> OneBotV11Bot | None:
    """获取当前连接的 OneBot V11 实例。"""

    return next(
        (bot for bot in get_bots().values() if isinstance(bot, OneBotV11Bot)),
        None,
    )


def get_minecraft_bots() -> list[MinecraftBot]:
    """获取所有已连接的 Minecraft 服务器实例。"""

    return [bot for bot in get_bots().values() if isinstance(bot, MinecraftBot)]


def find_minecraft_bot(server_name: str) -> MinecraftBot | None:
    """按服务器名查找 Minecraft Bot，单服环境下允许自动匹配。"""

    minecraft_bots = get_minecraft_bots()
    for bot in minecraft_bots:
        if bot.self_id == server_name:
            return bot
    if len(minecraft_bots) == 1:
        return minecraft_bots[0]
    return None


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
            count, players, names_complete = parse_list_response(str(response))
            if count is not None:
                state.online_count = count
            if names_complete or players:
                state.players = players
            state.names_complete = names_complete
            try:
                sync_online_players(
                    server_name,
                    players,
                    names_complete=names_complete,
                )
            except Exception:
                logger.exception(f"记录服务器 {server_name} 游玩时长失败")
        except Exception as exc:
            logger.debug(f"服务器 {server_name} 无法通过 list 同步玩家名单: {exc}")

    state.online_count = max(state.online_count, len(state.players))
    state.initialized = True
    return state

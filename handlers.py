from __future__ import annotations

import asyncio
import re
from typing import Any

from nonebot import on_message
from nonebot.adapters.onebot.v11 import Bot
from nonebot.adapters.onebot.v11 import GroupMessageEvent
from nonebot.adapters.onebot.v11 import MessageSegment
from nonebot.adapters.onebot.v11.permission import GROUP

from .config import SERVER_NAME, get_group_id, get_qq_chat_prefix
from .formatters import format_duration, format_status_card
from .log import logger
from .monitor import broadcast_chat_to_minecraft, query_server_state
from .playtime import get_playtime, get_playtimes
from .playtime_cards import (
    PlaytimeCardSection,
    build_playtime_card_player,
    render_playtime_card,
)
from .qq_relay import build_qq_relay_message
from .state import SERVER_STATES, ServerPlayerState


MC_PLAYTIME_PATTERN = re.compile(
    r"/(?:本次|今日|本周|本月|总)MC时长|/MC时长(?:\s+.+)?",
    flags=re.IGNORECASE,
)


def servers_for_group(group_id: int) -> list[str]:
    """唯一目标群只能查询唯一的 Minecraft 服务。"""

    try:
        return [SERVER_NAME] if group_id == get_group_id() else []
    except ValueError:
        return []


def group_has_target_config(group_id: int) -> bool:
    """判断当前群是否为唯一配置的目标群。"""

    return bool(servers_for_group(group_id))


def is_mc_status_command(text: str) -> bool:
    """判断文本是否为 MC 状态查询命令。"""

    return text.strip().casefold() == "/mc状态".casefold()


def is_mc_playtime_command(text: str) -> bool:
    """判断文本是否为现有 MC 时长查询命令。"""

    return MC_PLAYTIME_PATTERN.fullmatch(text.strip()) is not None


def is_minecraft_plugin_command(text: str) -> bool:
    """判断文本是否会触发本插件已有命令。"""

    return is_mc_status_command(text) or is_mc_playtime_command(text)


def mc_status_rule(event: GroupMessageEvent) -> bool:
    """识别 MC 状态查询。"""

    return is_mc_status_command(event.get_plaintext())


mc_status_matcher = on_message(
    rule=mc_status_rule,
    permission=GROUP,
    priority=1,
    block=True,
)


def mc_playtime_rule(event: GroupMessageEvent) -> bool:
    """识别游玩时长查询命令。"""

    return is_mc_playtime_command(event.get_plaintext())


mc_playtime_matcher = on_message(
    rule=mc_playtime_rule,
    permission=GROUP,
    priority=1,
    block=True,
)


def qq_relay_rule(event: GroupMessageEvent) -> bool:
    """只接收目标群中不会触发本插件命令的消息。"""

    try:
        if event.group_id != get_group_id():
            return False
    except ValueError:
        return False
    return not is_minecraft_plugin_command(event.get_plaintext())


qq_relay_matcher = on_message(
    rule=qq_relay_rule,
    permission=GROUP,
    priority=10,
    block=False,
)


@qq_relay_matcher.handle()
async def handle_qq_relay(bot: Bot, event: GroupMessageEvent) -> None:
    """将目标 QQ 群消息转换后通过 RCON 广播到 Minecraft。"""

    message = await build_qq_relay_message(
        event,
        bot,
        get_qq_chat_prefix(),
    )
    if message is None:
        return
    try:
        await broadcast_chat_to_minecraft(message)
    except Exception as exc:
        logger.warning(f"QQ 群消息转发到 Minecraft 失败: {exc}")


@mc_status_matcher.handle()
async def handle_mc_status(event: GroupMessageEvent) -> Any:
    """在配置的 QQ 群中查询服务器当前玩家状态。"""

    server_names = await asyncio.to_thread(servers_for_group, event.group_id)
    if not server_names:
        await mc_status_matcher.finish(
            "⚠️ 当前群不是 Minecraft 目标群，请检查 MINECRAFT_GROUP_ID。"
        )

    state = await query_server_state()
    await mc_status_matcher.finish(format_status_card(state))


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
            "⚠️ 当前群不是 Minecraft 目标群，请检查 MINECRAFT_GROUP_ID。"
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

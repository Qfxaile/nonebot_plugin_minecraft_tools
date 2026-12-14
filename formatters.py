from __future__ import annotations

import re

from .state import ServerPlayerState
from .player_names import normalize_minecraft_player_name


PLAYER_COUNT_PATTERNS = (
    re.compile(
        r"There are\s+(?P<count>\d+)\s+of a max of\s+\d+\s+players online",
        re.IGNORECASE,
    ),
    re.compile(r"当前有\s*(?P<count>\d+)\s*名玩家在线"),
    re.compile(r"在线玩家(?:数量)?[：:]?\s*(?P<count>\d+)"),
)
MINECRAFT_COLOR_CODE = re.compile(r"§[0-9A-FK-OR]", re.IGNORECASE)


def format_duration(seconds: float) -> str:
    """将秒数格式化为易读的中文时长。"""

    total_seconds = max(0, int(seconds))
    days, remainder = divmod(total_seconds, 86400)
    hours, remainder = divmod(remainder, 3600)
    minutes, seconds = divmod(remainder, 60)
    parts: list[str] = []
    if days:
        parts.append(f"{days}天")
    if hours or days:
        parts.append(f"{hours}小时")
    if minutes or hours or days:
        parts.append(f"{minutes}分")
    parts.append(f"{seconds}秒")
    return "".join(parts)


def parse_list_response(response: str) -> tuple[int | None, set[str], bool]:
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
        player_name
        for name in re.split(r"[,，]", names_text)
        if (player_name := normalize_minecraft_player_name(name)) is not None
    }
    if online_count == 0:
        return 0, set(), True

    names_complete = online_count is not None and len(players) == online_count
    return online_count, players, names_complete


def format_player_names(state: ServerPlayerState) -> str:
    """格式化玩家名单。"""

    if not state.players:
        return "暂无玩家在线" if state.online_count == 0 else "名单同步失败"
    return ", ".join(sorted(state.players, key=str.casefold))


def format_status_card(state: ServerPlayerState) -> str:
    """生成用于手动查询的状态卡片。"""

    lines = ["🟢 服务可用" if state.available else "🔴 服务无法连接"]
    if state.available:
        lines.extend(
            (
                f"👥 当前在线：{state.online_count} 人",
                f"🎲 玩家：{format_player_names(state)}",
            )
        )
    return "\n".join(lines)


def format_poll_change_card(
    previous: ServerPlayerState,
    current: ServerPlayerState,
    left_player_durations: dict[str, float] | None = None,
    *,
    player: str | None = None,
) -> str:
    """生成 RCON 轮询发现状态变化时的通知卡片。"""

    if not current.available:
        return "🔴 Minecraft 服务连接失效"

    if not previous.available:
        title_lines = ["🟢 Minecraft 服务已恢复"]
    else:
        joined_players = current.players - previous.players
        left_players = previous.players - current.players
        if player is not None:
            joined_players &= {player}
            left_players &= {player}
            left_player_durations = {
                name: duration
                for name, duration in (left_player_durations or {}).items()
                if name == player
            }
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

    lines = [
        *title_lines,
        f"👥 当前在线：{current.online_count} 人",
        f"🎲 玩家：{format_player_names(current)}",
    ]
    if left_player_durations:
        if len(left_player_durations) == 1:
            duration = next(iter(left_player_durations.values()))
            lines.append(f"本次游玩时长：{format_duration(duration)}")
        else:
            for player_name in sorted(left_player_durations, key=str.casefold):
                lines.append(
                    f"本次游玩时长：{player_name} "
                    f"{format_duration(left_player_durations[player_name])}"
                )
    return "\n".join(lines)

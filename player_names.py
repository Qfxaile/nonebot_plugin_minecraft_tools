from __future__ import annotations

import re


MINECRAFT_PLAYER_NAME = re.compile(
    r"(?P<player_name>[A-Za-z0-9_]{3,16})(?=$|\s)"
)


def normalize_minecraft_player_name(value: object) -> str | None:
    """从带称号的名单项中提取 Java 版 Minecraft 规范玩家名。"""

    match = MINECRAFT_PLAYER_NAME.match(str(value).strip())
    return match.group("player_name") if match is not None else None

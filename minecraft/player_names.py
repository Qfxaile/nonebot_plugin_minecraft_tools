from __future__ import annotations

import re


MINECRAFT_PLAYER_NAME = re.compile(
    r"(?P<player_name>[A-Za-z0-9_]{3,16})(?=$|\s)"
)
PLAYER_COUNT_PATTERNS = (
    re.compile(
        r"There are\s+(?P<count>\d+)\s+of a max of\s+\d+\s+players online",
        re.IGNORECASE,
    ),
    re.compile(r"当前有\s*(?P<count>\d+)\s*名玩家在线"),
    re.compile(r"在线玩家(?:数量)?[：:]?\s*(?P<count>\d+)"),
)
MINECRAFT_COLOR_CODE = re.compile(r"§[0-9A-FK-OR]", re.IGNORECASE)


def normalize_minecraft_player_name(value: object) -> str | None:
    """从带称号的名单项中提取 Java 版 Minecraft 规范玩家名。"""

    match = MINECRAFT_PLAYER_NAME.match(str(value).strip())
    return match.group("player_name") if match is not None else None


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

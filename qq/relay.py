from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Protocol

from ..core.log import logger


SEGMENT_PLACEHOLDERS = {
    "image": "[图片]",
    "record": "[音频]",
    "audio": "[音频]",
    "video": "[视频]",
    "file": "[文件]",
    "json": "[卡片]",
    "xml": "[卡片]",
    "share": "[卡片]",
    "forward": "[卡片]",
    "node": "[卡片]",
}
FACE_SEGMENT_TYPES = {"face", "mface", "marketface"}


class GroupMemberBot(Protocol):
    async def get_group_member_info(
        self,
        *,
        group_id: int,
        user_id: int,
        no_cache: bool = False,
    ) -> Mapping[str, Any]: ...


def _get_value(source: object, name: str) -> object:
    if isinstance(source, Mapping):
        return source.get(name)
    return getattr(source, name, None)


def select_display_name(card: object, nickname: object, user_id: object) -> str:
    """按群名片、QQ 昵称、QQ 号的顺序选择显示名称。"""

    for candidate in (card, nickname, user_id):
        value = "" if candidate is None else str(candidate).strip()
        if value:
            return value
    return "未知用户"


async def _resolve_group_member_name(
    bot: GroupMemberBot,
    group_id: int,
    raw_user_id: object,
    *,
    fallback_card: object = None,
    fallback_nickname: object = None,
    cache: dict[str, str],
) -> str:
    user_id_text = "" if raw_user_id is None else str(raw_user_id).strip()
    fallback_name = select_display_name(
        fallback_card,
        fallback_nickname,
        user_id_text,
    )
    if not user_id_text:
        return fallback_name
    if user_id_text in cache:
        return cache[user_id_text]

    try:
        user_id = int(user_id_text)
        member = await bot.get_group_member_info(
            group_id=group_id,
            user_id=user_id,
            no_cache=False,
        )
    except Exception as exc:
        logger.debug(f"读取 QQ 群成员 {user_id_text} 资料失败: {exc}")
        cache[user_id_text] = fallback_name
        return fallback_name

    name = select_display_name(
        _get_value(member, "card"),
        _get_value(member, "nickname"),
        user_id_text,
    )
    cache[user_id_text] = name
    return name


def _join_message_parts(parts: list[str]) -> str:
    result = ""
    for part in parts:
        if not part:
            continue
        if result and not result[-1].isspace() and not part[0].isspace():
            result += " "
        result += part
    return result.strip()


async def build_qq_relay_message(
    event: Any,
    bot: GroupMemberBot,
    prefix: str,
) -> str | None:
    """将 OneBot V11 群消息转换为 Minecraft 可读文本。"""

    sender = event.sender
    sender_name = select_display_name(
        _get_value(sender, "card"),
        _get_value(sender, "nickname"),
        event.user_id,
    )
    member_cache: dict[str, str] = {}
    parts: list[str] = []

    reply = getattr(event, "reply", None)
    if reply is not None:
        reply_sender = _get_value(reply, "sender")
        if reply_sender is None:
            parts.append("[回复]")
        else:
            reply_name = await _resolve_group_member_name(
                bot,
                event.group_id,
                _get_value(reply_sender, "user_id"),
                fallback_card=_get_value(reply_sender, "card"),
                fallback_nickname=_get_value(reply_sender, "nickname"),
                cache=member_cache,
            )
            parts.append(f"@{reply_name}")

    for segment in event.message:
        segment_type = str(segment.type)
        data = segment.data
        if segment_type == "reply":
            continue
        if segment_type == "text":
            text = str(data.get("text", ""))
            if text:
                parts.append(text)
            continue
        if segment_type == "at":
            raw_qq = data.get("qq")
            if str(raw_qq) == "all":
                parts.append("@全体成员")
            else:
                at_name = await _resolve_group_member_name(
                    bot,
                    event.group_id,
                    raw_qq,
                    cache=member_cache,
                )
                parts.append(f"@{at_name}")
            continue
        if segment_type in FACE_SEGMENT_TYPES:
            face_text = data.get("text") or data.get("name") or "[表情]"
            parts.append(str(face_text))
            continue
        parts.append(SEGMENT_PLACEHOLDERS.get(segment_type, "[消息]"))

    content = _join_message_parts(parts)
    if not content:
        return None
    return f"[{prefix}]{sender_name}: {content}"


__all__ = ["build_qq_relay_message", "select_display_name"]

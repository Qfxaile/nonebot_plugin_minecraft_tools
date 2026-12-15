from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from nonebot.adapters.onebot.v11 import Bot


@dataclass(frozen=True)
class GroupMessageReceipt:
    bot: Bot
    message_id: int | None
    sent_at: float


@dataclass
class PresenceNotice:
    text: str
    cancelled: bool = False
    receipt: GroupMessageReceipt | None = None


class PresenceWindow:
    """按群和玩家跟踪等待重进的退出通知。"""

    def __init__(self) -> None:
        self._pending_leaves: dict[tuple[int, str], tuple[float, PresenceNotice]] = {}

    def record(
        self,
        group_id: int,
        player: str,
        notice: PresenceNotice,
        now: float,
        window: float,
        *,
        joined: bool,
    ) -> PresenceNotice | None:
        """退出先发送，窗口内重进时取消这一对通知。"""

        for key, (left_at, _) in list(self._pending_leaves.items()):
            if now - left_at >= window:
                del self._pending_leaves[key]

        key = (group_id, player.casefold())
        if not joined:
            self._pending_leaves[key] = (now, notice)
            return None

        pending_leave = self._pending_leaves.pop(key, None)
        if pending_leave is None:
            return None

        _, previous = pending_leave
        previous.cancelled = True
        notice.cancelled = True
        return previous

    def clear(self) -> None:
        self._pending_leaves.clear()

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from nonebot.adapters.onebot.v11 import Bot

PRESENCE_CHANGE_THRESHOLD = 3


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
    """按群和玩家跟踪窗口内的上下线事件。"""

    def __init__(self) -> None:
        self._events: dict[
            tuple[int, str], deque[tuple[float, PresenceNotice]]
        ] = {}

    def record(
        self,
        group_id: int,
        player: str,
        notice: PresenceNotice,
        now: float,
        window: float,
    ) -> list[PresenceNotice]:
        """第三次及后续变化触发抑制，返回刚取消的旧通知。"""

        for key, events in list(self._events.items()):
            while events and now - events[0][0] >= window:
                events.popleft()
            if not events:
                del self._events[key]

        events = self._events.setdefault(
            (group_id, player.casefold()), deque(maxlen=PRESENCE_CHANGE_THRESHOLD)
        )
        events.append((now, notice))
        if len(events) < PRESENCE_CHANGE_THRESHOLD:
            return []

        notice.cancelled = True
        cancelled = []
        for _, previous in events:
            if not previous.cancelled:
                previous.cancelled = True
                cancelled.append(previous)
        return cancelled

    def clear(self) -> None:
        self._events.clear()

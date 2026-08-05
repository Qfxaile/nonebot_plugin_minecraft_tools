from __future__ import annotations

import asyncio
from dataclasses import dataclass, field


@dataclass
class ServerPlayerState:
    """保存单个 Minecraft 服务器的玩家状态。"""

    available: bool = False
    online_count: int = 0
    players: set[str] = field(default_factory=set)
    names_complete: bool = False
    initialized: bool = False


# 服务器当前状态与轮询基线。
SERVER_STATES: dict[str, ServerPlayerState] = {}
POLL_STATES: dict[str, ServerPlayerState] = {}

# QQ 群可靠发送队列及其后台任务。
GROUP_MESSAGE_QUEUES: dict[int, asyncio.Queue[str]] = {}
GROUP_MESSAGE_WORKERS: dict[int, asyncio.Task[None]] = {}
GROUP_MESSAGE_PENDING: dict[int, dict[str, int]] = {}
GROUP_MESSAGE_RECENT: dict[int, tuple[str, float]] = {}

# 记录已经处理过的退出事件；玩家重新上线后会清除对应记录。
PLAYER_QUIT_EVENTS: dict[str, set[str]] = {}

# 全局轮询任务。
MONITOR_TASK: asyncio.Task[None] | None = None


def copy_server_state(state: ServerPlayerState) -> ServerPlayerState:
    """复制服务器状态快照，避免比较时受到后续原地修改影响。"""

    return ServerPlayerState(
        available=state.available,
        online_count=state.online_count,
        players=set(state.players),
        names_complete=state.names_complete,
        initialized=state.initialized,
    )

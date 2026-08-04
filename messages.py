from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable

from nonebot import logger
from nonebot.adapters.onebot.v11 import Bot as OneBotV11Bot

from .bots import get_onebot
from .config import get_poll_interval, get_target_group_ids, load_targets
from .state import (
    GROUP_MESSAGE_PENDING,
    GROUP_MESSAGE_QUEUES,
    GROUP_MESSAGE_WORKERS,
)


SendMessage = Callable[[int, str], Awaitable[bool]]
RetryInterval = Callable[[], float]
TargetsLoader = Callable[[], dict[str, list[int]]]
GroupIdsResolver = Callable[[dict[str, list[int]], str], list[int]]
WorkerFactory = Callable[[int], asyncio.Queue[str]]


async def send_group_message(group_id: int, message: str) -> bool:
    """尝试向指定 QQ 群发送一次消息，并返回是否成功。"""

    onebot: OneBotV11Bot | None = get_onebot()
    if onebot is None:
        return False

    try:
        await onebot.send_group_msg(group_id=group_id, message=message)
    except Exception as exc:
        logger.debug(f"发送 Minecraft 消息到 QQ 群 {group_id} 失败: {exc}")
        return False
    return True


async def group_message_worker(
    group_id: int,
    message_queue: asyncio.Queue[str],
    *,
    send_message: SendMessage = send_group_message,
    retry_interval: RetryInterval = get_poll_interval,
) -> None:
    """按入队顺序发送群消息，失败时持续重试当前消息。"""

    while True:
        message = await message_queue.get()
        failed_attempts = 0
        try:
            while not await send_message(group_id, message):
                failed_attempts += 1
                if failed_attempts == 1 or failed_attempts % 12 == 0:
                    logger.warning(
                        f"Minecraft 消息发送到 QQ 群 {group_id} 失败，"
                        f"将在 {retry_interval():g} 秒后继续重试"
                    )
                await asyncio.sleep(retry_interval())
        finally:
            message_queue.task_done()
            pending_messages = GROUP_MESSAGE_PENDING.get(group_id)
            if pending_messages is not None:
                pending_messages.discard(message)
                if not pending_messages:
                    GROUP_MESSAGE_PENDING.pop(group_id, None)


def ensure_group_message_worker(group_id: int) -> asyncio.Queue[str]:
    """确保目标群存在唯一的可靠发送队列和后台任务。"""

    message_queue = GROUP_MESSAGE_QUEUES.setdefault(group_id, asyncio.Queue())
    worker = GROUP_MESSAGE_WORKERS.get(group_id)
    if worker is None or worker.done():
        GROUP_MESSAGE_WORKERS[group_id] = asyncio.create_task(
            group_message_worker(group_id, message_queue),
            name=f"minecraft-message-worker-{group_id}",
        )
    return message_queue


async def broadcast_to_targets(
    server_name: str,
    message: str,
    *,
    targets_loader: TargetsLoader = load_targets,
    group_ids_resolver: GroupIdsResolver = get_target_group_ids,
    worker_factory: WorkerFactory = ensure_group_message_worker,
) -> None:
    """将消息加入服务器对应目标群的可靠发送队列。"""

    group_ids = group_ids_resolver(targets_loader(), server_name)
    if not group_ids:
        logger.debug(f"服务器 {server_name} 未配置 Minecraft 工具目标群")
        return

    for group_id in group_ids:
        pending_messages = GROUP_MESSAGE_PENDING.setdefault(group_id, set())
        if message in pending_messages:
            logger.debug(
                f"忽略 QQ 群 {group_id} 中重复入队的 Minecraft 消息: {message}"
            )
            continue
        pending_messages.add(message)
        await worker_factory(group_id).put(message)

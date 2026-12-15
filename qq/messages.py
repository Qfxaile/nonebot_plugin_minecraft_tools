from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable

from nonebot import get_bots
from nonebot.adapters.onebot.v11 import Bot as OneBotV11Bot
from nonebot.adapters.onebot.v11 import MessageSegment

from ..core.config import get_group_id, get_poll_interval
from ..core.log import logger
from ..core.presence import GroupMessageReceipt, PresenceNotice
from ..core.state import (
    GROUP_MESSAGE_PENDING,
    GROUP_MESSAGE_QUEUES,
    GROUP_MESSAGE_RECENT,
    GROUP_MESSAGE_WORKERS,
    PRESENCE_RECALL_TASKS,
    PRESENCE_WINDOW,
)


SendMessage = Callable[[int, str], Awaitable[bool]]
RetryInterval = Callable[[], float]
GroupIdLoader = Callable[[], int]
GroupMessage = str | PresenceNotice
WorkerFactory = Callable[[int], asyncio.Queue[GroupMessage]]

MAX_GROUP_MESSAGE_QUEUE_SIZE = 500
MAX_GROUP_MESSAGE_ATTEMPTS = 60
DUPLICATE_MESSAGE_WINDOW = 2.0
MAX_RECALL_AGE = 120.0
MAX_RECALL_TIMEOUT = 5.0


def get_onebot() -> OneBotV11Bot | None:
    """获取当前连接的 OneBot V11 实例。"""

    return next(
        (bot for bot in get_bots().values() if isinstance(bot, OneBotV11Bot)),
        None,
    )


async def send_group_message(group_id: int, message: str) -> bool:
    """尝试向唯一目标 QQ 群发送一次消息。"""

    return await _send_group_message(group_id, message) is not None


async def _send_group_message(group_id: int, message: str) -> GroupMessageReceipt | None:
    onebot = get_onebot()
    if onebot is None:
        logger.debug(f"发送 Minecraft 消息到 QQ 群 {group_id} 失败：OneBot 未连接")
        return None
    sent_at = time.monotonic()
    try:
        result = await onebot.send_group_msg(
            group_id=group_id,
            message=MessageSegment.text(message),
        )
    except Exception as exc:
        logger.debug(f"发送 Minecraft 消息到 QQ 群 {group_id} 失败: {exc}")
        return None
    logger.info(f"Minecraft 消息已发送到 QQ 群 {group_id}")
    message_id = result.get("message_id") if isinstance(result, dict) else None
    return GroupMessageReceipt(
        onebot, message_id if type(message_id) is int else None, sent_at
    )


async def _recall_presence_notice(receipt: GroupMessageReceipt) -> None:
    remaining = MAX_RECALL_AGE - (time.monotonic() - receipt.sent_at)
    if remaining <= 0 or receipt.message_id is None:
        return
    try:
        await asyncio.wait_for(
            receipt.bot.delete_msg(message_id=receipt.message_id),
            timeout=min(remaining, MAX_RECALL_TIMEOUT),
        )
    except Exception as exc:
        logger.warning(f"撤回 Minecraft 上下线通知 {receipt.message_id} 失败: {exc}")


def _schedule_presence_recall(notice: PresenceNotice) -> None:
    if notice.receipt is None or notice.receipt.message_id is None:
        return
    task = asyncio.create_task(_recall_presence_notice(notice.receipt))
    PRESENCE_RECALL_TASKS.add(task)
    task.add_done_callback(PRESENCE_RECALL_TASKS.discard)


async def _deliver_presence_notice(group_id: int, notice: PresenceNotice) -> bool:
    if notice.cancelled:
        return True
    notice.receipt = await _send_group_message(group_id, notice.text)
    if notice.cancelled:
        # 发送期间触发抑制时，拿到消息 ID 后立即补撤回。
        _schedule_presence_recall(notice)
        return True
    return notice.receipt is not None


def enqueue_presence_notice(
    player: str, message: str, window: float, *, joined: bool, observed_at: float
) -> None:
    """发送进出通知，并在玩家短时间重进时取消这对通知。"""

    try:
        group_id = get_group_id()
    except ValueError as exc:
        logger.error(f"Minecraft RCON 群配置无效: {exc}")
        return

    notice = PresenceNotice(message)
    previous = PRESENCE_WINDOW.record(
        group_id, player, notice, observed_at, window, joined=joined
    )
    if previous is not None:
        _schedule_presence_recall(previous)
        return
    _enqueue_group_message(group_id, ensure_group_message_worker(group_id), notice)


async def group_message_worker(
    group_id: int,
    message_queue: asyncio.Queue[GroupMessage],
    *,
    send_message: SendMessage = send_group_message,
    retry_interval: RetryInterval = get_poll_interval,
    max_attempts: int = MAX_GROUP_MESSAGE_ATTEMPTS,
) -> None:
    """按入队顺序发送消息，超过重试上限后跳过永久失败消息。"""

    logger.info(f"Minecraft QQ 群 {group_id} 消息发送任务已启动")
    try:
        while True:
            message = await message_queue.get()
            failed_attempts = 0
            try:
                while True:
                    if isinstance(message, PresenceNotice):
                        delivered = await _deliver_presence_notice(group_id, message)
                    else:
                        delivered = await send_message(group_id, message)
                    if delivered:
                        break
                    failed_attempts += 1
                    if failed_attempts >= max_attempts:
                        logger.error(
                            f"Minecraft 消息发送到 QQ 群 {group_id} 连续失败 "
                            f"{failed_attempts} 次，已跳过该消息"
                        )
                        break
                    if failed_attempts == 1 or failed_attempts % 12 == 0:
                        logger.warning(
                            f"Minecraft 消息发送到 QQ 群 {group_id} 失败，"
                            f"将在 {retry_interval():g} 秒后继续重试"
                        )
                    await asyncio.sleep(retry_interval())
            finally:
                message_queue.task_done()
                pending_messages = GROUP_MESSAGE_PENDING.get(group_id)
                if isinstance(message, str) and pending_messages is not None:
                    remaining = pending_messages.get(message, 0) - 1
                    if remaining > 0:
                        pending_messages[message] = remaining
                    else:
                        pending_messages.pop(message, None)
                    if not pending_messages:
                        GROUP_MESSAGE_PENDING.pop(group_id, None)
    except asyncio.CancelledError:
        logger.info(f"Minecraft QQ 群 {group_id} 消息发送任务已停止")
        raise


def ensure_group_message_worker(group_id: int) -> asyncio.Queue[GroupMessage]:
    """确保目标群存在唯一的可靠发送队列和后台任务。"""

    message_queue = GROUP_MESSAGE_QUEUES.setdefault(
        group_id,
        asyncio.Queue(maxsize=MAX_GROUP_MESSAGE_QUEUE_SIZE),
    )
    worker = GROUP_MESSAGE_WORKERS.get(group_id)
    if worker is None or worker.done():
        GROUP_MESSAGE_WORKERS[group_id] = asyncio.create_task(
            group_message_worker(group_id, message_queue),
            name=f"minecraft-message-worker-{group_id}",
        )
        logger.info(f"已创建 Minecraft QQ 群 {group_id} 消息发送任务")
    return message_queue


async def broadcast_to_group(
    message: str,
    *,
    group_id_loader: GroupIdLoader = get_group_id,
    worker_factory: WorkerFactory = ensure_group_message_worker,
) -> None:
    """将消息加入唯一目标群的可靠发送队列。"""

    try:
        group_id = group_id_loader()
    except ValueError as exc:
        logger.error(f"Minecraft RCON 群配置无效: {exc}")
        return

    now = time.monotonic()
    recent_message = GROUP_MESSAGE_RECENT.get(group_id)
    if (
        recent_message is not None
        and recent_message[0] == message
        and now - recent_message[1] <= DUPLICATE_MESSAGE_WINDOW
    ):
        logger.debug(f"忽略 QQ 群 {group_id} 中短时间重复的 Minecraft 消息")
        return

    message_queue = worker_factory(group_id)
    if _enqueue_group_message(group_id, message_queue, message):
        pending_messages = GROUP_MESSAGE_PENDING.setdefault(group_id, {})
        pending_messages[message] = pending_messages.get(message, 0) + 1
        GROUP_MESSAGE_RECENT[group_id] = (message, now)


def _enqueue_group_message(
    group_id: int, message_queue: asyncio.Queue[GroupMessage], message: GroupMessage
) -> bool:
    try:
        message_queue.put_nowait(message)
    except asyncio.QueueFull:
        logger.error(
            f"QQ 群 {group_id} 的 Minecraft 消息队列已达到 "
            f"{message_queue.maxsize} 条，已丢弃最新消息"
        )
        return False
    logger.debug(
        f"Minecraft 消息已加入 QQ 群 {group_id} 发送队列，"
        f"当前队列长度 {message_queue.qsize()}"
    )
    return True

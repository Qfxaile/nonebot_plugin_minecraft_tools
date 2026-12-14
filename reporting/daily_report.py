from __future__ import annotations

import asyncio

from nonebot.adapters.onebot.v11 import MessageSegment
from nonebot_plugin_apscheduler import scheduler

from ..core.config import SERVER_NAME, get_daily_report_time, get_group_id
from ..core.log import logger
from ..qq.handlers import build_playtime_result
from ..qq.messages import get_onebot
from .playtime_cards import render_playtime_card


DAILY_REPORT_HOUR, DAILY_REPORT_MINUTE, DAILY_REPORT_SECOND = (
    get_daily_report_time()
)


@scheduler.scheduled_job(
    "cron",
    hour=DAILY_REPORT_HOUR,
    minute=DAILY_REPORT_MINUTE,
    second=DAILY_REPORT_SECOND,
    id="minecraft_tools_daily_playtime",
)
async def send_daily_playtime_report() -> None:
    """每天按配置时间向唯一目标群发送一次 MC 时长统计。"""

    logger.info("开始生成 Minecraft 每日游玩时长报告")
    onebot = get_onebot()
    if onebot is None:
        logger.warning("每日 Minecraft 时长日报跳过：当前没有 OneBot 连接")
        return

    try:
        group_id = get_group_id()
    except ValueError as exc:
        logger.error(f"每日 Minecraft 时长日报跳过：配置无效: {exc}")
        return

    try:
        text_message, card_title, card_sections = await asyncio.to_thread(
            build_playtime_result,
            [SERVER_NAME],
        )
        image_data = await render_playtime_card(card_title, card_sections)
        message = (
            MessageSegment.image(image_data)
            if image_data is not None
            else text_message
        )
        await onebot.send_group_msg(group_id=group_id, message=message)
        message_type = "图片" if image_data is not None else "文字"
        logger.info(
            f"Minecraft 每日游玩时长报告已发送到群 {group_id}，"
            f"消息类型: {message_type}"
        )
    except Exception:
        logger.exception(f"发送每日 Minecraft 时长日报到群 {group_id} 失败")


__all__ = ["send_daily_playtime_report"]

from __future__ import annotations

import asyncio

from nonebot import logger
from nonebot.adapters.onebot.v11 import MessageSegment
from nonebot_plugin_apscheduler import scheduler

from .bots import get_onebot
from .config import load_targets
from .handlers import build_playtime_result, servers_for_group
from .playtime_cards import render_playtime_card


@scheduler.scheduled_job(
    "cron",
    hour=0,
    minute=0,
    id="minecraft_tools_daily_playtime",
)
async def send_daily_playtime_report() -> None:
    """每天零点向所有配置目标群发送一次 MC 时长统计。"""

    onebot = get_onebot()
    if onebot is None:
        logger.debug("每日 Minecraft 时长日报跳过：当前没有 OneBot 连接")
        return

    group_ids = {
        group_id
        for configured_group_ids in load_targets().values()
        for group_id in configured_group_ids
    }
    for group_id in sorted(group_ids):
        try:
            server_names = await asyncio.to_thread(servers_for_group, group_id)
            if not server_names:
                logger.debug(f"每日 Minecraft 时长日报跳过群 {group_id}：没有可用服务器")
                continue
            text_message, card_title, card_sections = await asyncio.to_thread(
                build_playtime_result,
                server_names,
            )
            image_data = await render_playtime_card(card_title, card_sections)
            message = (
                MessageSegment.image(image_data)
                if image_data is not None
                else text_message
            )
            await onebot.send_group_msg(group_id=group_id, message=message)
        except Exception:
            logger.exception(f"发送每日 Minecraft 时长日报到群 {group_id} 失败")


__all__ = ["send_daily_playtime_report"]

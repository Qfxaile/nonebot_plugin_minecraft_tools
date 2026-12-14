from __future__ import annotations

import asyncio
from datetime import datetime
from typing import Any

from nonebot import require


require("nonebot_plugin_htmlrender")
from nonebot_plugin_htmlrender import render_template

from ..core.log import logger
from .card_assets import TEMPLATES_DIR, random_background_uri


TEMPLATE_DIR = TEMPLATES_DIR / "help"
TEMPLATE_NAME = "mc_help_card.html"
CARD_VIEWPORT_WIDTH = 720
HELP_RENDER_SEMAPHORE = asyncio.Semaphore(1)

_HELP_SECTION_DATA = (
    (
        "基础查询",
        "所有成员",
        (
            ("/MC帮助", "查看本帮助"),
            ("/MC状态", "查看服务器在线状态"),
            ("/本次MC时长", "查看本次在线时长"),
            ("/今日MC时长", "查看今日时长"),
            ("/本周MC时长", "查看本周时长"),
            ("/本月MC时长", "查看本月时长"),
            ("/总MC时长", "查看累计时长"),
            ("/MC时长 [玩家名]", "查看完整时长统计"),
        ),
    ),
    (
        "账号绑定",
        "本人绑定：所有成员；绑定管理：超级用户",
        (
            ("/MC绑定 <MC名>", "绑定自己的 MC 账号"),
            ("/MC解绑 <MC名>", "解绑自己的 MC 账号"),
            ("/MC绑定列表", "查看自己的绑定列表"),
            ("/MC代绑 <QQ号> <MC名>", "为群成员绑定 MC 账号"),
            ("/MC代解绑 <QQ号> <MC名>", "为群成员解绑 MC 账号"),
            ("/MC全部绑定", "私聊接收全部绑定记录"),
        ),
    ),
    (
        "服务器策略",
        "超级用户",
        (
            ("/MC设置OP @成员", "授权成员全部已绑定账号的 OP"),
            ("/MC取消OP @成员", "取消授权并撤销在线账号 OP"),
            ("/MC设置 死亡不掉落 <开|关>", "配置 keepInventory"),
            ("/MC设置 防爆保护 <开|关>", "开启保护时同步 mobGriefing false"),
            ("/MC配置", "查看当前策略配置"),
        ),
    ),
    (
        "管理员指令",
        "超级用户",
        (
            ("/MC指令 <命令>", "执行 Minecraft 服务端命令"),
        ),
    ),
    (
        "聊天转发",
        "所有成员",
        (
            ("普通群消息", "会转发到 Minecraft 聊天栏"),
            ("策略和查询命令", "不会转发到 Minecraft"),
        ),
    ),
)


def help_card_sections() -> tuple[dict[str, Any], ...]:
    """返回帮助卡片使用的固定分区数据。"""

    return tuple(
        {
            "title": title,
            "permission": permission,
            "items": tuple(
                {"command": command, "description": description}
                for command, description in items
            ),
        }
        for title, permission, items in _HELP_SECTION_DATA
    )


def build_mc_help_text() -> str:
    """构建帮助文字，作为卡片不可用时的稳定回退。"""

    lines = ["📖 Minecraft 工具帮助"]
    for title, permission, items in _HELP_SECTION_DATA:
        lines.append(f"\n【{title}｜{permission}】")
        lines.extend(f"{command}：{description}" for command, description in items)
    return "\n".join(lines)


MC_HELP_TEXT = build_mc_help_text()


def _render_help_card_sections() -> tuple[dict[str, Any], ...]:
    """准备 htmlrender 使用的帮助数据，避免命令被误识别为本地路径。"""

    # htmlrender 会递归解析模板变量中的本地资源；以 `/` 开头的命令（如
    # `/MC帮助`）会被误判为绝对路径。把斜杠作为模板字面量显示，传入的
    # command 本身不再以斜杠开头。
    rendered_sections: list[dict[str, Any]] = []
    for section in help_card_sections():
        rendered_items: list[dict[str, Any]] = []
        for item in section["items"]:
            command = str(item["command"])
            has_leading_slash = command.startswith("/")
            rendered_items.append(
                {
                    "command": command[1:] if has_leading_slash else command,
                    "has_leading_slash": has_leading_slash,
                    "description": item["description"],
                }
            )
        rendered_sections.append(
            {
                "title": section["title"],
                "permission": section["permission"],
                "items": tuple(rendered_items),
            }
        )
    return tuple(rendered_sections)


async def render_mc_help_card() -> bytes | None:
    """渲染帮助卡片；渲染繁忙或失败时返回 None。"""

    if HELP_RENDER_SEMAPHORE.locked():
        logger.debug("Minecraft 帮助卡片渲染繁忙，将回退到文字消息")
        return None

    try:
        async with HELP_RENDER_SEMAPHORE:
            rendered = await render_template(
                str(TEMPLATE_DIR),
                TEMPLATE_NAME,
                {
                    "title": "Minecraft 工具帮助",
                    "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
                    "background_image": random_background_uri(),
                    "sections": _render_help_card_sections(),
                },
                width=CARD_VIEWPORT_WIDTH,
                height=None,
                device_pixel_ratio=1.5,
                image_format="jpeg",
                quality=86,
                timeout_seconds=30,
            )
        return rendered.data
    except Exception:
        logger.exception("渲染 Minecraft 帮助卡片失败，将回退到文字消息")
        return None


__all__ = [
    "MC_HELP_TEXT",
    "build_mc_help_text",
    "help_card_sections",
    "render_mc_help_card",
]

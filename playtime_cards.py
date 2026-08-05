from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
import random
from typing import Any

from nonebot import get_driver, logger, require


# htmlrender 作为库插件按需加载；浏览器实例由本模块复用。
require("nonebot_plugin_htmlrender")
from nonebot_plugin_htmlrender.backend import build_backend
from nonebot_plugin_htmlrender.consts import RenderBackend
from nonebot_plugin_htmlrender.render import Render, create_render

from .formatters import format_duration


TEMPLATE_DIR = Path(__file__).parent / "templates" / "playtime"
BACKGROUND_DIR = TEMPLATE_DIR / "backgrounds"
TEMPLATE_NAME = "playtime_card.html"
CARD_VIEWPORT_WIDTH = 720
BACKGROUND_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp"}
PERIOD_LABELS = {
    "current": ("本次在线时长", "cyan"),
    "today": ("今日总时长", "cyan"),
    "week": ("本周总时长", "blue"),
    "month": ("本月总时长", "purple"),
    "total": ("总时长", "gold"),
}


@dataclass(frozen=True)
class PlaytimeCardMetric:
    """时长卡片中的单项指标。"""

    label: str
    value: str
    seconds: float
    tone: str = "cyan"


@dataclass(frozen=True)
class PlaytimeCardPlayer:
    """时长卡片中的玩家信息。"""

    name: str
    online: bool
    metrics: tuple[PlaytimeCardMetric, ...]


@dataclass(frozen=True)
class PlaytimeCardSection:
    """单个服务器在时长卡片中的分区。"""

    server_name: str
    players: tuple[PlaytimeCardPlayer, ...] = ()
    message: str | None = None


def build_playtime_card_player(
    player_name: str,
    stats: dict[str, Any],
    *,
    period: str | None,
) -> PlaytimeCardPlayer:
    """将游玩时长统计转换为模板使用的玩家卡片数据。"""

    if period is not None:
        label, tone = PERIOD_LABELS[period]
        metrics = (
            PlaytimeCardMetric(
                label,
                format_duration(float(stats[period])),
                float(stats[period]),
                tone,
            ),
        )
    else:
        metrics = (
            PlaytimeCardMetric(
                "本次在线",
                format_duration(float(stats["current"])),
                float(stats["current"]),
                "cyan",
            ),
            PlaytimeCardMetric(
                "今日",
                format_duration(float(stats["today"])),
                float(stats["today"]),
                "green",
            ),
            PlaytimeCardMetric(
                "本周",
                format_duration(float(stats["week"])),
                float(stats["week"]),
                "blue",
            ),
            PlaytimeCardMetric(
                "本月",
                format_duration(float(stats["month"])),
                float(stats["month"]),
                "purple",
            ),
            PlaytimeCardMetric(
                "总时长",
                format_duration(float(stats["total"])),
                float(stats["total"]),
                "gold",
            ),
        )
    return PlaytimeCardPlayer(
        name=player_name,
        online=bool(stats.get("online")),
        metrics=metrics,
    )


_render: Render | None = None
_render_lock = asyncio.Lock()


def _get_render() -> Render:
    """创建并缓存明确使用 Playwright 后端的渲染实例。"""

    global _render
    if _render is None:
        _render = create_render(backend=build_backend(RenderBackend.PLAYWRIGHT))
    return _render


def _background_images() -> tuple[Path, ...]:
    """返回模板目录中的可用背景图片。"""

    return tuple(
        path
        for path in sorted(BACKGROUND_DIR.iterdir())
        if path.is_file() and path.suffix.casefold() in BACKGROUND_SUFFIXES
    )


def _rank_groups(players: tuple[PlaytimeCardPlayer, ...]) -> list[dict[str, Any]]:
    """按时长周期分组，并为每组生成玩家排名与横条占比。"""

    group_definitions: list[PlaytimeCardMetric] = []
    known_labels: set[str] = set()
    for player in players:
        for metric in player.metrics:
            if metric.label not in known_labels:
                known_labels.add(metric.label)
                group_definitions.append(metric)

    groups: list[dict[str, Any]] = []
    show_rank = len(players) > 1
    for definition in group_definitions:
        ranked: list[tuple[PlaytimeCardPlayer, PlaytimeCardMetric]] = []
        for player in players:
            metric = next(
                (item for item in player.metrics if item.label == definition.label),
                None,
            )
            if metric is not None:
                ranked.append((player, metric))
        ranked.sort(key=lambda item: (-item[1].seconds, item[0].name.casefold()))
        maximum = max((metric.seconds for _, metric in ranked), default=0.0)
        entries: list[dict[str, Any]] = []
        last_seconds: float | None = None
        current_rank = 0
        for index, (player, metric) in enumerate(ranked, start=1):
            if last_seconds is None or metric.seconds != last_seconds:
                current_rank = index
                last_seconds = metric.seconds
            percent = 0.0
            if maximum > 0 and metric.seconds > 0:
                percent = max(4.0, metric.seconds / maximum * 100)
            entries.append(
                {
                    "rank": current_rank,
                    "name": player.name,
                    "online": player.online,
                    "value": metric.value,
                    "percent": round(percent, 2),
                }
            )
        groups.append(
            {
                "label": definition.label,
                "tone": definition.tone,
                "show_rank": show_rank,
                "entries": entries,
            }
        )
    return groups


def _section(section: PlaytimeCardSection) -> dict[str, Any]:
    return {
        "server_name": section.server_name,
        "message": section.message,
        "player_count": len(section.players),
        "groups": _rank_groups(section.players),
    }


async def render_playtime_card(
    title: str,
    sections: list[PlaytimeCardSection],
) -> bytes | None:
    """将时长统计渲染为压缩 JPEG；失败时返回 None，由调用方发送文字。"""

    try:
        # 多个群消息可能同时触发查询，避免重复初始化浏览器上下文。
        async with _render_lock:
            renderer = _get_render()
            background_images = _background_images()
            background_image = (
                random.choice(background_images).as_uri()
                if background_images
                else None
            )
            return await renderer.render_template(
                str(TEMPLATE_DIR),
                template_name=TEMPLATE_NAME,
                templates={
                    "title": title,
                    "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
                    "background_image": background_image,
                    "sections": [_section(section) for section in sections],
                },
                pages={
                    "viewport": {
                        "width": CARD_VIEWPORT_WIDTH,
                        "height": 10,
                    },
                    "base_url": f"{TEMPLATE_DIR.as_uri()}/",
                },
                image_type="jpeg",
                quality=80,
                device_scale_factor=1.5,
                screenshot_timeout=30_000,
                resolve_resources=False,
            )
    except Exception:
        logger.exception("渲染 Minecraft 游玩时长图片失败，将回退到文字消息")
        return None


async def shutdown_playtime_card_renderer() -> None:
    """关闭插件创建的浏览器实例。"""

    global _render
    if _render is None:
        return
    try:
        await _render.shutdown_render()
    finally:
        _render = None


@get_driver().on_shutdown
async def _shutdown_playtime_card_renderer() -> None:
    await shutdown_playtime_card_renderer()


__all__ = [
    "PlaytimeCardMetric",
    "PlaytimeCardPlayer",
    "PlaytimeCardSection",
    "_rank_groups",
    "build_playtime_card_player",
    "render_playtime_card",
    "shutdown_playtime_card_renderer",
]

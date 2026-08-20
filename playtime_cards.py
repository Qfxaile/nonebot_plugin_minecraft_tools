from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
import random
from typing import Any

from nonebot import require


# htmlrender 作为库插件按需加载。
require("nonebot_plugin_htmlrender")
from nonebot_plugin_htmlrender import render_template

from .formatters import format_duration
from .log import logger


TEMPLATE_DIR = Path(__file__).parent / "templates" / "playtime"
BACKGROUND_DIR = TEMPLATE_DIR / "backgrounds"
TEMPLATE_NAME = "playtime_card.html"
CARD_VIEWPORT_WIDTH = 720
MAX_PLAYTIME_CARD_PLAYERS = 10
BACKGROUND_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp"}
PLAYTIME_RENDER_SEMAPHORE = asyncio.Semaphore(1)
PERIOD_LABELS = {
    "current": ("本次在线时长", "cyan"),
    "today": ("今日总时长", "cyan"),
    "week": ("本周总时长", "blue"),
    "month": ("本月总时长", "purple"),
    "total": ("总时长", "gold"),
}
FULL_STATISTICS_METRIC_ORDER = (
    "本次在线",
    "今日",
    "本周",
    "本月",
    "总时长",
)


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
        seconds = float(stats[period])
        metrics = (
            PlaytimeCardMetric(label, format_duration(seconds), seconds, tone),
        ) if seconds > 0 else ()
    else:
        metric_definitions = (
            ("current", "本次在线", "cyan"),
            ("today", "今日", "green"),
            ("week", "本周", "blue"),
            ("month", "本月", "purple"),
            ("total", "总时长", "gold"),
        )
        metrics = tuple(
            PlaytimeCardMetric(label, format_duration(seconds), seconds, tone)
            for key, label, tone in metric_definitions
            if (seconds := float(stats[key])) > 0
        )
    return PlaytimeCardPlayer(
        name=player_name,
        online=bool(stats.get("online")),
        metrics=metrics,
    )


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
    metric_order = {
        label: index for index, label in enumerate(FULL_STATISTICS_METRIC_ORDER)
    }
    group_definitions.sort(
        key=lambda metric: metric_order.get(metric.label, len(metric_order))
    )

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

    if PLAYTIME_RENDER_SEMAPHORE.locked():
        logger.debug("Minecraft 游玩时长图片渲染繁忙，将回退到文字消息")
        return None

    try:
        async with PLAYTIME_RENDER_SEMAPHORE:
            background_images = _background_images()
            background_image = (
                random.choice(background_images).as_uri()
                if background_images
                else None
            )
            rendered = await render_template(
                str(TEMPLATE_DIR),
                TEMPLATE_NAME,
                {
                    "title": title,
                    "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
                    "background_image": background_image,
                    "sections": [_section(section) for section in sections],
                },
                width=CARD_VIEWPORT_WIDTH,
                height=None,
                device_pixel_ratio=1.5,
                image_format="jpeg",
                quality=80,
                timeout_seconds=30,
            )
        return rendered.data
    except Exception:
        logger.exception("渲染 Minecraft 游玩时长图片失败，将回退到文字消息")
        return None


__all__ = [
    "PlaytimeCardMetric",
    "PlaytimeCardPlayer",
    "PlaytimeCardSection",
    "MAX_PLAYTIME_CARD_PLAYERS",
    "_rank_groups",
    "build_playtime_card_player",
    "render_playtime_card",
]

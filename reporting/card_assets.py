from __future__ import annotations

import random
from pathlib import Path

from ..core.config import PLUGIN_DIR


TEMPLATES_DIR = PLUGIN_DIR / "templates"
BACKGROUND_DIR = TEMPLATES_DIR / "backgrounds"
BACKGROUND_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp"}


def background_images() -> tuple[Path, ...]:
    """返回所有卡片共用的可用背景图片。"""

    if not BACKGROUND_DIR.is_dir():
        return ()
    return tuple(
        path
        for path in sorted(BACKGROUND_DIR.iterdir())
        if path.is_file() and path.suffix.casefold() in BACKGROUND_SUFFIXES
    )


def random_background_uri() -> str | None:
    """随机选择一张背景，并返回 htmlrender 可读取的 file URI。"""

    images = background_images()
    return random.choice(images).as_uri() if images else None


__all__ = [
    "BACKGROUND_DIR",
    "BACKGROUND_SUFFIXES",
    "TEMPLATES_DIR",
    "background_images",
    "random_background_uri",
]

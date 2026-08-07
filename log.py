from __future__ import annotations

from typing import Any

from loguru import logger as base_logger


LOGGER_NAME = "minecraft_tools"


def _use_short_source_name(record: dict[str, Any]) -> None:
    """将本插件日志的来源名统一缩短为固定名称。"""

    record["name"] = LOGGER_NAME


logger = base_logger.patch(_use_short_source_name)


__all__ = ["LOGGER_NAME", "logger"]

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

from nonebot import get_driver, logger


PLUGIN_DIR = Path(__file__).parent
TRANSLATIONS_FILE = PLUGIN_DIR / "command_translations.json"

CONFIG_KEY_TARGETS = "minecraft_tool_targets"
CONFIG_KEY_FILE = "minecraft_tool_config"
CONFIG_KEY_MONITOR_ENABLED = "minecraft_monitor_enabled"
CONFIG_KEY_POLL_INTERVAL = "minecraft_poll_interval"

DEFAULT_POLL_INTERVAL = 5.0
MIN_POLL_INTERVAL = 1.0
RCON_COMMAND_TIMEOUT = 10.0

LEGACY_CONFIG_KEY_TARGETS = "mc_command_forward_targets"
LEGACY_CONFIG_KEY_FILE = "mc_command_forward_config"


def _parse_group_ids(value: Any) -> list[int]:
    """将单个服务器配置的群号整理为不重复的整数列表。"""

    if value is None:
        return []

    raw_group_ids = value if isinstance(value, (list, tuple, set)) else [value]
    group_ids: list[int] = []
    for raw_group_id in raw_group_ids:
        try:
            group_id = int(raw_group_id)
        except (TypeError, ValueError):
            logger.warning(f"忽略无效的 QQ 群号配置: {raw_group_id!r}")
            continue
        if group_id not in group_ids:
            group_ids.append(group_id)
    return group_ids


def _parse_targets(raw_targets: Any) -> dict[str, list[int]]:
    """解析服务器名称到 QQ 群号列表的映射。"""

    if not raw_targets:
        return {}

    if isinstance(raw_targets, str):
        try:
            raw_targets = json.loads(raw_targets)
        except json.JSONDecodeError as exc:
            logger.error(f"MINECRAFT_TOOL_TARGETS 不是合法 JSON: {exc}")
            return {}

    if not isinstance(raw_targets, dict):
        logger.error("MINECRAFT_TOOL_TARGETS 必须是 JSON 对象或字典")
        return {}

    targets: dict[str, list[int]] = {}
    for raw_server_name, raw_group_ids in raw_targets.items():
        server_name = str(raw_server_name).strip()
        if not server_name:
            logger.warning("忽略空服务器名的 Minecraft 工具配置")
            continue
        group_ids = _parse_group_ids(raw_group_ids)
        if group_ids:
            targets[server_name] = group_ids
    return targets


def _load_targets_from_file(config_file: str | Path | None) -> dict[str, list[int]]:
    """从独立 JSON 文件读取服务器到群号的映射。"""

    if not config_file:
        return {}

    path = Path(config_file)
    if not path.is_absolute():
        path = Path.cwd() / path
    if not path.exists():
        logger.warning(f"Minecraft 工具配置文件不存在: {path}")
        return {}

    try:
        with path.open("r", encoding="utf-8") as file:
            data = json.load(file)
    except (OSError, json.JSONDecodeError) as exc:
        logger.error(f"读取 Minecraft 工具配置文件失败: {exc}")
        return {}
    return _parse_targets(data)


def load_targets(config: Any | None = None) -> dict[str, list[int]]:
    """读取新配置，并兼容原 MC 命令转发配置项。"""

    config = config if config is not None else get_driver().config
    config_file = getattr(config, CONFIG_KEY_FILE, None) or getattr(
        config, LEGACY_CONFIG_KEY_FILE, None
    )
    file_targets = _load_targets_from_file(config_file)
    if file_targets:
        return file_targets

    raw_targets = getattr(config, CONFIG_KEY_TARGETS, None) or getattr(
        config, LEGACY_CONFIG_KEY_TARGETS, None
    )
    return _parse_targets(raw_targets)


def get_target_group_ids(
    targets: dict[str, list[int]], server_name: str
) -> list[int]:
    """获取指定服务器和通配配置对应的目标群。"""

    group_ids: list[int] = []
    for candidate_server in (server_name, "*"):
        for group_id in targets.get(candidate_server, []):
            if group_id not in group_ids:
                group_ids.append(group_id)
    return group_ids


def monitor_enabled(config: Any | None = None) -> bool:
    """返回玩家监控是否启用，默认启用。"""

    config = config if config is not None else get_driver().config
    raw_value = getattr(config, CONFIG_KEY_MONITOR_ENABLED, True)
    if isinstance(raw_value, str):
        return raw_value.strip().lower() not in {"0", "false", "no", "off"}
    return bool(raw_value)


def get_poll_interval(config: Any | None = None) -> float:
    """读取轮询间隔，非法配置回退到默认值。"""

    config = config if config is not None else get_driver().config
    raw_value = getattr(config, CONFIG_KEY_POLL_INTERVAL, DEFAULT_POLL_INTERVAL)
    try:
        interval = float(raw_value)
    except (TypeError, ValueError):
        logger.warning(
            f"MINECRAFT_POLL_INTERVAL 配置无效: {raw_value!r}，"
            f"使用默认值 {DEFAULT_POLL_INTERVAL:g} 秒"
        )
        return DEFAULT_POLL_INTERVAL

    if not math.isfinite(interval):
        logger.warning(
            f"MINECRAFT_POLL_INTERVAL 必须是有限数值: {raw_value!r}，"
            f"使用默认值 {DEFAULT_POLL_INTERVAL:g} 秒"
        )
        return DEFAULT_POLL_INTERVAL

    if interval < MIN_POLL_INTERVAL:
        logger.warning(
            f"MINECRAFT_POLL_INTERVAL 不能小于 {MIN_POLL_INTERVAL:g} 秒，"
            f"使用 {MIN_POLL_INTERVAL:g} 秒"
        )
        return MIN_POLL_INTERVAL
    return interval

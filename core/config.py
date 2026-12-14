from __future__ import annotations

import math
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from nonebot import get_driver

from .log import logger


CONFIG_KEY_RCON_HOST = "minecraft_rcon_host"
CONFIG_KEY_RCON_PORT = "minecraft_rcon_port"
CONFIG_KEY_RCON_PASSWORD = "minecraft_rcon_password"
CONFIG_KEY_GROUP_ID = "minecraft_group_id"
CONFIG_KEY_MONITOR_ENABLED = "minecraft_monitor_enabled"
CONFIG_KEY_POLL_INTERVAL = "minecraft_poll_interval"
CONFIG_KEY_PRESENCE_WINDOW = "minecraft_presence_window"
CONFIG_KEY_DAILY_REPORT_TIME = "minecraft_daily_report_time"
CONFIG_KEY_QQ_CHAT_PREFIX = "minecraft_qq_chat_prefix"

# 模板目录和宿主数据路径统一从插件根目录定位。
PLUGIN_DIR = Path(__file__).resolve().parents[1]
SERVER_NAME = "Minecraft"
DEFAULT_POLL_INTERVAL = 5.0
DEFAULT_PRESENCE_WINDOW = 120.0
MIN_POLL_INTERVAL = 1.0
RCON_COMMAND_TIMEOUT = 10.0
DEFAULT_DAILY_REPORT_TIME = "23:59:59"
DEFAULT_QQ_CHAT_PREFIX = "QQ"
_DEFAULT_DAILY_REPORT_TIME_PARTS = (23, 59, 59)
_DAILY_REPORT_TIME_PATTERN = re.compile(
    r"(?P<hour>[01]\d|2[0-3]):(?P<minute>[0-5]\d):(?P<second>[0-5]\d)"
)


@dataclass(frozen=True)
class RconConfig:
    """单个 Minecraft 服务端及其唯一目标群配置。"""

    host: str
    port: int
    password: str
    group_id: int


def load_rcon_config(config: Any | None = None) -> RconConfig:
    """读取并校验单服、单群 RCON 配置。"""

    config = config if config is not None else get_driver().config
    raw_host = getattr(config, CONFIG_KEY_RCON_HOST, None)
    raw_password = getattr(config, CONFIG_KEY_RCON_PASSWORD, None)
    host = "" if raw_host is None else str(raw_host).strip()
    password = "" if raw_password is None else str(raw_password).strip()

    if not host:
        raise ValueError("MINECRAFT_RCON_HOST 不能为空")
    if not password:
        raise ValueError("MINECRAFT_RCON_PASSWORD 不能为空")

    try:
        port = int(getattr(config, CONFIG_KEY_RCON_PORT, ""))
    except (TypeError, ValueError) as exc:
        raise ValueError("MINECRAFT_RCON_PORT 必须是整数") from exc
    if not 1 <= port <= 65535:
        raise ValueError("MINECRAFT_RCON_PORT 必须在 1 到 65535 之间")

    try:
        group_id = int(getattr(config, CONFIG_KEY_GROUP_ID, ""))
    except (TypeError, ValueError) as exc:
        raise ValueError("MINECRAFT_GROUP_ID 必须是整数") from exc
    if group_id <= 0:
        raise ValueError("MINECRAFT_GROUP_ID 必须是正整数")

    return RconConfig(
        host=host,
        port=port,
        password=password,
        group_id=group_id,
    )


def get_group_id(config: Any | None = None) -> int:
    """返回唯一目标 QQ 群号。"""

    return load_rcon_config(config).group_id


def get_qq_chat_prefix(config: Any | None = None) -> str:
    """读取 QQ 到 Minecraft 的聊天前缀，空值回退为 QQ。"""

    config = config if config is not None else get_driver().config
    raw_value = getattr(config, CONFIG_KEY_QQ_CHAT_PREFIX, None)
    value = "" if raw_value is None else str(raw_value).strip()
    return value or DEFAULT_QQ_CHAT_PREFIX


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


def get_presence_window(config: Any | None = None) -> float:
    """读取玩家上下线抑制窗口秒数，0 表示关闭。"""

    config = config if config is not None else get_driver().config
    raw_value = getattr(config, CONFIG_KEY_PRESENCE_WINDOW, DEFAULT_PRESENCE_WINDOW)
    try:
        window = float(raw_value)
    except (TypeError, ValueError):
        window = DEFAULT_PRESENCE_WINDOW
    return window if math.isfinite(window) and window >= 0 else DEFAULT_PRESENCE_WINDOW


def get_daily_report_time(
    config: Any | None = None,
) -> tuple[int, int, int]:
    """读取日报发送时间，非法配置回退到每天 23:59:59。"""

    config = config if config is not None else get_driver().config
    raw_value = getattr(config, CONFIG_KEY_DAILY_REPORT_TIME, None)
    if raw_value is None:
        return _DEFAULT_DAILY_REPORT_TIME_PARTS

    value = raw_value if isinstance(raw_value, str) else str(raw_value)
    match = _DAILY_REPORT_TIME_PATTERN.fullmatch(value)
    if match is None:
        logger.warning(
            f"MINECRAFT_DAILY_REPORT_TIME 配置无效: {raw_value!r}，"
            f"必须使用 HH:MM:SS 24 小时格式，回退到 {DEFAULT_DAILY_REPORT_TIME}"
        )
        return _DEFAULT_DAILY_REPORT_TIME_PARTS

    return (
        int(match.group("hour")),
        int(match.group("minute")),
        int(match.group("second")),
    )

from __future__ import annotations

"""Minecraft Tools 插件入口。

具体业务按职责拆分到配置、状态、翻译、消息、监控和事件处理模块；本文件
只负责插件装配，并保留历史公共函数的兼容入口。
"""

from nonebot import get_driver
from nonebot.plugin import PluginMetadata

from . import bots as _bots
from . import config as _config
from . import daily_report as _daily_report
from . import formatters as _formatters
from . import handlers as _handlers
from . import messages as _messages
from . import monitor as _monitor
from . import state as _state
from . import translations as _translations


__plugin_meta__ = PluginMetadata(
    name="Minecraft Tools",
    description="连接 Minecraft 鹊桥服务与 QQ，提供命令翻译和玩家状态监控。",
    usage=(
        "配置 MINECRAFT_TOOL_TARGETS 后自动推送玩家加入、退出通知；"
        "在目标 QQ 群发送 /MC状态 可查询在线人数和玩家名单，"
        "发送 /MC时长 或 /本次MC时长 可查询玩家游玩时长（默认以毛玻璃图片发送）；"
        "每天 00:00 自动向目标群发送 MC 时长统计。"
    ),
)


# 公共数据模型和运行时状态，保持与旧版本一致的导入路径。
PLUGIN_DIR = _config.PLUGIN_DIR
TRANSLATIONS_FILE = _config.TRANSLATIONS_FILE
CONFIG_KEY_TARGETS = _config.CONFIG_KEY_TARGETS
CONFIG_KEY_FILE = _config.CONFIG_KEY_FILE
CONFIG_KEY_MONITOR_ENABLED = _config.CONFIG_KEY_MONITOR_ENABLED
CONFIG_KEY_POLL_INTERVAL = _config.CONFIG_KEY_POLL_INTERVAL
DEFAULT_POLL_INTERVAL = _config.DEFAULT_POLL_INTERVAL
MIN_POLL_INTERVAL = _config.MIN_POLL_INTERVAL
LEGACY_CONFIG_KEY_TARGETS = _config.LEGACY_CONFIG_KEY_TARGETS
LEGACY_CONFIG_KEY_FILE = _config.LEGACY_CONFIG_KEY_FILE
PLAYER_COUNT_PATTERNS = _formatters.PLAYER_COUNT_PATTERNS
MINECRAFT_COLOR_CODE = _formatters.MINECRAFT_COLOR_CODE
ServerPlayerState = _state.ServerPlayerState
SERVER_STATES = _state.SERVER_STATES
POLL_STATES = _state.POLL_STATES
GROUP_MESSAGE_QUEUES = _state.GROUP_MESSAGE_QUEUES
GROUP_MESSAGE_WORKERS = _state.GROUP_MESSAGE_WORKERS
GROUP_MESSAGE_PENDING = _state.GROUP_MESSAGE_PENDING
GROUP_MESSAGE_RECENT = _state.GROUP_MESSAGE_RECENT
PLAYER_QUIT_EVENTS = _state.PLAYER_QUIT_EVENTS


# 配置与翻译公共接口。
def load_targets() -> dict[str, list[int]]:
    """读取目标配置；保留入口模块对 get_driver 的可替换性。"""

    return _config.load_targets(get_driver().config)


def monitor_enabled() -> bool:
    """返回玩家监控是否启用。"""

    return _config.monitor_enabled(get_driver().config)


def get_poll_interval() -> float:
    """读取轮询间隔；保留入口模块对 get_driver 的可替换性。"""

    return _config.get_poll_interval(get_driver().config)


get_target_group_ids = _config.get_target_group_ids
_parse_group_ids = _config._parse_group_ids
_parse_targets = _config._parse_targets
_load_targets_from_file = _config._load_targets_from_file
load_command_translations = _translations.load_command_translations
_format_translation_template = _translations._format_translation_template
translate_command = _translations.translate_command
format_command_message = _formatters.format_command_message
format_duration = _formatters.format_duration
_format_player_names = _formatters.format_player_names
format_status_card = _formatters.format_status_card
format_change_card = _formatters.format_change_card
format_poll_change_card = _formatters.format_poll_change_card


# Bot 访问与 RCON 状态同步。
_get_onebot = _bots.get_onebot
_get_minecraft_bots = _bots.get_minecraft_bots
_find_minecraft_bot = _bots.find_minecraft_bot
sync_server_state = _bots.sync_server_state


# 消息队列兼容入口。通过显式传入入口层依赖，旧测试中的 patch 仍然有效。
_send_group_message = _messages.send_group_message
_ensure_group_message_worker = _messages.ensure_group_message_worker


async def _group_message_worker(group_id, message_queue):
    """兼容旧入口的群消息 worker。"""

    await _messages.group_message_worker(
        group_id,
        message_queue,
        send_message=_send_group_message,
        retry_interval=get_poll_interval,
    )


async def _broadcast_to_targets(server_name: str, message: str) -> None:
    """兼容旧入口的消息广播函数。"""

    await _messages.broadcast_to_targets(
        server_name,
        message,
        targets_loader=load_targets,
        group_ids_resolver=get_target_group_ids,
        worker_factory=_ensure_group_message_worker,
    )


# 轮询兼容入口。
_parse_list_response = _formatters.parse_list_response
_copy_server_state = _state.copy_server_state
_remember_event_state = _monitor.remember_event_state
_poll_state_changed = _monitor.poll_state_changed
_monitored_server_names = _monitor.monitored_server_names
_monitor_loop = _monitor.monitor_loop


async def poll_server_state(server_name: str):
    """兼容旧入口的单服务器轮询函数。"""

    return await _monitor.poll_server_state(
        server_name,
        find_bot=_find_minecraft_bot,
        broadcast=_broadcast_to_targets,
    )


poll_all_servers_once = _monitor.poll_all_servers_once
start_minecraft_monitor = _monitor.start_minecraft_monitor
stop_minecraft_background_tasks = _monitor.stop_minecraft_background_tasks


# 事件处理兼容入口。
_update_state_from_event = _handlers.update_state_from_event
_servers_for_group = _handlers.servers_for_group
_group_has_target_config = _handlers.group_has_target_config
_mc_status_rule = _handlers.mc_status_rule
mc_command_matcher = _handlers.mc_command_matcher
mc_join_matcher = _handlers.mc_join_matcher
mc_quit_matcher = _handlers.mc_quit_matcher
mc_status_matcher = _handlers.mc_status_matcher
mc_playtime_matcher = _handlers.mc_playtime_matcher


async def handle_player_command(event):
    """兼容旧入口的 Minecraft 命令处理函数。"""

    await _handlers.process_player_command(event, broadcast=_broadcast_to_targets)


async def handle_player_join(bot, event):
    """兼容旧入口的玩家加入处理函数。"""

    await _handlers.process_player_join(
        bot,
        event,
        is_monitor_enabled=monitor_enabled,
        broadcast=_broadcast_to_targets,
    )


async def handle_player_quit(bot, event):
    """兼容旧入口的玩家退出处理函数。"""

    await _handlers.process_player_quit(
        bot,
        event,
        is_monitor_enabled=monitor_enabled,
        broadcast=_broadcast_to_targets,
    )


handle_mc_status = _handlers.handle_mc_status
handle_mc_playtime = _handlers.handle_mc_playtime


def __getattr__(name: str):
    """动态暴露轮询任务，避免导出过期的 None 快照。"""

    if name == "MONITOR_TASK":
        return _state.MONITOR_TASK
    raise AttributeError(name)


__all__ = [
    "GROUP_MESSAGE_PENDING",
    "GROUP_MESSAGE_QUEUES",
    "GROUP_MESSAGE_RECENT",
    "GROUP_MESSAGE_WORKERS",
    "PLAYER_QUIT_EVENTS",
    "POLL_STATES",
    "SERVER_STATES",
    "ServerPlayerState",
    "format_change_card",
    "format_command_message",
    "format_duration",
    "format_poll_change_card",
    "format_status_card",
    "get_poll_interval",
    "get_target_group_ids",
    "handle_mc_playtime",
    "handle_mc_status",
    "handle_player_command",
    "handle_player_join",
    "handle_player_quit",
    "mc_playtime_matcher",
    "load_command_translations",
    "load_targets",
    "monitor_enabled",
    "poll_all_servers_once",
    "poll_server_state",
    "start_minecraft_monitor",
    "stop_minecraft_background_tasks",
    "sync_server_state",
    "translate_command",
]

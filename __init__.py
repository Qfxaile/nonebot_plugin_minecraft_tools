from __future__ import annotations

"""仅通过 RCON 监控 Minecraft 玩家状态的 NoneBot 插件。"""

from nonebot.plugin import PluginMetadata

from .core import state as _state
from .core.config import (
    CONFIG_KEY_GROUP_ID,
    CONFIG_KEY_MONITOR_ENABLED,
    CONFIG_KEY_POLL_INTERVAL,
    CONFIG_KEY_QQ_CHAT_PREFIX,
    CONFIG_KEY_RCON_HOST,
    CONFIG_KEY_RCON_PASSWORD,
    CONFIG_KEY_RCON_PORT,
    DEFAULT_POLL_INTERVAL,
    DEFAULT_QQ_CHAT_PREFIX,
    MIN_POLL_INTERVAL,
    RCON_COMMAND_TIMEOUT,
    SERVER_NAME,
    RconConfig,
    get_group_id,
    get_poll_interval,
    get_qq_chat_prefix,
    load_rcon_config,
    monitor_enabled,
)
from .core.state import ServerPlayerState
from .minecraft.monitor import (
    broadcast_chat_to_minecraft,
    close_rcon_client,
    execute_admin_command,
    execute_list_command,
    poll_all_servers_once,
    poll_server_state,
    query_server_state,
    reconcile_server_policy,
    revoke_server_operator,
    start_minecraft_monitor,
    stop_minecraft_background_tasks,
)
from .minecraft.player_names import (
    MINECRAFT_COLOR_CODE,
    PLAYER_COUNT_PATTERNS,
    parse_list_response,
)
from .minecraft.playtime import (
    bind_minecraft_account,
    get_configured_policy_settings,
    get_minecraft_accounts,
    get_policy_operator_user_ids,
    get_policy_settings,
    set_policy_operator,
    set_policy_setting,
    unbind_minecraft_account,
)
from .minecraft.rcon import (
    RconAuthenticationError,
    RconClient,
    RconCommandResultUnknownError,
    RconError,
    RconProtocolError,
)
from .qq import handlers as _handlers
from .qq.handlers import build_playtime_result
from .qq.messages import broadcast_to_group, group_message_worker
from .reporting import daily_report as _daily_report
from .reporting.formatters import (
    format_duration,
    format_poll_change_card,
    format_status_card,
)
from .reporting.help_cards import build_mc_help_text, render_mc_help_card


__plugin_meta__ = PluginMetadata(
    name="Minecraft Tools",
    description="通过 RCON 连接 Minecraft，管理服务器状态、策略并在 QQ 群与游戏之间转发聊天。",
    usage=(
        "配置 Minecraft RCON 和唯一目标群后自动推送玩家加入、退出通知；"
        "发送 /MC状态 查询在线玩家，发送 /MC时长 查询游玩时长；"
        "发送 /MC帮助 查看全部指令；超级用户可配置 OP、死亡不掉落和防爆保护，"
        "也可发送 /MC指令 <命令> 执行服务端管理员命令；"
        "目标群普通消息会转发到 Minecraft。"
    ),
)


SERVER_STATES = _state.SERVER_STATES
POLL_STATES = _state.POLL_STATES
GROUP_MESSAGE_QUEUES = _state.GROUP_MESSAGE_QUEUES
GROUP_MESSAGE_WORKERS = _state.GROUP_MESSAGE_WORKERS
GROUP_MESSAGE_PENDING = _state.GROUP_MESSAGE_PENDING
GROUP_MESSAGE_RECENT = _state.GROUP_MESSAGE_RECENT

mc_status_matcher = _handlers.mc_status_matcher
mc_playtime_matcher = _handlers.mc_playtime_matcher
mc_admin_matcher = _handlers.mc_admin_matcher
mc_binding_matcher = _handlers.mc_binding_matcher
mc_binding_admin_matcher = _handlers.mc_binding_admin_matcher
mc_policy_admin_matcher = _handlers.mc_policy_admin_matcher
mc_help_matcher = _handlers.mc_help_matcher
qq_relay_matcher = _handlers.qq_relay_matcher
handle_mc_status = _handlers.handle_mc_status
handle_mc_playtime = _handlers.handle_mc_playtime
handle_mc_admin = _handlers.handle_mc_admin
handle_mc_binding = _handlers.handle_mc_binding
handle_mc_binding_admin = _handlers.handle_mc_binding_admin
handle_mc_policy_admin = _handlers.handle_mc_policy_admin
handle_mc_help = _handlers.handle_mc_help
handle_qq_relay = _handlers.handle_qq_relay


def __getattr__(name: str):
    """动态暴露轮询任务，避免导出过期的 None 快照。"""

    if name == "MONITOR_TASK":
        return _state.MONITOR_TASK
    raise AttributeError(name)


__all__ = [
    "CONFIG_KEY_QQ_CHAT_PREFIX",
    "DEFAULT_QQ_CHAT_PREFIX",
    "GROUP_MESSAGE_PENDING",
    "GROUP_MESSAGE_QUEUES",
    "GROUP_MESSAGE_RECENT",
    "GROUP_MESSAGE_WORKERS",
    "POLL_STATES",
    "SERVER_STATES",
    "RconAuthenticationError",
    "RconClient",
    "RconCommandResultUnknownError",
    "RconConfig",
    "RconError",
    "RconProtocolError",
    "ServerPlayerState",
    "bind_minecraft_account",
    "broadcast_chat_to_minecraft",
    "broadcast_to_group",
    "build_mc_help_text",
    "build_playtime_result",
    "close_rcon_client",
    "execute_admin_command",
    "execute_list_command",
    "format_duration",
    "format_poll_change_card",
    "format_status_card",
    "get_group_id",
    "get_configured_policy_settings",
    "get_poll_interval",
    "get_minecraft_accounts",
    "get_policy_operator_user_ids",
    "get_policy_settings",
    "get_qq_chat_prefix",
    "group_message_worker",
    "handle_mc_playtime",
    "handle_mc_admin",
    "handle_mc_binding",
    "handle_mc_binding_admin",
    "handle_mc_policy_admin",
    "handle_mc_help",
    "handle_mc_status",
    "handle_qq_relay",
    "load_rcon_config",
    "mc_playtime_matcher",
    "mc_admin_matcher",
    "mc_binding_matcher",
    "mc_binding_admin_matcher",
    "mc_policy_admin_matcher",
    "mc_help_matcher",
    "mc_status_matcher",
    "qq_relay_matcher",
    "monitor_enabled",
    "parse_list_response",
    "poll_all_servers_once",
    "poll_server_state",
    "query_server_state",
    "reconcile_server_policy",
    "render_mc_help_card",
    "revoke_server_operator",
    "set_policy_operator",
    "set_policy_setting",
    "start_minecraft_monitor",
    "stop_minecraft_background_tasks",
    "unbind_minecraft_account",
]

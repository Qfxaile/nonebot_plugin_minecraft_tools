from __future__ import annotations

import asyncio
import re
from typing import Any

from nonebot import on_message
from nonebot.adapters.onebot.v11 import Bot
from nonebot.adapters.onebot.v11 import GroupMessageEvent
from nonebot.adapters.onebot.v11 import MessageSegment
from nonebot.adapters.onebot.v11.permission import GROUP
from nonebot.exception import AdapterException
from nonebot.permission import SUPERUSER

from ..core.config import SERVER_NAME, get_group_id, get_qq_chat_prefix
from ..core.log import logger
from ..core.state import SERVER_STATES, ServerPlayerState
from ..minecraft.monitor import (
    broadcast_chat_to_minecraft,
    execute_admin_command,
    query_server_state,
    reconcile_server_policy,
    revoke_server_operator,
)
from ..minecraft.playtime import (
    bind_minecraft_account,
    get_configured_policy_settings,
    get_minecraft_account_owners,
    get_minecraft_accounts,
    get_players,
    get_playtime,
    get_playtimes,
    get_policy_operator_user_ids,
    get_policy_settings,
    set_policy_operator,
    set_policy_setting,
    unbind_minecraft_account,
)
from ..minecraft.rcon import (
    RconAuthenticationError,
    RconCommandResultUnknownError,
    RconError,
    RconProtocolError,
)
from ..reporting.formatters import format_duration, format_status_card
from ..reporting.help_cards import build_mc_help_text, render_mc_help_card
from ..reporting.playtime_cards import (
    MAX_PLAYTIME_CARD_PLAYERS,
    PlaytimeCardSection,
    build_playtime_card_player,
    render_playtime_card,
)
from .relay import build_qq_relay_message


MC_PLAYTIME_PATTERN = re.compile(
    r"/(?:本次|今日|本周|本月|总)MC时长|/MC时长(?:\s+.+)?",
    flags=re.IGNORECASE,
)
MC_ADMIN_PREFIX = "/MC指令"
MC_COMMAND_RESULT_MAX_LENGTH = 1500
MC_BINDING_COMMANDS = {
    "/mc绑定": "bind",
    "/mc解绑": "unbind",
    "/mc绑定列表": "list",
    "/mc代绑": "admin_bind",
    "/mc代解绑": "admin_unbind",
    "/mc全部绑定": "admin_list",
}
MC_POLICY_COMMANDS = {
    "/mc设置op": "set_op",
    "/mc取消op": "unset_op",
    "/mc设置": "set_rule",
    "/mc配置": "show_config",
}
MC_POLICY_RULES = {
    "死亡不掉落": "keep_inventory",
    "防爆保护": "mob_griefing",
}
MC_HELP_PREFIX = "/MC帮助"


def servers_for_group(group_id: int) -> list[str]:
    """唯一目标群只能查询唯一的 Minecraft 服务。"""

    try:
        return [SERVER_NAME] if group_id == get_group_id() else []
    except ValueError:
        return []


def group_has_target_config(group_id: int) -> bool:
    """判断当前群是否为唯一配置的目标群。"""

    return bool(servers_for_group(group_id))


def is_mc_status_command(text: str) -> bool:
    """判断文本是否为 MC 状态查询命令。"""

    return text.strip().casefold() == "/mc状态".casefold()


def is_mc_playtime_command(text: str) -> bool:
    """判断文本是否为现有 MC 时长查询命令。"""

    return MC_PLAYTIME_PATTERN.fullmatch(text.strip()) is not None


def is_mc_admin_command(text: str) -> bool:
    """判断文本是否为边界完整的 MC 管理员命令。"""

    stripped = text.strip()
    if (
        stripped[: len(MC_ADMIN_PREFIX)].casefold()
        != MC_ADMIN_PREFIX.casefold()
    ):
        return False
    suffix = stripped[len(MC_ADMIN_PREFIX) :]
    return not suffix or suffix[0].isspace()


def extract_mc_admin_command(text: str) -> str | None:
    """提取 `/MC指令` 后的原始命令内容。"""

    stripped = text.strip()
    if not is_mc_admin_command(stripped):
        return None
    command = stripped[len(MC_ADMIN_PREFIX) :].lstrip()
    return command if command.strip() else None


def parse_mc_binding_command(
    text: str,
) -> tuple[str, int | None, str | None] | None:
    """解析绑定命令，返回操作、目标 QQ 号和 MC 名称。"""

    parts = text.strip().split()
    if not parts:
        return None
    action = MC_BINDING_COMMANDS.get(parts[0].casefold())
    if action in {"list", "admin_list"} and len(parts) == 1:
        return action, None, None
    if action in {"bind", "unbind"} and len(parts) == 2:
        return action, None, parts[1]
    if action in {"admin_bind", "admin_unbind"} and len(parts) == 3:
        try:
            qq_user_id = int(parts[1])
        except ValueError:
            return None
        if qq_user_id > 0:
            return action, qq_user_id, parts[2]
    return None


def is_mc_binding_command(text: str) -> bool:
    """判断文本是否为参数完整的 MC 账号绑定命令。"""

    return parse_mc_binding_command(text) is not None


def is_mc_binding_command_prefix(text: str) -> bool:
    """判断文本是否以 MC 账号绑定命令开头，用于阻止聊天转发。"""

    parts = text.strip().split(maxsplit=1)
    return bool(parts) and parts[0].casefold() in MC_BINDING_COMMANDS


def parse_mc_policy_command(text: str) -> tuple[str, str | None] | None:
    """解析服务器策略命令；OP 目标通过消息中的 at 段提取。"""

    stripped = text.strip()
    if not stripped:
        return None
    parts = stripped.split()
    action = MC_POLICY_COMMANDS.get(parts[0].casefold())
    if action in {"set_op", "unset_op", "show_config"}:
        return (action, None) if len(parts) == 1 else None
    if action != "set_rule" or len(parts) != 3:
        return None
    setting_key = MC_POLICY_RULES.get(parts[1])
    switch = parts[2]
    if setting_key is None or switch not in {"开", "关"}:
        return None
    return "set_rule", f"{setting_key}={'true' if switch == '开' else 'false'}"


def is_mc_policy_command_prefix(text: str) -> bool:
    """判断文本是否以服务器策略命令开头，用于阻止聊天转发。"""

    parts = text.strip().split(maxsplit=1)
    return bool(parts) and parts[0].casefold() in MC_POLICY_COMMANDS


def is_mc_help_command(text: str) -> bool:
    """判断文本是否为精确的帮助命令。"""

    return text.strip().casefold() == MC_HELP_PREFIX.casefold()


def is_mc_help_command_prefix(text: str) -> bool:
    """判断文本是否以帮助命令开头，用于阻止聊天转发。"""

    parts = text.strip().split(maxsplit=1)
    return bool(parts) and parts[0].casefold() == MC_HELP_PREFIX.casefold()


def extract_single_at_user_id(event: GroupMessageEvent) -> int | None:
    """从 OneBot 消息中提取唯一且有效的 at 目标 QQ 号。"""

    message = getattr(event, "message", None)
    if message is None:
        return None
    user_ids: list[int] = []
    for segment in message:
        if isinstance(segment, dict):
            segment_type = segment.get("type")
            data = segment.get("data")
        else:
            segment_type = getattr(segment, "type", None)
            data = getattr(segment, "data", None)
        if segment_type != "at":
            continue
        if not isinstance(data, dict):
            return None
        raw_user_id = data.get("qq")
        try:
            user_id = int(raw_user_id)
        except (TypeError, ValueError):
            return None
        if user_id <= 0:
            return None
        user_ids.append(user_id)
    return user_ids[0] if len(user_ids) == 1 else None


def is_minecraft_plugin_command(text: str) -> bool:
    """判断文本是否会触发本插件已有命令。"""

    return (
        is_mc_status_command(text)
        or is_mc_playtime_command(text)
        or is_mc_admin_command(text)
        or is_mc_binding_command_prefix(text)
        or is_mc_policy_command_prefix(text)
        or is_mc_help_command_prefix(text)
    )


def mc_status_rule(event: GroupMessageEvent) -> bool:
    """识别 MC 状态查询。"""

    return is_mc_status_command(event.get_plaintext())


mc_status_matcher = on_message(
    rule=mc_status_rule,
    permission=GROUP,
    priority=1,
    block=True,
)


def mc_playtime_rule(event: GroupMessageEvent) -> bool:
    """识别游玩时长查询命令。"""

    return is_mc_playtime_command(event.get_plaintext())


mc_playtime_matcher = on_message(
    rule=mc_playtime_rule,
    permission=GROUP,
    priority=1,
    block=True,
)


def mc_admin_rule(event: GroupMessageEvent) -> bool:
    """只在目标群识别 MC 管理员命令。"""

    group_id = getattr(event, "group_id", None)
    return (
        isinstance(group_id, int)
        and group_has_target_config(group_id)
        and is_mc_admin_command(event.get_plaintext())
    )


def mc_binding_rule(event: GroupMessageEvent) -> bool:
    """只在目标群识别 MC 账号绑定命令。"""

    group_id = getattr(event, "group_id", None)
    return (
        isinstance(group_id, int)
        and group_has_target_config(group_id)
        and is_mc_binding_command(event.get_plaintext())
    )


def mc_binding_self_rule(event: GroupMessageEvent) -> bool:
    """识别普通成员可执行的本人绑定命令。"""

    parsed = parse_mc_binding_command(event.get_plaintext())
    return (
        mc_binding_rule(event)
        and parsed is not None
        and parsed[0] in {"bind", "unbind", "list"}
    )


def mc_binding_admin_rule(event: GroupMessageEvent) -> bool:
    """识别需要超级用户权限的绑定管理命令。"""

    parsed = parse_mc_binding_command(event.get_plaintext())
    return (
        mc_binding_rule(event)
        and parsed is not None
        and parsed[0] in {"admin_bind", "admin_unbind", "admin_list"}
    )


def mc_policy_admin_rule(event: GroupMessageEvent) -> bool:
    """只在目标群识别服务器策略管理员命令。"""

    group_id = getattr(event, "group_id", None)
    return (
        isinstance(group_id, int)
        and group_has_target_config(group_id)
        and is_mc_policy_command_prefix(event.get_plaintext())
    )


def mc_help_rule(event: GroupMessageEvent) -> bool:
    """只在目标群识别帮助命令。"""

    group_id = getattr(event, "group_id", None)
    return (
        isinstance(group_id, int)
        and group_has_target_config(group_id)
        and is_mc_help_command(event.get_plaintext())
    )


mc_admin_matcher = on_message(
    rule=mc_admin_rule,
    permission=SUPERUSER,
    priority=1,
    block=True,
)

mc_binding_matcher = on_message(
    rule=mc_binding_self_rule,
    permission=GROUP,
    priority=1,
    block=True,
)

mc_binding_admin_matcher = on_message(
    rule=mc_binding_admin_rule,
    permission=SUPERUSER,
    priority=1,
    block=True,
)

mc_policy_admin_matcher = on_message(
    rule=mc_policy_admin_rule,
    permission=SUPERUSER,
    priority=1,
    block=True,
)

mc_help_matcher = on_message(
    rule=mc_help_rule,
    permission=GROUP,
    priority=1,
    block=True,
)


def _take_text_chunk(text: str, limit: int) -> tuple[str, str]:
    """优先按换行边界截取一段文本，并保留全部原始字符。"""

    if len(text) <= limit:
        return text, ""
    split_at = text.rfind("\n", 0, limit)
    if split_at <= 0:
        split_at = limit
    else:
        split_at += 1
    return text[:split_at], text[split_at:]


def split_mc_command_result(
    command: str,
    result: str,
    *,
    max_length: int = MC_COMMAND_RESULT_MAX_LENGTH,
) -> list[str]:
    """将非空管理员命令结果拆成保持顺序的 QQ 消息。"""

    if not result.strip():
        return []

    header = f"✅ MC 指令执行完成\n指令：{command}\n结果：\n"
    remaining = header + result
    messages: list[str] = []
    while remaining:
        current, remaining = _take_text_chunk(remaining, max_length)
        messages.append(current)
    return messages


def qq_relay_rule(event: GroupMessageEvent) -> bool:
    """只接收目标群中不会触发本插件命令的消息。"""

    try:
        if event.group_id != get_group_id():
            return False
    except ValueError:
        return False
    return not is_minecraft_plugin_command(event.get_plaintext())


qq_relay_matcher = on_message(
    rule=qq_relay_rule,
    permission=GROUP,
    priority=10,
    block=False,
)


@mc_admin_matcher.handle()
async def handle_mc_admin(bot: Bot, event: GroupMessageEvent) -> None:
    """执行超级用户提交的 Minecraft 管理员命令并返回非空结果。"""

    command = extract_mc_admin_command(event.get_plaintext())
    if command is None:
        await mc_admin_matcher.finish("用法：/MC指令 <Minecraft 服务端命令>")
        return

    logger.info(
        f"QQ 超级用户 {event.user_id} 在群 {event.group_id} 执行 Minecraft 指令: "
        f"{command}"
    )
    try:
        result = await execute_admin_command(command)
    except RconAuthenticationError:
        await mc_admin_matcher.finish("❌ MC 指令执行失败：RCON 鉴权失败。")
        return
    except RconCommandResultUnknownError:
        await mc_admin_matcher.finish(
            "⚠️ MC 指令执行结果未知，命令可能已经生效，请确认后再重试。"
        )
        return
    except RconProtocolError:
        logger.exception("Minecraft 管理员命令收到异常 RCON 响应")
        await mc_admin_matcher.finish("❌ MC 指令执行失败：RCON 协议异常。")
        return
    except RconError:
        logger.exception("Minecraft 管理员命令执行失败")
        await mc_admin_matcher.finish("❌ MC 指令执行失败：无法连接 RCON 服务。")
        return

    for message in split_mc_command_result(command, result):
        await bot.send(event, message)


def _bind_minecraft_account_message(
    qq_user_id: int,
    minecraft_name: str,
    result: str,
    *,
    admin_action: bool,
) -> str:
    """格式化绑定结果，区分本人操作和管理员代操作。"""

    target = f"QQ {qq_user_id}" if admin_action else "你的 QQ"
    if result == "bound":
        if admin_action:
            return f"✅ 已为 {target} 绑定 MC 账号：{minecraft_name}"
        return f"✅ 已绑定 MC 账号：{minecraft_name}"
    if result == "already_bound":
        return f"ℹ️ MC 账号 {minecraft_name} 已绑定至{target}。"
    if result == "owned_by_other":
        return f"❌ MC 账号 {minecraft_name} 已绑定给其他 QQ 用户。"
    return "❌ MC 账号名称无效，应为 3-16 位英文、数字或下划线。"


def _unbind_minecraft_account_message(
    qq_user_id: int,
    minecraft_name: str,
    result: str,
    *,
    admin_action: bool,
) -> str:
    """格式化解绑结果，避免泄漏其他用户的绑定关系。"""

    target = f"QQ {qq_user_id}" if admin_action else "你的 QQ"
    if result == "unbound":
        if admin_action:
            return f"✅ 已解绑 {target} 的 MC 账号：{minecraft_name}"
        return f"✅ 已解绑 MC 账号：{minecraft_name}"
    if result == "not_bound":
        return f"ℹ️ MC 账号 {minecraft_name} 未绑定至{target}。"
    return "❌ MC 账号名称无效，应为 3-16 位英文、数字或下划线。"


@mc_binding_matcher.handle()
async def handle_mc_binding(event: GroupMessageEvent) -> None:
    """处理 QQ 用户自己的 MC 账号绑定操作。"""

    parsed = parse_mc_binding_command(event.get_plaintext())
    if parsed is None:
        return
    action, _, minecraft_name = parsed
    if action == "list":
        accounts = get_minecraft_accounts(event.user_id)
        if not accounts:
            await mc_binding_matcher.finish("📋 你尚未绑定 MC 账号。")
        await mc_binding_matcher.finish(
            "📋 你绑定的 MC 账号：\n"
            + "\n".join(f"- {account}" for account in accounts)
        )

    assert minecraft_name is not None
    if action == "bind":
        result = bind_minecraft_account(event.user_id, minecraft_name)
        await mc_binding_matcher.finish(
            _bind_minecraft_account_message(
                event.user_id,
                minecraft_name,
                result,
                admin_action=False,
            )
        )
    if action == "unbind":
        result = unbind_minecraft_account(event.user_id, minecraft_name)
        await mc_binding_matcher.finish(
            _unbind_minecraft_account_message(
                event.user_id,
                minecraft_name,
                result,
                admin_action=False,
            )
        )


@mc_binding_admin_matcher.handle()
async def handle_mc_binding_admin(bot: Bot, event: GroupMessageEvent) -> None:
    """处理超级用户的 MC 账号绑定管理操作。"""

    parsed = parse_mc_binding_command(event.get_plaintext())
    if parsed is None:
        return
    action, qq_user_id, minecraft_name = parsed
    if action == "admin_list":
        owners = await asyncio.to_thread(get_minecraft_account_owners)
        if owners:
            rows = sorted(
                owners.items(), key=lambda item: (item[1], item[0].casefold())
            )
            remaining = f"📋 全部 MC 账号绑定（{len(rows)} 条）：\n" + "\n".join(
                f"{owner} → {name}" for name, owner in rows
            )
        else:
            remaining = "📋 暂无 MC 账号绑定。"

        # 全量绑定只通过私聊发送给发起查询的超级用户。
        try:
            while remaining:
                message, remaining = _take_text_chunk(
                    remaining, MC_COMMAND_RESULT_MAX_LENGTH
                )
                await bot.send_private_msg(user_id=event.user_id, message=message)
        except AdapterException as exc:
            logger.warning(f"发送 MC 绑定列表私聊失败：{type(exc).__name__}")
            await mc_binding_admin_matcher.finish(
                "❌ 未能完整私聊发送绑定列表，请确认机器人可以向你发送私聊后重试。"
            )
        return

    assert qq_user_id is not None and minecraft_name is not None
    if action == "admin_bind":
        result = bind_minecraft_account(qq_user_id, minecraft_name)
        await mc_binding_admin_matcher.finish(
            _bind_minecraft_account_message(
                qq_user_id,
                minecraft_name,
                result,
                admin_action=True,
            )
        )
    if action == "admin_unbind":
        result = unbind_minecraft_account(qq_user_id, minecraft_name)
        await mc_binding_admin_matcher.finish(
            _unbind_minecraft_account_message(
                qq_user_id,
                minecraft_name,
                result,
                admin_action=True,
            )
        )


def _policy_sync_message(
    result: Any,
    *,
    success_message: str,
    deferred_message: str,
    partial_message: str,
    online_empty_message: str | None = None,
) -> str:
    """将策略协调结果转换为管理员可读的提示。"""

    if int(getattr(result, "failed", 0)) > 0:
        return partial_message
    if int(getattr(result, "attempted", 0)) == 0:
        server_state = SERVER_STATES.get(SERVER_NAME)
        if online_empty_message and bool(
            getattr(server_state, "available", False)
        ):
            return online_empty_message
        return deferred_message
    return success_message


def _format_policy_config() -> str:
    """格式化当前策略配置概览。"""

    configured = get_configured_policy_settings()
    operator_count = len(get_policy_operator_user_ids())
    server_state = SERVER_STATES.get(SERVER_NAME)
    sync_status = (
        "服务器在线，可立即同步"
        if bool(getattr(server_state, "available", False))
        else "等待服务器恢复后同步"
    )

    def format_setting(key: str) -> str:
        value = configured.get(key)
        if value is None:
            return "未配置"
        return "开启" if value else "关闭"

    return (
        "⚙️ MC 策略配置\n"
        f"OP 授权用户：{operator_count} 人\n"
        f"死亡不掉落：{format_setting('keep_inventory')}\n"
        f"防爆保护：{format_setting('mob_griefing')}\n"
        f"策略同步：{sync_status}"
    )


@mc_policy_admin_matcher.handle()
async def handle_mc_policy_admin(event: GroupMessageEvent) -> None:
    """处理超级用户的 OP 授权和游戏规则配置命令。"""

    parsed = parse_mc_policy_command(event.get_plaintext())
    if parsed is None:
        await mc_policy_admin_matcher.finish(
            "用法：/MC设置OP @成员、/MC取消OP @成员、"
            "/MC设置 <死亡不掉落|防爆保护> <开|关> 或 /MC配置"
        )
        return

    action, value = parsed
    if action in {"set_op", "unset_op"}:
        target_user_id = extract_single_at_user_id(event)
        if target_user_id is None:
            await mc_policy_admin_matcher.finish(
                "用法：/MC设置OP @成员 或 /MC取消OP @成员"
            )
            return
        if action == "set_op":
            if not get_minecraft_accounts(target_user_id):
                await mc_policy_admin_matcher.finish(
                    "❌ 该 QQ 用户尚未绑定 MC 账号，请先完成绑定。"
                )
                return
            set_policy_operator(target_user_id, True)
            result = await reconcile_server_policy()
            await mc_policy_admin_matcher.finish(
                _policy_sync_message(
                    result,
                    success_message="✅ 已保存 OP 授权并完成服务器同步。",
                    deferred_message="✅ OP 授权已保存，服务器当前不可用，恢复后将自动同步。",
                    partial_message="⚠️ OP 授权已保存，部分账号同步失败，服务器恢复后将自动重试。",
                    online_empty_message=(
                        "✅ OP 授权已保存，当前没有在线账号；账号上线后将自动设置 OP。"
                    ),
                )
            )
            return

        set_policy_operator(target_user_id, False)
        result = await revoke_server_operator(target_user_id)
        await mc_policy_admin_matcher.finish(
            _policy_sync_message(
                result,
                success_message="✅ 已取消 OP 授权并完成在线账号同步。",
                deferred_message="✅ OP 授权已取消，服务器当前不可用，恢复后不会再次授予 OP。",
                partial_message="⚠️ OP 授权已取消，部分在线账号撤销失败，请稍后检查。",
                online_empty_message=(
                    "✅ 已取消 OP 授权，当前没有在线账号需要撤销。"
                ),
            )
        )
        return

    if action == "set_rule":
        assert value is not None
        setting_key, raw_enabled = value.split("=", maxsplit=1)
        enabled = raw_enabled == "true"
        set_policy_setting(setting_key, enabled)
        result = await reconcile_server_policy()
        await mc_policy_admin_matcher.finish(
            _policy_sync_message(
                result,
                success_message="✅ MC 规则配置已保存并完成服务器同步。",
                deferred_message="✅ 配置已保存，服务器当前不可用，恢复后将自动同步。",
                partial_message="⚠️ 配置已保存，部分规则同步失败，服务器恢复后将自动重试。",
            )
        )
        return

    await mc_policy_admin_matcher.finish(_format_policy_config())


@mc_help_matcher.handle()
async def handle_mc_help(event: GroupMessageEvent) -> None:
    """发送帮助卡片；渲染不可用时回退为同内容文字。"""

    image_data = await render_mc_help_card()
    if image_data is None:
        await mc_help_matcher.finish(build_mc_help_text())
        return
    await mc_help_matcher.finish(MessageSegment.image(image_data))


@qq_relay_matcher.handle()
async def handle_qq_relay(bot: Bot, event: GroupMessageEvent) -> None:
    """将目标 QQ 群消息转换后通过 RCON 广播到 Minecraft。"""

    message = await build_qq_relay_message(
        event,
        bot,
        get_qq_chat_prefix(),
    )
    if message is None:
        return
    try:
        await broadcast_chat_to_minecraft(message)
    except Exception as exc:
        logger.warning(f"QQ 群消息转发到 Minecraft 失败: {exc}")


@mc_status_matcher.handle()
async def handle_mc_status(event: GroupMessageEvent) -> Any:
    """在配置的 QQ 群中查询服务器当前玩家状态。"""

    server_names = await asyncio.to_thread(servers_for_group, event.group_id)
    if not server_names:
        await mc_status_matcher.finish(
            "⚠️ 当前群不是 Minecraft 目标群，请检查 MINECRAFT_GROUP_ID。"
        )

    state = await query_server_state()
    await mc_status_matcher.finish(format_status_card(state))


def _playtime_message(
    server_name: str,
    player_name: str,
    *,
    period: str | None,
) -> str:
    stats = get_playtime(server_name, player_name)
    return _playtime_message_from_stats(player_name, stats, period=period)


def _playtime_message_from_stats(
    player_name: str,
    stats: dict[str, Any],
    *,
    period: str | None,
) -> str:
    """将已经读取的时长统计格式化为文字，避免图片和文字重复查询数据库。"""

    if period is not None:
        seconds = float(stats[period])
        if seconds <= 0:
            return ""
        return f"{player_name}：{format_duration(seconds)}"

    metric_definitions = (
        ("current", "本次在线时长"),
        ("today", "今日总时长"),
        ("week", "本周总时长"),
        ("month", "本月总时长"),
        ("total", "总时长"),
    )
    lines = [f"🎮 {player_name}"]
    for key, label in metric_definitions:
        seconds = float(stats[key])
        if seconds <= 0:
            continue
        suffix = "（在线中）" if key == "current" and stats["online"] else ""
        lines.append(f"{label}：{format_duration(seconds)}{suffix}")
    return "\n".join(lines) if len(lines) > 1 else ""


def _select_ranked_players(
    stats_by_player: dict[str, dict[str, Any]],
    players: set[str],
    *,
    period: str | None,
    limit: int,
) -> tuple[list[str], bool]:
    """超过展示上限时按目标周期选择时长最高的玩家。"""

    candidates = [name for name in players if name in stats_by_player]
    if period == "current":
        candidates = [
            name for name in candidates if bool(stats_by_player[name]["online"])
        ]
    if len(candidates) <= limit:
        return sorted(candidates, key=str.casefold), False

    metric = period or "total"
    ranked = sorted(
        candidates,
        key=lambda name: (
            -float(stats_by_player[name][metric]),
            name.casefold(),
        ),
    )
    return ranked[:limit], True


def build_playtime_result(
    server_names: list[str],
    *,
    player_name: str | None = None,
    period: str | None = None,
) -> tuple[str, str, list[PlaytimeCardSection]]:
    """构建游玩时长文字回退内容、图片标题和分区数据。"""

    period_title = {
        "current": "本次 MC 时长",
        "today": "今日 MC 时长",
        "week": "本周 MC 时长",
        "month": "本月 MC 时长",
        "total": "总 MC 时长",
    }.get(period)
    sections: list[str] = []
    card_sections: list[PlaytimeCardSection] = []
    for server_name in server_names:
        state_players = SERVER_STATES.get(server_name, ServerPlayerState()).players
        selected_player = None
        try:
            if player_name:
                known_players = get_players(server_name) | state_players
                selected_player = next(
                    (
                        known_player
                        for known_player in known_players
                        if known_player.casefold() == player_name.casefold()
                    ),
                    None,
                )
                if selected_player is None:
                    sections.append(f"[{server_name}]\n未找到玩家：{player_name}")
                    card_sections.append(
                        PlaytimeCardSection(
                            server_name,
                            message=f"未找到玩家：{player_name}",
                        )
                    )
                    continue
                stats_by_player = get_playtimes(server_name, (selected_player,))
            else:
                stats_by_player = get_playtimes(server_name)
                missing_state_players = state_players - set(stats_by_player)
                if missing_state_players:
                    stats_by_player.update(
                        get_playtimes(server_name, missing_state_players)
                    )
            players = set(stats_by_player)
        except Exception:
            logger.exception(f"读取服务器 {server_name} 游玩时长失败")
            sections.append(f"[{server_name}]\n游玩时长数据读取失败")
            card_sections.append(
                PlaytimeCardSection(server_name, message="游玩时长数据读取失败")
            )
            continue
        if not players:
            sections.append(f"[{server_name}]\n暂无玩家统计数据")
            card_sections.append(
                PlaytimeCardSection(server_name, message="暂无玩家统计数据")
            )
            continue
        try:
            if selected_player:
                stats = stats_by_player[selected_player]
                player_message = _playtime_message_from_stats(
                    selected_player,
                    stats,
                    period=None,
                )
                card_player = build_playtime_card_player(
                    selected_player,
                    stats,
                    period=None,
                )
                if not player_message or not card_player.metrics:
                    sections.append(f"[{server_name}]\n暂无非零时长统计数据")
                    card_sections.append(
                        PlaytimeCardSection(
                            server_name,
                            message="暂无非零时长统计数据",
                        )
                    )
                    continue
                sections.append(
                    f"[{server_name}]\n{player_message}"
                )
                card_sections.append(
                    PlaytimeCardSection(
                        server_name,
                        players=(card_player,),
                    )
                )
                continue
            display_players, truncated = _select_ranked_players(
                stats_by_player,
                players,
                period=period,
                limit=MAX_PLAYTIME_CARD_PLAYERS,
            )
            display_server_name = server_name
            heading = f"[{server_name}]"
            if period_title:
                heading = f"{heading} {period_title}"
            if truncated:
                truncation_note = (
                    f"仅展示前 {MAX_PLAYTIME_CARD_PLAYERS} 名"
                )
                heading = f"{heading}（{truncation_note}）"
                display_server_name = f"{server_name}（{truncation_note}）"
            lines = [heading]
            card_players = []
            for current_player in display_players:
                stats = stats_by_player[current_player]
                if period == "current" and not stats["online"]:
                    continue
                player_message = _playtime_message_from_stats(
                    current_player,
                    stats,
                    period=period,
                )
                card_player = build_playtime_card_player(
                    current_player,
                    stats,
                    period=period,
                )
                if not player_message or not card_player.metrics:
                    continue
                lines.append(player_message)
                card_players.append(card_player)
            if not card_players:
                has_online_player = any(
                    bool(stats_by_player[name]["online"])
                    for name in players
                )
                empty_message = "暂无非零时长统计数据"
                if period == "current" and not has_online_player:
                    empty_message = "当前没有在线玩家"
                sections.append(f"{heading}\n{empty_message}")
                card_sections.append(
                    PlaytimeCardSection(
                        display_server_name,
                        message=empty_message,
                    )
                )
                continue
            sections.append("\n".join(lines))
            card_sections.append(
                PlaytimeCardSection(
                    display_server_name,
                    players=tuple(card_players),
                )
            )
        except Exception:
            logger.exception(f"计算服务器 {server_name} 游玩时长失败")
            sections.append(f"[{server_name}]\n游玩时长数据读取失败")
            card_sections.append(
                PlaytimeCardSection(server_name, message="游玩时长数据读取失败")
            )

    if player_name:
        card_title = f"{player_name} 的 MC 时长"
    elif period_title:
        card_title = f"{period_title}排名"
    else:
        card_title = "MC 时长排名"
    return "\n\n".join(sections), card_title, card_sections


@mc_playtime_matcher.handle()
async def handle_mc_playtime(event: GroupMessageEvent) -> Any:
    """查询所有玩家或指定玩家的游玩时长。"""

    text = event.get_plaintext().strip()
    command_parts = text.split(maxsplit=1)
    command = command_parts[0].casefold()
    player_name = command_parts[1].strip() if len(command_parts) == 2 else None
    period = {
        "/本次mc时长": "current",
        "/今日mc时长": "today",
        "/本周mc时长": "week",
        "/本月mc时长": "month",
        "/总mc时长": "total",
    }.get(command)
    server_names = await asyncio.to_thread(servers_for_group, event.group_id)
    if not server_names:
        await mc_playtime_matcher.finish(
            "⚠️ 当前群不是 Minecraft 目标群，请检查 MINECRAFT_GROUP_ID。"
        )

    text_message, card_title, card_sections = await asyncio.to_thread(
        build_playtime_result,
        server_names,
        player_name=player_name,
        period=period,
    )
    image_data = await render_playtime_card(card_title, card_sections)
    if image_data is None:
        await mc_playtime_matcher.finish(text_message)
    await mc_playtime_matcher.finish(MessageSegment.image(image_data))


__all__ = ["build_playtime_result"]

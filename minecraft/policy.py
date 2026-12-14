from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass

from ..core.log import logger
from .player_names import normalize_minecraft_player_name


POLICY_SETTING_KEYS = ("keep_inventory", "mob_griefing")
GAMERULE_BY_SETTING = {
    "keep_inventory": "keepInventory",
    "mob_griefing": "mobGriefing",
}

# 用户侧的“防爆保护”与 Minecraft 的 gamerule 取值相反：
# mobGriefing=false 才表示启用保护。
INVERTED_GAMERULE_SETTINGS = {"mob_griefing"}


@dataclass(frozen=True)
class PolicySyncResult:
    """记录一次策略命令批量协调的结果。"""

    attempted: int
    succeeded: int
    failed: int


def _normalized_name(value: object) -> str | None:
    """返回可用于策略比较的规范化 MC 名称。"""

    return normalize_minecraft_player_name(value)


def _normalized_players(players: Iterable[str]) -> set[str]:
    return {
        normalized_name
        for player_name in players
        if (normalized_name := _normalized_name(player_name)) is not None
    }


def _normalized_player_map(players: Iterable[str]) -> dict[str, str]:
    """按大小写不敏感键保存玩家原始规范名称。"""

    player_map: dict[str, str] = {}
    for player_name in players:
        normalized_name = _normalized_name(player_name)
        if normalized_name is not None:
            player_map[normalized_name.casefold()] = normalized_name
    return player_map


def _normalized_owners(account_owners: dict[str, int]) -> dict[str, int]:
    owners: dict[str, int] = {}
    for player_name, qq_user_id in account_owners.items():
        normalized_name = _normalized_name(player_name)
        if normalized_name is not None:
            owners[normalized_name.casefold()] = int(qq_user_id)
    return owners


def build_policy_commands(
    players: set[str],
    operator_user_ids: set[int],
    account_owners: dict[str, int],
    settings: dict[str, bool | None],
    *,
    check_all_players: bool,
    check_rules: bool | None = None,
    previous_players: Iterable[str] = (),
) -> list[str]:
    """根据策略快照生成规则校正和 OP 授权命令。"""

    normalized_player_map = _normalized_player_map(players)
    normalized_players = set(normalized_player_map)
    normalized_previous_players = {
        normalized_name.casefold()
        for normalized_name in _normalized_players(previous_players)
    }
    normalized_owners = _normalized_owners(account_owners)
    commands: list[str] = []

    if check_rules is None:
        check_rules = check_all_players
    if check_rules:
        for setting_key in POLICY_SETTING_KEYS:
            setting_value = settings.get(setting_key)
            if setting_value is None:
                continue
            gamerule_name = GAMERULE_BY_SETTING[setting_key]
            gamerule_value = (
                not setting_value
                if setting_key in INVERTED_GAMERULE_SETTINGS
                else setting_value
            )
            commands.append(
                f"gamerule {gamerule_name} {'true' if gamerule_value else 'false'}"
            )

    players_to_check = (
        normalized_players
        if check_all_players
        else normalized_players - normalized_previous_players
    )
    authorized_names = sorted(
        (
            normalized_player_map[player_name]
            for player_name in players_to_check
            if normalized_owners.get(player_name) in operator_user_ids
        ),
        key=str.casefold,
    )
    commands.extend(f"op {player_name}" for player_name in authorized_names)
    return commands


def build_deop_commands(
    players: set[str],
    target_user_id: int,
    account_owners: dict[str, int],
) -> list[str]:
    """生成撤销指定 QQ 用户当前在线 MC 账号 OP 的命令。"""

    normalized_player_map = _normalized_player_map(players)
    normalized_owners = _normalized_owners(account_owners)
    target_names = sorted(
        (
            normalized_player_map[player_name]
            for player_name in normalized_player_map
            if normalized_owners.get(player_name) == target_user_id
        ),
        key=str.casefold,
    )
    return [f"deop {player_name}" for player_name in target_names]


async def synchronize_policy(
    commands: Iterable[str],
    *,
    execute_command: Callable[[str], Awaitable[str]],
) -> PolicySyncResult:
    """逐条执行策略命令，单条失败不阻断后续命令。"""

    attempted = 0
    succeeded = 0
    failed = 0
    for command in commands:
        attempted += 1
        try:
            await execute_command(command)
        except Exception as exc:
            failed += 1
            logger.warning(f"Minecraft 策略命令执行失败（{command}）：{exc}")
        else:
            succeeded += 1
    return PolicySyncResult(attempted, succeeded, failed)


__all__ = [
    "GAMERULE_BY_SETTING",
    "INVERTED_GAMERULE_SETTINGS",
    "POLICY_SETTING_KEYS",
    "PolicySyncResult",
    "build_deop_commands",
    "build_policy_commands",
    "synchronize_policy",
]

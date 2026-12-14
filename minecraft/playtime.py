from __future__ import annotations

import sqlite3
import threading
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

from ..core.config import PLUGIN_DIR
from .player_names import normalize_minecraft_player_name


PLAYTIME_DB_PATH = PLUGIN_DIR.parents[2] / "data" / "minecraft_tools" / "playtime.db"
POLICY_SETTING_KEYS = ("keep_inventory", "mob_griefing")
_SCHEMA_INITIALIZATION_LOCK = threading.Lock()
_INITIALIZED_DATABASE_IDENTITIES: dict[Path, tuple[int, int]] = {}


def _database_identity(path: Path) -> tuple[int, int] | None:
    """返回能区分同路径不同数据库文件的稳定标识。"""

    try:
        file_stat = path.stat()
    except FileNotFoundError:
        return None
    file_identifier = file_stat.st_ino or file_stat.st_ctime_ns
    return int(file_stat.st_dev), int(file_identifier)


def _initialize_schema(path: Path) -> None:
    """为指定数据库执行一次建表和兼容迁移。"""

    with _SCHEMA_INITIALIZATION_LOCK:
        current_identity = _database_identity(path)
        if (
            current_identity is not None
            and _INITIALIZED_DATABASE_IDENTITIES.get(path) == current_identity
        ):
            return

        path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(path, timeout=5)
        try:
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS playtime_sessions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    server_name TEXT NOT NULL,
                    player_name TEXT NOT NULL,
                    started_at REAL NOT NULL,
                    last_seen_at REAL NOT NULL,
                    ended_at REAL
                )
                """
            )
            columns = {
                row[1]
                for row in connection.execute(
                    "PRAGMA table_info(playtime_sessions)"
                ).fetchall()
            }
            if "last_seen_at" not in columns:
                connection.execute(
                    "ALTER TABLE playtime_sessions ADD COLUMN last_seen_at REAL"
                )
                connection.execute(
                    "UPDATE playtime_sessions SET last_seen_at = "
                    "COALESCE(ended_at, started_at) WHERE last_seen_at IS NULL"
                )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_playtime_player "
                "ON playtime_sessions(server_name, player_name, started_at)"
            )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_playtime_active "
                "ON playtime_sessions(server_name, player_name, ended_at)"
            )
            connection.execute(
                "UPDATE playtime_sessions SET ended_at = last_seen_at "
                "WHERE ended_at IS NULL AND id NOT IN ("
                "SELECT MAX(id) FROM playtime_sessions WHERE ended_at IS NULL "
                "GROUP BY server_name, player_name)"
            )
            connection.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS uq_playtime_active "
                "ON playtime_sessions(server_name, player_name) "
                "WHERE ended_at IS NULL"
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS minecraft_account_bindings (
                    minecraft_name TEXT PRIMARY KEY COLLATE NOCASE,
                    qq_user_id INTEGER NOT NULL,
                    created_at REAL NOT NULL
                )
                """
            )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_minecraft_binding_qq "
                "ON minecraft_account_bindings(qq_user_id, minecraft_name)"
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS minecraft_policy_operator_users (
                    qq_user_id INTEGER PRIMARY KEY,
                    created_at REAL NOT NULL
                )
                """
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS minecraft_policy_settings (
                    setting_key TEXT PRIMARY KEY,
                    enabled INTEGER NOT NULL,
                    updated_at REAL NOT NULL
                )
                """
            )
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

        initialized_identity = _database_identity(path)
        if initialized_identity is not None:
            _INITIALIZED_DATABASE_IDENTITIES[path] = initialized_identity


def _connect(db_path: Path | str | None = None) -> sqlite3.Connection:
    path = Path(db_path or PLAYTIME_DB_PATH).resolve()
    _initialize_schema(path)
    return sqlite3.connect(path, timeout=5)


@contextmanager
def _database(
    db_path: Path | str | None = None,
) -> Iterator[sqlite3.Connection]:
    """提供会自动提交、回滚并关闭的短连接。"""

    connection = _connect(db_path)
    try:
        yield connection
    except Exception:
        connection.rollback()
        raise
    else:
        connection.commit()
    finally:
        connection.close()


def start_session(
    server_name: str,
    player_name: str,
    *,
    now: float | None = None,
    db_path: Path | str | None = None,
) -> None:
    """记录玩家上线；重复事件不会创建重复会话。"""

    timestamp = datetime.now().timestamp() if now is None else float(now)
    normalized_name = normalize_minecraft_player_name(player_name)
    if normalized_name is None:
        normalized_name = str(player_name).strip()
    with _database(db_path) as connection:
        active_rows = connection.execute(
            "SELECT player_name FROM playtime_sessions "
            "WHERE server_name = ? AND ended_at IS NULL",
            (server_name,),
        ).fetchall()
        if not any(
            (normalize_minecraft_player_name(stored_name) or str(stored_name).strip())
            == normalized_name
            for (stored_name,) in active_rows
        ):
            connection.execute(
                "INSERT INTO playtime_sessions "
                "(server_name, player_name, started_at, last_seen_at) "
                "VALUES (?, ?, ?, ?)",
                (server_name, normalized_name, timestamp, timestamp),
            )


def end_session(
    server_name: str,
    player_name: str,
    *,
    now: float | None = None,
    db_path: Path | str | None = None,
) -> float | None:
    """结束玩家当前会话；没有活动会话时保持幂等。"""

    timestamp = datetime.now().timestamp() if now is None else float(now)
    normalized_name = normalize_minecraft_player_name(player_name)
    if normalized_name is None:
        normalized_name = str(player_name).strip()
    with _database(db_path) as connection:
        active_rows = connection.execute(
            "SELECT player_name, started_at FROM playtime_sessions "
            "WHERE server_name = ? AND ended_at IS NULL",
            (server_name,),
        ).fetchall()
        matching_rows = [
            (str(stored_name), float(started_at))
            for stored_name, started_at in active_rows
            if (normalize_minecraft_player_name(stored_name) or str(stored_name).strip())
            == normalized_name
        ]
        if not matching_rows:
            return None
        for stored_name, _ in matching_rows:
            connection.execute(
                "UPDATE playtime_sessions SET ended_at = ?, last_seen_at = ? "
                "WHERE server_name = ? AND player_name = ? AND ended_at IS NULL",
                (timestamp, timestamp, server_name, stored_name),
            )
        return max(0.0, timestamp - min(started_at for _, started_at in matching_rows))


def get_current_session_duration(
    server_name: str,
    player_name: str,
    *,
    now: float | None = None,
    at_last_seen: bool = False,
    db_path: Path | str | None = None,
) -> float | None:
    """返回玩家当前未结束会话的时长；离线或无记录时返回 None。"""

    timestamp = datetime.now().timestamp() if now is None else float(now)
    normalized_name = normalize_minecraft_player_name(player_name)
    if normalized_name is None:
        return None
    with _database(db_path) as connection:
        rows = connection.execute(
            "SELECT player_name, started_at, last_seen_at "
            "FROM playtime_sessions "
            "WHERE server_name = ? AND ended_at IS NULL",
            (server_name,),
        ).fetchall()
    durations = [
        max(
            0.0,
            (float(last_seen_at) if at_last_seen else timestamp)
            - float(started_at),
        )
        for stored_name, started_at, last_seen_at in rows
        if normalize_minecraft_player_name(stored_name) == normalized_name
    ]
    return max(durations, default=None)


def get_current_session_durations(
    server_name: str,
    player_names: Iterable[str],
    *,
    at_last_seen: bool = False,
    db_path: Path | str | None = None,
) -> dict[str, float]:
    """批量返回指定玩家当前活动会话的时长。"""

    normalized_names = sorted(
        {
            normalized_name
            for player_name in player_names
            if (normalized_name := normalize_minecraft_player_name(player_name))
        },
        key=str.casefold,
    )
    if not normalized_names:
        return {}

    with _database(db_path) as connection:
        rows = connection.execute(
            "SELECT player_name, started_at, last_seen_at "
            "FROM playtime_sessions "
            "WHERE server_name = ? AND ended_at IS NULL",
            (server_name,),
        ).fetchall()

    timestamp = datetime.now().timestamp()
    durations: dict[str, float] = {}
    for player_name, started_at, last_seen_at in rows:
        normalized_name = normalize_minecraft_player_name(player_name)
        if normalized_name not in normalized_names:
            continue
        effective_end = float(last_seen_at) if at_last_seen else timestamp
        duration = max(0.0, effective_end - float(started_at))
        durations[normalized_name] = max(
            durations.get(normalized_name, 0.0),
            duration,
        )
    return durations


def sync_online_players(
    server_name: str,
    players: Iterable[str],
    *,
    names_complete: bool,
    end_missing_at_last_seen: bool = False,
    now: float | None = None,
    db_path: Path | str | None = None,
) -> None:
    """根据轮询结果补记上线和离线；名单不完整时不结束缺失玩家会话。"""

    timestamp = datetime.now().timestamp() if now is None else float(now)
    current_players: set[str] = set()
    for player in players:
        player_name = normalize_minecraft_player_name(player)
        if player_name is not None:
            current_players.add(player_name)
    with _database(db_path) as connection:
        active_rows = connection.execute(
            "SELECT player_name, last_seen_at FROM playtime_sessions "
            "WHERE server_name = ? AND ended_at IS NULL",
            (server_name,),
        ).fetchall()
        active_by_normalized_name: dict[str, list[tuple[str, float]]] = {}
        for stored_name, last_seen_at in active_rows:
            normalized_name = normalize_minecraft_player_name(stored_name)
            if normalized_name is not None:
                active_by_normalized_name.setdefault(normalized_name, []).append(
                    (str(stored_name), float(last_seen_at))
                )
        active_players = set(active_by_normalized_name)
        for player_name in current_players & active_players:
            for stored_name, _ in active_by_normalized_name[player_name]:
                connection.execute(
                    "UPDATE playtime_sessions SET last_seen_at = ? "
                    "WHERE server_name = ? AND player_name = ? AND ended_at IS NULL",
                    (timestamp, server_name, stored_name),
                )
        for player_name in current_players - active_players:
            connection.execute(
                "INSERT INTO playtime_sessions "
                "(server_name, player_name, started_at, last_seen_at) "
                "VALUES (?, ?, ?, ?)",
                (server_name, player_name, timestamp, timestamp),
            )
        if names_complete:
            for player_name in active_players - current_players:
                for (
                    stored_name,
                    last_seen_at,
                ) in active_by_normalized_name[player_name]:
                    ended_at = (
                        min(timestamp, last_seen_at)
                        if end_missing_at_last_seen
                        else timestamp
                    )
                    connection.execute(
                        "UPDATE playtime_sessions SET ended_at = ?, last_seen_at = ? "
                        "WHERE server_name = ? AND player_name = ? AND ended_at IS NULL",
                        (ended_at, ended_at, server_name, stored_name),
                    )


def recover_stale_sessions(
    *,
    db_path: Path | str | None = None,
) -> None:
    """按最后一次在线观测时间关闭异常中断遗留的活动会话。"""

    with _database(db_path) as connection:
        connection.execute(
            "UPDATE playtime_sessions SET ended_at = last_seen_at "
            "WHERE ended_at IS NULL"
        )


def close_all_sessions(
    *,
    now: float | None = None,
    db_path: Path | str | None = None,
) -> None:
    """按最后一次成功观测时间结束所有未关闭会话。"""

    # 保留 now 参数以兼容旧调用；纯 RCON 模式不能推测最后一次轮询后的状态。
    with _database(db_path) as connection:
        connection.execute(
            "UPDATE playtime_sessions SET ended_at = last_seen_at "
            "WHERE ended_at IS NULL"
        )


def _period_starts(now: float) -> dict[str, float]:
    current = datetime.fromtimestamp(now, tz=timezone.utc).astimezone()
    day_start = current.replace(hour=0, minute=0, second=0, microsecond=0)
    return {
        "today": day_start.timestamp(),
        "week": (day_start - timedelta(days=day_start.weekday())).timestamp(),
        "month": day_start.replace(day=1).timestamp(),
    }


def get_players(
    server_name: str,
    *,
    db_path: Path | str | None = None,
) -> set[str]:
    """返回数据库中出现过的玩家名称。"""

    with _database(db_path) as connection:
        rows = connection.execute(
            "SELECT DISTINCT player_name FROM playtime_sessions "
            "WHERE server_name = ?",
            (server_name,),
        ).fetchall()
    return {
        normalized_name
        for (player_name,) in rows
        if (normalized_name := normalize_minecraft_player_name(player_name))
        is not None
    }


def bind_minecraft_account(
    qq_user_id: int,
    minecraft_name: str,
    *,
    db_path: Path | str | None = None,
) -> str:
    """绑定 MC 账号，并保留账号已有归属。"""

    normalized_name = normalize_minecraft_player_name(minecraft_name)
    if normalized_name is None:
        return "invalid_name"

    with _database(db_path) as connection:
        # 先原子尝试插入，避免两个并发绑定请求同时通过查询后竞争主键。
        cursor = connection.execute(
            "INSERT OR IGNORE INTO minecraft_account_bindings "
            "(minecraft_name, qq_user_id, created_at) VALUES (?, ?, ?)",
            (normalized_name, qq_user_id, datetime.now().timestamp()),
        )
        if cursor.rowcount:
            return "bound"
        row = connection.execute(
            "SELECT qq_user_id FROM minecraft_account_bindings "
            "WHERE minecraft_name = ?",
            (normalized_name,),
        ).fetchone()
        if row is not None:
            return "already_bound" if int(row[0]) == qq_user_id else "owned_by_other"
    return "bound"


def unbind_minecraft_account(
    qq_user_id: int,
    minecraft_name: str,
    *,
    db_path: Path | str | None = None,
) -> str:
    """解绑指定 QQ 用户名下的 MC 账号。"""

    normalized_name = normalize_minecraft_player_name(minecraft_name)
    if normalized_name is None:
        return "invalid_name"

    with _database(db_path) as connection:
        cursor = connection.execute(
            "DELETE FROM minecraft_account_bindings "
            "WHERE qq_user_id = ? AND minecraft_name = ?",
            (qq_user_id, normalized_name),
        )
    return "unbound" if cursor.rowcount else "not_bound"


def get_minecraft_accounts(
    qq_user_id: int,
    *,
    db_path: Path | str | None = None,
) -> list[str]:
    """按名称排序返回 QQ 用户已绑定的 MC 账号。"""

    with _database(db_path) as connection:
        rows = connection.execute(
            "SELECT minecraft_name FROM minecraft_account_bindings "
            "WHERE qq_user_id = ? ORDER BY minecraft_name COLLATE NOCASE",
            (qq_user_id,),
        ).fetchall()
    return [str(row[0]) for row in rows]


def _validate_policy_user_id(qq_user_id: int) -> int:
    """校验策略操作涉及的 QQ 用户号。"""

    try:
        normalized_user_id = int(qq_user_id)
    except (TypeError, ValueError) as exc:
        raise ValueError("QQ 用户号必须为正整数") from exc
    if normalized_user_id <= 0:
        raise ValueError("QQ 用户号必须为正整数")
    return normalized_user_id


def _validate_policy_setting_key(setting_key: str) -> str:
    """校验受控游戏规则名称。"""

    if setting_key not in POLICY_SETTING_KEYS:
        raise ValueError(f"未知 Minecraft 策略：{setting_key}")
    return setting_key


def set_policy_operator(
    qq_user_id: int,
    enabled: bool,
    *,
    db_path: Path | str | None = None,
) -> bool:
    """添加或移除 OP 授权 QQ 用户；返回本次是否发生变化。"""

    normalized_user_id = _validate_policy_user_id(qq_user_id)
    with _database(db_path) as connection:
        existing = connection.execute(
            "SELECT 1 FROM minecraft_policy_operator_users WHERE qq_user_id = ?",
            (normalized_user_id,),
        ).fetchone()
        if enabled:
            if existing is not None:
                return False
            connection.execute(
                "INSERT INTO minecraft_policy_operator_users "
                "(qq_user_id, created_at) VALUES (?, ?)",
                (normalized_user_id, datetime.now().timestamp()),
            )
            return True
        if existing is None:
            return False
        connection.execute(
            "DELETE FROM minecraft_policy_operator_users WHERE qq_user_id = ?",
            (normalized_user_id,),
        )
        return True


def get_policy_operator_user_ids(
    *,
    db_path: Path | str | None = None,
) -> set[int]:
    """返回当前持久化的 OP 授权 QQ 用户集合。"""

    with _database(db_path) as connection:
        rows = connection.execute(
            "SELECT qq_user_id FROM minecraft_policy_operator_users"
        ).fetchall()
    return {int(row[0]) for row in rows}


def set_policy_setting(
    setting_key: str,
    enabled: bool,
    *,
    db_path: Path | str | None = None,
) -> None:
    """保存管理员显式设置的 Minecraft 规则目标值。"""

    normalized_key = _validate_policy_setting_key(setting_key)
    with _database(db_path) as connection:
        connection.execute(
            "INSERT INTO minecraft_policy_settings "
            "(setting_key, enabled, updated_at) VALUES (?, ?, ?) "
            "ON CONFLICT(setting_key) DO UPDATE SET "
            "enabled = excluded.enabled, updated_at = excluded.updated_at",
            (
                normalized_key,
                int(bool(enabled)),
                datetime.now().timestamp(),
            ),
        )


def get_configured_policy_settings(
    *,
    db_path: Path | str | None = None,
) -> dict[str, bool | None]:
    """返回策略目标值；None 表示管理员从未配置该规则。"""

    with _database(db_path) as connection:
        rows = connection.execute(
            "SELECT setting_key, enabled FROM minecraft_policy_settings "
            "WHERE setting_key IN (?, ?)",
            POLICY_SETTING_KEYS,
        ).fetchall()
    values: dict[str, bool | None] = dict.fromkeys(POLICY_SETTING_KEYS, None)
    values.update({str(key): bool(enabled) for key, enabled in rows})
    return values


def get_policy_settings(
    *,
    db_path: Path | str | None = None,
) -> dict[str, bool]:
    """返回面向展示的策略值；未配置策略按关闭显示。"""

    configured = get_configured_policy_settings(db_path=db_path)
    return {
        key: bool(value) if value is not None else False
        for key, value in configured.items()
    }


def get_minecraft_account_owners(
    minecraft_names: Iterable[str] | None = None,
    *,
    db_path: Path | str | None = None,
) -> dict[str, int]:
    """返回指定 MC 账号及其归属 QQ；名称按规范化结果输出。"""

    normalized_names: set[str] | None = None
    if minecraft_names is not None:
        normalized_names = {
            normalized_name
            for minecraft_name in minecraft_names
            if (
                normalized_name := normalize_minecraft_player_name(minecraft_name)
            )
            is not None
        }
        if not normalized_names:
            return {}

    with _database(db_path) as connection:
        if normalized_names is None:
            rows = connection.execute(
                "SELECT minecraft_name, qq_user_id "
                "FROM minecraft_account_bindings"
            ).fetchall()
        else:
            placeholders = ", ".join("?" for _ in normalized_names)
            rows = connection.execute(
                "SELECT minecraft_name, qq_user_id "
                "FROM minecraft_account_bindings "
                f"WHERE minecraft_name COLLATE NOCASE IN ({placeholders})",
                tuple(sorted(normalized_names, key=str.casefold)),
            ).fetchall()

    owners: dict[str, int] = {}
    for minecraft_name, qq_user_id in rows:
        normalized_name = normalize_minecraft_player_name(minecraft_name)
        if normalized_name is not None:
            owners[normalized_name] = int(qq_user_id)
    return owners


def _empty_playtime_stats() -> dict[str, float | bool]:
    return {
        "today": 0.0,
        "week": 0.0,
        "month": 0.0,
        "total": 0.0,
        "current": 0.0,
        "online": False,
    }


def get_playtimes(
    server_name: str,
    players: Iterable[str] | None = None,
    *,
    now: float | None = None,
    db_path: Path | str | None = None,
) -> dict[str, dict[str, float | bool]]:
    """一次读取并计算服务器上多个玩家的游玩时长。"""

    timestamp = datetime.now().timestamp() if now is None else float(now)
    starts = _period_starts(timestamp)
    stats_by_player: dict[str, dict[str, float | bool]] = {}
    normalized_names: list[str] | None = None
    if players is not None:
        normalized_names = sorted(
            {
                normalized_name
                for player_name in players
                if (normalized_name := normalize_minecraft_player_name(player_name))
            },
            key=str.casefold,
        )
        if not normalized_names:
            return {}
        for normalized_name in normalized_names:
            stats_by_player[normalized_name] = _empty_playtime_stats()

    query_parameters: list[object] = [timestamp, timestamp, server_name]
    query_parameters.extend(
        (
            timestamp,
            starts["today"],
            starts["week"],
            starts["month"],
        )
    )

    with _database(db_path) as connection:
        rows = connection.execute(
            "WITH bounded_sessions AS ("
            "SELECT player_name, started_at, ended_at, "
            "CASE WHEN ended_at IS NULL THEN ? ELSE MIN(ended_at, ?) END "
            "AS effective_end "
            "FROM playtime_sessions WHERE server_name = ?"
            ") "
            "SELECT player_name, "
            "SUM(MAX(0.0, effective_end - started_at)), "
            "SUM(CASE WHEN ended_at IS NULL "
            "THEN MAX(0.0, ? - started_at) ELSE 0.0 END), "
            "SUM(MAX(0.0, effective_end - MAX(started_at, ?))), "
            "SUM(MAX(0.0, effective_end - MAX(started_at, ?))), "
            "SUM(MAX(0.0, effective_end - MAX(started_at, ?))), "
            "MAX(CASE WHEN ended_at IS NULL THEN 1 ELSE 0 END) "
            "FROM bounded_sessions GROUP BY player_name",
            tuple(query_parameters),
        ).fetchall()

    for (
        player_name,
        total,
        current,
        today,
        week,
        month,
        online,
    ) in rows:
        normalized_name = normalize_minecraft_player_name(player_name)
        if normalized_name is None or (
            normalized_names is not None and normalized_name not in normalized_names
        ):
            continue
        stats = stats_by_player.setdefault(
            normalized_name,
            _empty_playtime_stats(),
        )
        for key, value in (
            ("today", today),
            ("week", week),
            ("month", month),
            ("total", total),
            ("current", current),
        ):
            stats[key] = float(stats[key]) + float(value or 0.0)
        stats["online"] = bool(stats["online"]) or bool(online)
    return stats_by_player


def get_servers(*, db_path: Path | str | None = None) -> set[str]:
    """返回数据库中存在游玩记录的服务器名称。"""

    with _database(db_path) as connection:
        rows = connection.execute(
            "SELECT DISTINCT server_name FROM playtime_sessions"
        ).fetchall()
    return {row[0] for row in rows}


def get_playtime(
    server_name: str,
    player_name: str,
    *,
    now: float | None = None,
    db_path: Path | str | None = None,
) -> dict[str, float | bool]:
    """计算指定玩家当前会话、今日/本周/本月及历史总时长（秒）。"""

    normalized_name = normalize_minecraft_player_name(player_name)
    if normalized_name is None:
        return _empty_playtime_stats()
    stats = get_playtimes(
        server_name,
        (normalized_name,),
        now=now,
        db_path=db_path,
    )
    return stats[normalized_name]

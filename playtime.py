from __future__ import annotations

import sqlite3
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .config import PLUGIN_DIR


PLAYTIME_DB_PATH = PLUGIN_DIR.parents[2] / "data" / "minecraft_tools" / "playtime.db"


def _connect(db_path: Path | str | None = None) -> sqlite3.Connection:
    path = Path(db_path or PLAYTIME_DB_PATH)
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
        connection.commit()
    except Exception:
        connection.close()
        raise
    return connection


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
    with _database(db_path) as connection:
        active = connection.execute(
            "SELECT 1 FROM playtime_sessions "
            "WHERE server_name = ? AND player_name = ? AND ended_at IS NULL LIMIT 1",
            (server_name, player_name),
        ).fetchone()
        if active is None:
            connection.execute(
                "INSERT INTO playtime_sessions "
                "(server_name, player_name, started_at, last_seen_at) "
                "VALUES (?, ?, ?, ?)",
                (server_name, player_name, timestamp, timestamp),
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
    with _database(db_path) as connection:
        row = connection.execute(
            "SELECT started_at FROM playtime_sessions "
            "WHERE server_name = ? AND player_name = ? AND ended_at IS NULL "
            "ORDER BY started_at DESC LIMIT 1",
            (server_name, player_name),
        ).fetchone()
        if row is None:
            return None
        connection.execute(
            "UPDATE playtime_sessions SET ended_at = ?, last_seen_at = ? "
            "WHERE server_name = ? AND player_name = ? AND ended_at IS NULL",
            (timestamp, timestamp, server_name, player_name),
        )
        return max(0.0, timestamp - float(row[0]))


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
    with _database(db_path) as connection:
        row = connection.execute(
            "SELECT started_at, last_seen_at FROM playtime_sessions "
            "WHERE server_name = ? AND player_name = ? AND ended_at IS NULL "
            "ORDER BY started_at DESC LIMIT 1",
            (server_name, player_name),
        ).fetchone()
    if row is None:
        return None
    effective_end = float(row[1]) if at_last_seen else timestamp
    return max(0.0, effective_end - float(row[0]))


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
        player_name = str(player).strip()
        if player_name:
            current_players.add(player_name)
    with _database(db_path) as connection:
        active_rows = connection.execute(
            "SELECT player_name, last_seen_at FROM playtime_sessions "
            "WHERE server_name = ? AND ended_at IS NULL",
            (server_name,),
        ).fetchall()
        active_last_seen = {str(row[0]): float(row[1]) for row in active_rows}
        active_players = set(active_last_seen)
        for player_name in current_players & active_players:
            connection.execute(
                "UPDATE playtime_sessions SET last_seen_at = ? "
                "WHERE server_name = ? AND player_name = ? AND ended_at IS NULL",
                (timestamp, server_name, player_name),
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
                ended_at = (
                    min(timestamp, active_last_seen[player_name])
                    if end_missing_at_last_seen
                    else timestamp
                )
                connection.execute(
                    "UPDATE playtime_sessions SET ended_at = ?, last_seen_at = ? "
                    "WHERE server_name = ? AND player_name = ? AND ended_at IS NULL",
                    (ended_at, ended_at, server_name, player_name),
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
    """结束所有未关闭会话，避免机器人离线时间被计入游玩时长。"""

    timestamp = datetime.now().timestamp() if now is None else float(now)
    with _database(db_path) as connection:
        connection.execute(
            "UPDATE playtime_sessions SET ended_at = ?, last_seen_at = ? "
            "WHERE ended_at IS NULL",
            (timestamp, timestamp),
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
    return {row[0] for row in rows}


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
    if players is not None:
        for player_name in players:
            normalized_name = str(player_name).strip()
            if normalized_name:
                stats_by_player.setdefault(normalized_name, _empty_playtime_stats())

    with _database(db_path) as connection:
        rows = connection.execute(
            "SELECT player_name, started_at, ended_at "
            "FROM playtime_sessions WHERE server_name = ?",
            (server_name,),
        ).fetchall()

    for player_name, started_at, ended_at in rows:
        stats = stats_by_player.setdefault(
            str(player_name),
            _empty_playtime_stats(),
        )
        end = timestamp if ended_at is None else min(float(ended_at), timestamp)
        start = float(started_at)
        if ended_at is None:
            stats["online"] = True
            stats["current"] = float(stats["current"]) + max(0.0, timestamp - start)
        stats["total"] = float(stats["total"]) + max(0.0, end - start)
        for period, period_start in starts.items():
            stats[period] = float(stats[period]) + max(
                0.0,
                end - max(start, period_start),
            )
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

    normalized_name = str(player_name).strip()
    stats = get_playtimes(
        server_name,
        (normalized_name,),
        now=now,
        db_path=db_path,
    )
    return stats[normalized_name]

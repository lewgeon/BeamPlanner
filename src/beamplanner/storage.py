from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from .utils import json_dumps, json_loads, utcnow_iso

SCHEMA = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS users (
    id TEXT PRIMARY KEY,
    username TEXT NOT NULL UNIQUE,
    display_name TEXT NOT NULL,
    password_hash TEXT NOT NULL,
    must_change_password INTEGER NOT NULL DEFAULT 0,
    awaiting_assignment INTEGER NOT NULL DEFAULT 0,
    role TEXT NOT NULL DEFAULT 'member',
    status TEXT NOT NULL DEFAULT 'active',
    created_at TEXT NOT NULL,
    last_login_at TEXT
);

CREATE TABLE IF NOT EXISTS sessions (
    token_hash TEXT PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    revoked_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_sessions_user ON sessions(user_id);

CREATE TABLE IF NOT EXISTS login_failures (
    source TEXT NOT NULL,
    account_key TEXT NOT NULL,
    attempted_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_login_source ON login_failures(source, attempted_at);
CREATE INDEX IF NOT EXISTS idx_login_time ON login_failures(attempted_at);

CREATE TABLE IF NOT EXISTS workspaces (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    simulation INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS workspace_members (
    workspace_id TEXT NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    user_id TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT 'researcher',
    PRIMARY KEY (workspace_id, user_id)
);

CREATE TABLE IF NOT EXISTS equipment_profiles (
    id TEXT NOT NULL,
    workspace_id TEXT NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    version TEXT NOT NULL,
    name TEXT NOT NULL,
    payload TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (workspace_id, id, version)
);

CREATE TABLE IF NOT EXISTS targets (
    id TEXT PRIMARY KEY,
    canonical_id TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    aliases TEXT NOT NULL DEFAULT '[]',
    object_type TEXT NOT NULL DEFAULT 'asteroid',
    orbit_version TEXT NOT NULL DEFAULT 'orbit-1',
    elements TEXT NOT NULL DEFAULT '{}',
    physical TEXT NOT NULL DEFAULT '{}',
    covariance TEXT NOT NULL DEFAULT '{}',
    covariance_status TEXT NOT NULL DEFAULT 'unknown',
    source TEXT NOT NULL DEFAULT 'synthetic',
    source_snapshot_id INTEGER,
    is_synthetic INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS source_snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    workspace_id TEXT NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    source TEXT NOT NULL,
    url TEXT,
    fetched_at TEXT NOT NULL,
    http_status INTEGER,
    sha256 TEXT NOT NULL,
    license TEXT,
    payload TEXT NOT NULL,
    notes TEXT
);

CREATE TABLE IF NOT EXISTS events (
    id TEXT PRIMARY KEY,
    workspace_id TEXT NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    target_id TEXT REFERENCES targets(id),
    event_type TEXT NOT NULL,
    event_version INTEGER NOT NULL DEFAULT 1,
    discovered_at TEXT,
    published_at TEXT,
    fetched_at TEXT NOT NULL,
    processed_at TEXT,
    dedupe_key TEXT NOT NULL,
    ranking_mode TEXT NOT NULL DEFAULT 'information_needed',
    g_status TEXT NOT NULL DEFAULT 'unknown',
    feasibility_status TEXT NOT NULL DEFAULT 'unknown',
    status TEXT NOT NULL DEFAULT 'active',
    payload TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    UNIQUE (workspace_id, dedupe_key)
);

CREATE TABLE IF NOT EXISTS catalog_versions (
    id TEXT PRIMARY KEY,
    workspace_id TEXT NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    equipment_profile_id TEXT NOT NULL,
    profile_version TEXT NOT NULL,
    parent_id TEXT,
    generated_at TEXT NOT NULL,
    input_hash TEXT NOT NULL,
    policy_version TEXT NOT NULL,
    target_count INTEGER NOT NULL DEFAULT 0,
    opportunity_count INTEGER NOT NULL DEFAULT 0,
    n_visible INTEGER NOT NULL DEFAULT 0,
    coverage TEXT NOT NULL DEFAULT '{}',
    opportunities TEXT NOT NULL DEFAULT '[]',
    change_reason TEXT,
    status TEXT NOT NULL DEFAULT 'published'
);

CREATE TABLE IF NOT EXISTS proposals (
    id TEXT PRIMARY KEY,
    workspace_id TEXT NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    catalog_version_id TEXT,
    event_id TEXT,
    target_id TEXT NOT NULL REFERENCES targets(id),
    opportunity_id TEXT NOT NULL,
    version INTEGER NOT NULL DEFAULT 1,
    method TEXT NOT NULL DEFAULT 'range_rate',
    duration_s INTEGER NOT NULL,
    setup_seconds INTEGER NOT NULL DEFAULT 0,
    setup_scope TEXT NOT NULL DEFAULT 'window',
    start_utc TEXT NOT NULL,
    end_utc TEXT NOT NULL,
    g_nats REAL,
    g_status TEXT NOT NULL DEFAULT 'unknown',
    g_dim INTEGER NOT NULL DEFAULT 2,
    u_value REAL,
    ranking_mode TEXT NOT NULL DEFAULT 'information_needed',
    feasibility_status TEXT NOT NULL DEFAULT 'unknown',
    quality TEXT NOT NULL DEFAULT '{}',
    cost TEXT NOT NULL DEFAULT '{}',
    components TEXT NOT NULL DEFAULT '{}',
    assumptions TEXT NOT NULL DEFAULT '[]',
    evidence TEXT NOT NULL DEFAULT '[]',
    expires_at TEXT,
    status TEXT NOT NULL DEFAULT 'active',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS notifications (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    workspace_id TEXT NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    event_id TEXT,
    proposal_id TEXT,
    type TEXT NOT NULL,
    dedupe_key TEXT NOT NULL,
    title TEXT NOT NULL,
    body TEXT NOT NULL,
    created_at TEXT NOT NULL,
    read_at TEXT,
    UNIQUE (workspace_id, dedupe_key)
);

CREATE TABLE IF NOT EXISTS decisions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    workspace_id TEXT NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    proposal_id TEXT NOT NULL,
    action TEXT NOT NULL,
    actor TEXT NOT NULL,
    note TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS previews (
    id TEXT PRIMARY KEY,
    workspace_id TEXT NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    base_version_id TEXT NOT NULL,
    proposal_id TEXT NOT NULL,
    diff TEXT NOT NULL DEFAULT '{}',
    validation TEXT NOT NULL DEFAULT '{}',
    status TEXT NOT NULL DEFAULT 'ready',
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS schedule_versions (
    id TEXT PRIMARY KEY,
    workspace_id TEXT NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    base_version_id TEXT,
    status TEXT NOT NULL DEFAULT 'published',
    actor TEXT NOT NULL,
    idempotency_key TEXT,
    items TEXT NOT NULL DEFAULT '[]',
    validation TEXT NOT NULL DEFAULT '{}',
    diff TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_schedule_idem
ON schedule_versions(workspace_id, idempotency_key)
WHERE idempotency_key IS NOT NULL;

CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    workspace_id TEXT,
    entity_type TEXT NOT NULL,
    entity_id TEXT NOT NULL,
    action TEXT NOT NULL,
    actor TEXT NOT NULL DEFAULT 'system',
    note TEXT,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_events_workspace ON events(workspace_id, id);
CREATE INDEX IF NOT EXISTS idx_catalog_workspace ON catalog_versions(workspace_id, generated_at);
CREATE INDEX IF NOT EXISTS idx_proposals_workspace ON proposals(workspace_id, catalog_version_id);
CREATE INDEX IF NOT EXISTS idx_notifications_workspace ON notifications(workspace_id, id);
CREATE INDEX IF NOT EXISTS idx_schedule_workspace ON schedule_versions(workspace_id, created_at);
"""


def connect(path: Path | str) -> sqlite3.Connection:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(str(target), timeout=30)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    connection.execute("PRAGMA journal_mode = WAL")
    return connection


def init_db(path: Path | str) -> None:
    with session(path) as connection:
        connection.executescript(SCHEMA)
        connection.execute("BEGIN IMMEDIATE")
        columns = {row["name"] for row in connection.execute("PRAGMA table_info(users)")}
        for flag in ("must_change_password", "awaiting_assignment"):
            if flag not in columns:
                connection.execute(f"ALTER TABLE users ADD COLUMN {flag} INTEGER NOT NULL DEFAULT 0")
        proposal_columns = {row["name"] for row in connection.execute("PRAGMA table_info(proposals)")}
        if "setup_seconds" not in proposal_columns:
            connection.execute("ALTER TABLE proposals ADD COLUMN setup_seconds INTEGER NOT NULL DEFAULT 0")
        if "setup_scope" not in proposal_columns:
            connection.execute("ALTER TABLE proposals ADD COLUMN setup_scope TEXT NOT NULL DEFAULT 'window'")
        connection.execute(
            "INSERT INTO meta(key, value) VALUES('schema_version', '5') "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value"
        )


@contextmanager
def write_transaction(connection: sqlite3.Connection) -> Iterator[None]:
    """Acquire a write lock, or isolate a service operation within its caller's transaction."""
    nested = connection.in_transaction
    connection.execute("SAVEPOINT service_change" if nested else "BEGIN IMMEDIATE")
    try:
        yield
    except Exception:
        if nested:
            connection.execute("ROLLBACK TO service_change")
            connection.execute("RELEASE service_change")
        else:
            connection.rollback()
        raise
    else:
        if nested:
            connection.execute("RELEASE service_change")
        else:
            connection.commit()


@contextmanager
def session(path: Path | str, *, read_snapshot: bool = False) -> Iterator[sqlite3.Connection]:
    connection = connect(path)
    try:
        # Keep authorization and the data returned by a multi-query view at the same point in time.
        if read_snapshot:
            connection.execute("BEGIN")
        yield connection
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def audit(
    connection: sqlite3.Connection,
    workspace_id: str | None,
    entity_type: str,
    entity_id: str,
    action: str,
    actor: str = "system",
    note: str = "",
) -> None:
    """向 audit_log 表写入一条审计记录。

    本函数只负责插入，不提交事务；提交或回滚由调用方的 session() 统一处理，
    因此审计写入失败时会与同一事务内的业务变更一起回滚。

    Args:
        connection: 已打开的 SQLite 连接，需处于调用方的事务内。
        workspace_id: 动作所属工作区 ID；平台级动作（如账号管理）传 None。
        entity_type: 操作对象类型，如 "equipment"、"schedule"、"user"。
        entity_id: 操作对象 ID。
        action: 动作标识，如 "schedule_published"；使用稳定的英文键便于检索。
        actor: 操作者，取用户 ID，或 "system"、"cli"、"seed" 等来源标记。
        note: 可直接展示给使用者的中文说明，可为空字符串。

    Returns:
        None
    """
    connection.execute(
        "INSERT INTO audit_log(workspace_id, entity_type, entity_id, action, actor, note, created_at) "
        "VALUES(?, ?, ?, ?, ?, ?, ?)",
        (workspace_id, entity_type, entity_id, action, actor, note, utcnow_iso()),
    )


def list_audit(connection: sqlite3.Connection, workspace_id: str, limit: int = 40) -> list[dict[str, Any]]:
    rows = connection.execute(
        "SELECT * FROM audit_log WHERE workspace_id = ? ORDER BY id DESC LIMIT ?",
        (workspace_id, limit),
    ).fetchall()
    return [dict(row) for row in rows]


def list_users(connection: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = connection.execute(
        "SELECT id, username, display_name, role, status, created_at, last_login_at "
        "FROM users ORDER BY username"
    ).fetchall()
    return [dict(row) for row in rows]


def list_all_workspaces(connection: sqlite3.Connection) -> list[dict[str, Any]]:
    workspaces = {
        row["id"]: {**dict(row), "members": []}
        for row in connection.execute("SELECT * FROM workspaces ORDER BY created_at DESC, id")
    }
    rows = connection.execute(
        "SELECT m.workspace_id, m.user_id AS id, m.role, u.username, u.display_name, u.status, u.role AS platform_role "
        "FROM workspace_members m LEFT JOIN users u ON u.id = m.user_id "
        "ORDER BY m.role != 'owner', u.username, m.user_id"
    )
    for row in rows:
        workspace = workspaces.get(row["workspace_id"])
        if workspace is not None:
            workspace["members"].append(dict(row))
    for workspace in workspaces.values():
        members = workspace["members"]
        workspace["member_count"] = len(members)
        workspace["owners"] = ", ".join(m["username"] for m in members if m["role"] == "owner" and m["username"])
    return list(workspaces.values())


def add_workspace_member(
    connection: sqlite3.Connection, workspace_id: str, user_id: str, role: str = "member"
) -> bool:
    inserted = connection.execute(
        "INSERT INTO workspace_members(workspace_id, user_id, role) VALUES(?, ?, ?) "
        "ON CONFLICT(workspace_id, user_id) DO NOTHING",
        (workspace_id, user_id, role),
    )
    if inserted.rowcount:
        return True
    existing = connection.execute(
        "SELECT role FROM workspace_members WHERE workspace_id = ? AND user_id = ?",
        (workspace_id, user_id),
    ).fetchone()
    if existing["role"] != role:
        raise ValueError("该账号已属于此工作区，添加成员不能更改其角色")
    return False


def list_platform_audit(connection: sqlite3.Connection, limit: int = 50) -> list[dict[str, Any]]:
    rows = connection.execute(
        "SELECT a.*, u.username AS actor_username, u.display_name AS actor_display_name "
        "FROM audit_log a LEFT JOIN users u ON u.id = a.actor "
        "WHERE a.workspace_id IS NULL ORDER BY a.id DESC LIMIT ?",
        (limit,),
    ).fetchall()
    return [dict(row) for row in rows]


def create_workspace(
    connection: sqlite3.Connection,
    workspace_id: str,
    name: str,
    *,
    simulation: bool,
    user_id: str,
    role: str = "researcher",
) -> None:
    now = utcnow_iso()
    connection.execute(
        "INSERT INTO workspaces(id, name, simulation, created_at) VALUES(?, ?, ?, ?) "
        "ON CONFLICT(id) DO UPDATE SET name = excluded.name, simulation = excluded.simulation",
        (workspace_id, name, 1 if simulation else 0, now),
    )
    connection.execute(
        "INSERT OR IGNORE INTO workspace_members(workspace_id, user_id, role) VALUES(?, ?, ?)",
        (workspace_id, user_id, role),
    )


def is_member(connection: sqlite3.Connection, workspace_id: str, user_id: str) -> bool:
    row = connection.execute(
        "SELECT 1 FROM workspace_members WHERE workspace_id = ? AND user_id = ?",
        (workspace_id, user_id),
    ).fetchone()
    return row is not None


def list_workspaces(connection: sqlite3.Connection, user_id: str) -> list[dict[str, Any]]:
    rows = connection.execute(
        "SELECT w.*, m.role FROM workspaces w JOIN workspace_members m ON m.workspace_id = w.id "
        "WHERE m.user_id = ? ORDER BY w.id",
        (user_id,),
    ).fetchall()
    return [dict(row) for row in rows]


def get_workspace(connection: sqlite3.Connection, workspace_id: str) -> dict[str, Any] | None:
    row = connection.execute("SELECT * FROM workspaces WHERE id = ?", (workspace_id,)).fetchone()
    return dict(row) if row else None


def save_profile(
    connection: sqlite3.Connection,
    workspace_id: str,
    profile: dict[str, Any],
) -> None:
    """向 equipment_profiles 表写入一份设备配置快照。

    以 (workspace_id, id, version) 为唯一键做幂等写入：同一版本重复保存只覆盖
    name 与 payload，不会新增行。整份配置序列化为 JSON 存入 payload，供
    latest_profile() 等读取方还原。

    本函数不提交事务，提交或回滚由调用方的 session() 统一处理。

    Args:
        connection: 已打开的 SQLite 连接，需处于调用方的事务内。
        workspace_id: 配置所属的工作区 ID。
        profile: 设备配置字典，须包含 identity 子字典（含 id、version、name）。

    Returns:
        None
    """
    identity = profile["identity"]
    connection.execute(
        "INSERT INTO equipment_profiles(id, workspace_id, version, name, payload, created_at) "
        "VALUES(?, ?, ?, ?, ?, ?) "
        "ON CONFLICT(workspace_id, id, version) DO UPDATE SET name = excluded.name, payload = excluded.payload",
        (
            identity["id"],
            workspace_id,
            identity["version"],
            identity["name"],
            json_dumps(profile),
            utcnow_iso(),
        ),
    )


def latest_profile(connection: sqlite3.Connection, workspace_id: str) -> dict[str, Any] | None:
    row = connection.execute(
        "SELECT * FROM equipment_profiles WHERE workspace_id = ? ORDER BY created_at DESC, rowid DESC LIMIT 1",
        (workspace_id,),
    ).fetchone()
    return json_loads(row["payload"], None) if row else None


def list_profiles(connection: sqlite3.Connection, workspace_id: str) -> list[dict[str, Any]]:
    rows = connection.execute(
        "SELECT * FROM equipment_profiles WHERE workspace_id = ? ORDER BY created_at DESC, rowid DESC",
        (workspace_id,),
    ).fetchall()
    return [json_loads(row["payload"], {}) for row in rows]


def upsert_target(connection: sqlite3.Connection, target: dict[str, Any]) -> None:
    now = utcnow_iso()
    connection.execute(
        "INSERT INTO targets(id, canonical_id, name, aliases, object_type, orbit_version, elements, "
        "physical, covariance, covariance_status, source, source_snapshot_id, is_synthetic, "
        "created_at, updated_at) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
        "ON CONFLICT(id) DO UPDATE SET canonical_id = excluded.canonical_id, name = excluded.name, "
        "aliases = excluded.aliases, object_type = excluded.object_type, orbit_version = excluded.orbit_version, "
        "elements = excluded.elements, physical = excluded.physical, covariance = excluded.covariance, "
        "covariance_status = excluded.covariance_status, source = excluded.source, "
        "source_snapshot_id = excluded.source_snapshot_id, is_synthetic = excluded.is_synthetic, "
        "updated_at = excluded.updated_at",
        (
            target["id"],
            target["canonical_id"],
            target["name"],
            json_dumps(target.get("aliases", [])),
            target.get("object_type", "asteroid"),
            target.get("orbit_version", "orbit-1"),
            json_dumps(target.get("elements", {})),
            json_dumps(target.get("physical", {})),
            json_dumps(target.get("covariance", {})),
            target.get("covariance_status", "unknown"),
            target.get("source", "synthetic"),
            target.get("source_snapshot_id"),
            1 if target.get("is_synthetic", True) else 0,
            now,
            now,
        ),
    )


def _target_from_row(row: sqlite3.Row) -> dict[str, Any]:
    data = dict(row)
    for key in ("aliases", "elements", "physical", "covariance"):
        data[key] = json_loads(data[key], [] if key == "aliases" else {})
    data["is_synthetic"] = bool(data["is_synthetic"])
    return data


def get_target(connection: sqlite3.Connection, target_id: str) -> dict[str, Any] | None:
    row = connection.execute("SELECT * FROM targets WHERE id = ?", (target_id,)).fetchone()
    if not row:
        return None
    return _target_from_row(row)


def list_targets(connection: sqlite3.Connection, limit: int | None = None) -> list[dict[str, Any]]:
    sql = "SELECT * FROM targets ORDER BY canonical_id"
    if limit:
        sql += " LIMIT ?"
    rows = connection.execute(sql, (limit,) if limit else ()).fetchall()
    return [_target_from_row(row) for row in rows]


def insert_snapshot(
    connection: sqlite3.Connection,
    *,
    workspace_id: str,
    source: str,
    url: str,
    fetched_at: str,
    http_status: int,
    sha256: str,
    payload: Any,
    license_text: str = "",
    notes: str = "",
) -> int:
    cursor = connection.execute(
        "INSERT INTO source_snapshots(workspace_id, source, url, fetched_at, http_status, sha256, "
        "license, payload, notes) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (workspace_id, source, url, fetched_at, http_status, sha256, license_text, json_dumps(payload), notes),
    )
    return int(cursor.lastrowid)


def insert_event(connection: sqlite3.Connection, event: dict[str, Any]) -> None:
    connection.execute(
        "INSERT INTO events(id, workspace_id, target_id, event_type, event_version, discovered_at, "
        "published_at, fetched_at, processed_at, dedupe_key, ranking_mode, g_status, feasibility_status, "
        "status, payload, created_at) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            event["id"],
            event["workspace_id"],
            event.get("target_id"),
            event["event_type"],
            event.get("event_version", 1),
            event.get("discovered_at"),
            event.get("published_at"),
            event["fetched_at"],
            event.get("processed_at"),
            event["dedupe_key"],
            event.get("ranking_mode", "information_needed"),
            event.get("g_status", "unknown"),
            event.get("feasibility_status", "unknown"),
            event.get("status", "active"),
            json_dumps(event.get("payload", {})),
            utcnow_iso(),
        ),
    )


def find_event(connection: sqlite3.Connection, workspace_id: str, dedupe_key: str) -> dict[str, Any] | None:
    row = connection.execute(
        "SELECT * FROM events WHERE workspace_id = ? AND dedupe_key = ?",
        (workspace_id, dedupe_key),
    ).fetchone()
    return dict(row) if row else None


def get_event(connection: sqlite3.Connection, workspace_id: str, event_id: str) -> dict[str, Any] | None:
    row = connection.execute(
        "SELECT * FROM events WHERE workspace_id = ? AND id = ?", (workspace_id, event_id)
    ).fetchone()
    if not row:
        return None
    data = dict(row)
    data["payload"] = json_loads(data["payload"], {})
    return data


def list_events(connection: sqlite3.Connection, workspace_id: str, limit: int = 50) -> list[dict[str, Any]]:
    rows = connection.execute(
        "SELECT * FROM events WHERE workspace_id = ? ORDER BY fetched_at DESC LIMIT ?",
        (workspace_id, limit),
    ).fetchall()
    result = []
    for row in rows:
        data = dict(row)
        data["payload"] = json_loads(data["payload"], {})
        result.append(data)
    return result


def update_event(connection: sqlite3.Connection, workspace_id: str, event_id: str, **fields: Any) -> None:
    allowed = {"ranking_mode", "g_status", "feasibility_status", "status", "processed_at", "payload"}
    parts = []
    values = []
    for key, value in fields.items():
        if key not in allowed:
            continue
        parts.append(f"{key} = ?")
        values.append(json_dumps(value) if key == "payload" else value)
    if not parts:
        return
    values.extend([workspace_id, event_id])
    connection.execute(
        f"UPDATE events SET {', '.join(parts)} WHERE workspace_id = ? AND id = ?", values
    )


def insert_catalog(connection: sqlite3.Connection, catalog: dict[str, Any]) -> None:
    connection.execute(
        "INSERT INTO catalog_versions(id, workspace_id, equipment_profile_id, profile_version, parent_id, "
        "generated_at, input_hash, policy_version, target_count, opportunity_count, n_visible, coverage, "
        "opportunities, change_reason, status) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            catalog["id"],
            catalog["workspace_id"],
            catalog["equipment_profile_id"],
            catalog["profile_version"],
            catalog.get("parent_id"),
            catalog["generated_at"],
            catalog["input_hash"],
            catalog["policy_version"],
            catalog["target_count"],
            catalog["opportunity_count"],
            catalog["n_visible"],
            json_dumps(catalog.get("coverage", {})),
            json_dumps(catalog.get("opportunities", [])),
            catalog.get("change_reason", ""),
            catalog.get("status", "published"),
        ),
    )


def _catalog_row(row: sqlite3.Row) -> dict[str, Any]:
    data = dict(row)
    data["coverage"] = json_loads(data["coverage"], {})
    data["opportunities"] = json_loads(data["opportunities"], [])
    return data


def get_catalog(connection: sqlite3.Connection, workspace_id: str, catalog_id: str) -> dict[str, Any] | None:
    row = connection.execute(
        "SELECT * FROM catalog_versions WHERE workspace_id = ? AND id = ?",
        (workspace_id, catalog_id),
    ).fetchone()
    return _catalog_row(row) if row else None


def latest_catalog(connection: sqlite3.Connection, workspace_id: str) -> dict[str, Any] | None:
    row = connection.execute(
        "SELECT * FROM catalog_versions WHERE workspace_id = ? ORDER BY generated_at DESC, rowid DESC LIMIT 1",
        (workspace_id,),
    ).fetchone()
    return _catalog_row(row) if row else None


def previous_catalog(
    connection: sqlite3.Connection, workspace_id: str, catalog: dict[str, Any]
) -> dict[str, Any] | None:
    parent = catalog.get("parent_id")
    return get_catalog(connection, workspace_id, parent) if parent else None


def list_catalogs(connection: sqlite3.Connection, workspace_id: str, limit: int = 20) -> list[dict[str, Any]]:
    rows = connection.execute(
        "SELECT * FROM catalog_versions WHERE workspace_id = ? ORDER BY generated_at DESC, rowid DESC LIMIT ?",
        (workspace_id, limit),
    ).fetchall()
    return [_catalog_row(row) for row in rows]


def insert_proposals(connection: sqlite3.Connection, proposals: list[dict[str, Any]]) -> None:
    for proposal in proposals:
        connection.execute(
            "INSERT INTO proposals(id, workspace_id, catalog_version_id, event_id, target_id, opportunity_id, "
            "version, method, duration_s, setup_seconds, setup_scope, start_utc, end_utc, "
            "g_nats, g_status, g_dim, u_value, ranking_mode, "
            "feasibility_status, quality, cost, components, assumptions, evidence, expires_at, status, created_at) "
            "VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(id) DO UPDATE SET status = excluded.status, g_nats = excluded.g_nats, "
            "g_status = excluded.g_status, u_value = excluded.u_value, ranking_mode = excluded.ranking_mode, "
            "feasibility_status = excluded.feasibility_status, quality = excluded.quality, "
            "cost = excluded.cost, components = excluded.components, assumptions = excluded.assumptions, "
            "evidence = excluded.evidence, expires_at = excluded.expires_at, "
            "setup_seconds = excluded.setup_seconds, setup_scope = excluded.setup_scope",
            (
                proposal["id"],
                proposal["workspace_id"],
                proposal.get("catalog_version_id"),
                proposal.get("event_id"),
                proposal["target_id"],
                proposal["opportunity_id"],
                proposal.get("version", 1),
                proposal.get("method", "range_rate"),
                proposal["duration_s"],
                proposal.get("setup_seconds", 0),
                proposal.get("setup_scope", "window"),
                proposal["start_utc"],
                proposal["end_utc"],
                proposal.get("g_nats"),
                proposal.get("g_status", "unknown"),
                proposal.get("g_dim", 2),
                proposal.get("u_value"),
                proposal.get("ranking_mode", "information_needed"),
                proposal.get("feasibility_status", "unknown"),
                json_dumps(proposal.get("quality", {})),
                json_dumps(proposal.get("cost", {})),
                json_dumps(proposal.get("components", {})),
                json_dumps(proposal.get("assumptions", [])),
                json_dumps(proposal.get("evidence", [])),
                proposal.get("expires_at"),
                proposal.get("status", "active"),
                utcnow_iso(),
            ),
        )


def _proposal_row(row: sqlite3.Row) -> dict[str, Any]:
    data = dict(row)
    for key in ("quality", "cost", "components", "assumptions", "evidence"):
        data[key] = json_loads(data[key], {} if key in {"quality", "cost", "components"} else [])
    return data


def get_proposal(connection: sqlite3.Connection, workspace_id: str, proposal_id: str) -> dict[str, Any] | None:
    row = connection.execute(
        "SELECT * FROM proposals WHERE workspace_id = ? AND id = ?", (workspace_id, proposal_id)
    ).fetchone()
    return _proposal_row(row) if row else None


def list_proposals(
    connection: sqlite3.Connection,
    workspace_id: str,
    catalog_version_id: str | None = None,
    event_id: str | None = None,
    limit: int | None = None,
) -> list[dict[str, Any]]:
    sql = "SELECT * FROM proposals WHERE workspace_id = ?"
    params: list[Any] = [workspace_id]
    if catalog_version_id:
        sql += " AND catalog_version_id = ?"
        params.append(catalog_version_id)
    if event_id:
        sql += " AND event_id = ?"
        params.append(event_id)
    sql += " ORDER BY COALESCE(u_value, -1) DESC, target_id, duration_s"
    if limit:
        sql += " LIMIT ?"
        params.append(limit)
    rows = connection.execute(sql, params).fetchall()
    return [_proposal_row(row) for row in rows]


def update_proposals_status(
    connection: sqlite3.Connection, workspace_id: str, proposal_ids: list[str], status: str
) -> None:
    for proposal_id in proposal_ids:
        connection.execute(
            "UPDATE proposals SET status = ? WHERE workspace_id = ? AND id = ?",
            (status, workspace_id, proposal_id),
        )


def insert_notification(
    connection: sqlite3.Connection,
    *,
    workspace_id: str,
    event_id: str | None,
    proposal_id: str | None,
    type: str,
    dedupe_key: str,
    title: str,
    body: str,
) -> int | None:
    existing = connection.execute(
        "SELECT id FROM notifications WHERE workspace_id = ? AND dedupe_key = ?",
        (workspace_id, dedupe_key),
    ).fetchone()
    if existing:
        return None
    cursor = connection.execute(
        "INSERT INTO notifications(workspace_id, event_id, proposal_id, type, dedupe_key, title, body, created_at) "
        "VALUES(?, ?, ?, ?, ?, ?, ?, ?)",
        (workspace_id, event_id, proposal_id, type, dedupe_key, title, body, utcnow_iso()),
    )
    return int(cursor.lastrowid)


def list_notifications(
    connection: sqlite3.Connection, workspace_id: str, since_id: int = 0, limit: int = 30,
    *, latest: bool = False,
) -> list[dict[str, Any]]:
    # The inbox starts with recent messages. Polling consumes older-to-newer pages by cursor.
    order = "DESC" if latest else "ASC"
    rows = connection.execute(
        f"SELECT * FROM notifications WHERE workspace_id = ? AND id > ? ORDER BY id {order} LIMIT ?",
        (workspace_id, since_id, limit),
    ).fetchall()
    return [dict(row) for row in (reversed(rows) if latest else rows)]


def unread_notifications(connection: sqlite3.Connection, workspace_id: str) -> int:
    row = connection.execute(
        "SELECT COUNT(*) AS n FROM notifications WHERE workspace_id = ? AND read_at IS NULL",
        (workspace_id,),
    ).fetchone()
    return int(row["n"])


def mark_notifications_read(connection: sqlite3.Connection, workspace_id: str, until_id: int) -> None:
    connection.execute(
        "UPDATE notifications SET read_at = ? WHERE workspace_id = ? AND id <= ? AND read_at IS NULL",
        (utcnow_iso(), workspace_id, until_id),
    )


def insert_decision(
    connection: sqlite3.Connection,
    *,
    workspace_id: str,
    proposal_id: str,
    action: str,
    actor: str,
    note: str = "",
) -> None:
    connection.execute(
        "INSERT INTO decisions(workspace_id, proposal_id, action, actor, note, created_at) "
        "VALUES(?, ?, ?, ?, ?, ?)",
        (workspace_id, proposal_id, action, actor, note, utcnow_iso()),
    )


def insert_preview(connection: sqlite3.Connection, preview: dict[str, Any]) -> None:
    connection.execute(
        "INSERT INTO previews(id, workspace_id, base_version_id, proposal_id, diff, validation, status, "
        "created_at, expires_at) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            preview["id"],
            preview["workspace_id"],
            preview["base_version_id"],
            preview["proposal_id"],
            json_dumps(preview.get("diff", {})),
            json_dumps(preview.get("validation", {})),
            preview.get("status", "ready"),
            preview["created_at"],
            preview["expires_at"],
        ),
    )


def get_preview(connection: sqlite3.Connection, workspace_id: str, preview_id: str) -> dict[str, Any] | None:
    row = connection.execute(
        "SELECT * FROM previews WHERE workspace_id = ? AND id = ?", (workspace_id, preview_id)
    ).fetchone()
    if not row:
        return None
    data = dict(row)
    data["diff"] = json_loads(data["diff"], {})
    data["validation"] = json_loads(data["validation"], {})
    return data


def insert_schedule_version(connection: sqlite3.Connection, version: dict[str, Any]) -> None:
    connection.execute(
        "INSERT INTO schedule_versions(id, workspace_id, base_version_id, status, actor, idempotency_key, "
        "items, validation, diff, created_at) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            version["id"],
            version["workspace_id"],
            version.get("base_version_id"),
            version.get("status", "published"),
            version["actor"],
            version.get("idempotency_key"),
            json_dumps(version.get("items", [])),
            json_dumps(version.get("validation", {})),
            json_dumps(version.get("diff", {})),
            version["created_at"],
        ),
    )


def _schedule_row(row: sqlite3.Row) -> dict[str, Any]:
    data = dict(row)
    for key in ("items", "validation", "diff"):
        data[key] = json_loads(data[key], [] if key == "items" else {})
    return data


def get_schedule(connection: sqlite3.Connection, workspace_id: str, version_id: str) -> dict[str, Any] | None:
    row = connection.execute(
        "SELECT * FROM schedule_versions WHERE workspace_id = ? AND id = ?",
        (workspace_id, version_id),
    ).fetchone()
    return _schedule_row(row) if row else None


def latest_schedule(connection: sqlite3.Connection, workspace_id: str) -> dict[str, Any] | None:
    row = connection.execute(
        "SELECT * FROM schedule_versions WHERE workspace_id = ? AND status = 'published' "
        "ORDER BY created_at DESC, rowid DESC LIMIT 1",
        (workspace_id,),
    ).fetchone()
    return _schedule_row(row) if row else None


def list_schedules(connection: sqlite3.Connection, workspace_id: str, limit: int = 20) -> list[dict[str, Any]]:
    rows = connection.execute(
        "SELECT * FROM schedule_versions WHERE workspace_id = ? ORDER BY created_at DESC, rowid DESC LIMIT ?",
        (workspace_id, limit),
    ).fetchall()
    return [_schedule_row(row) for row in rows]


def find_schedule_by_idempotency(
    connection: sqlite3.Connection, workspace_id: str, key: str
) -> dict[str, Any] | None:
    row = connection.execute(
        "SELECT * FROM schedule_versions WHERE workspace_id = ? AND idempotency_key = ?",
        (workspace_id, key),
    ).fetchone()
    return _schedule_row(row) if row else None


def update_preview_status(
    connection: sqlite3.Connection, workspace_id: str, preview_id: str, status: str
) -> None:
    connection.execute(
        "UPDATE previews SET status = ? WHERE workspace_id = ? AND id = ?",
        (status, workspace_id, preview_id),
    )


def get_meta(connection: sqlite3.Connection, key: str, default: str = "") -> str:
    row = connection.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return str(row["value"]) if row else default


def set_meta(connection: sqlite3.Connection, key: str, value: str) -> None:
    connection.execute(
        "INSERT INTO meta(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, value),
    )


def stats(connection: sqlite3.Connection, workspace_id: str) -> dict[str, int]:
    def count(sql: str) -> int:
        return int(connection.execute(sql, (workspace_id,)).fetchone()["n"])

    return {
        "catalogs": count("SELECT COUNT(*) AS n FROM catalog_versions WHERE workspace_id = ?"),
        "events": count("SELECT COUNT(*) AS n FROM events WHERE workspace_id = ?"),
        "proposals": count("SELECT COUNT(*) AS n FROM proposals WHERE workspace_id = ?"),
        "schedules": count("SELECT COUNT(*) AS n FROM schedule_versions WHERE workspace_id = ?"),
        "unread": int(
            connection.execute(
                "SELECT COUNT(*) AS n FROM notifications WHERE workspace_id = ? AND read_at IS NULL",
                (workspace_id,),
            ).fetchone()["n"]
        ),
    }

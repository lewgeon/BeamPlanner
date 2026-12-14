from __future__ import annotations

import json
import secrets
import sqlite3
from contextlib import contextmanager
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Iterator

from beamplanner_status import (
    ACTIVE,
    INFORMATION_NEEDED,
    KIND_PROPOSAL,
    PUBLISHED,
    READY,
    SCHEDULE_ITEM_KINDS,
    UNKNOWN,
)
from .config import EquipmentProfileError, validate_equipment
from .postgres import PostgresConnection, schema_statements
from .utils import json_dumps, json_loads, stable_id, utcnow_iso

SCHEMA = f"""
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
    status TEXT NOT NULL DEFAULT '{ACTIVE}',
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
    role TEXT NOT NULL,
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
    elements TEXT NOT NULL DEFAULT '{{}}',
    physical TEXT NOT NULL DEFAULT '{{}}',
    covariance TEXT NOT NULL DEFAULT '{{}}',
    covariance_status TEXT NOT NULL DEFAULT '{UNKNOWN}',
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

CREATE TABLE IF NOT EXISTS global_source_snapshots (
    id INTEGER PRIMARY KEY,
    source TEXT NOT NULL,
    url TEXT NOT NULL,
    fetched_at TEXT NOT NULL,
    http_status INTEGER NOT NULL,
    sha256 TEXT NOT NULL,
    license TEXT NOT NULL,
    payload TEXT NOT NULL,
    UNIQUE (source, url, sha256)
);

CREATE TABLE IF NOT EXISTS target_library_details (
    target_id TEXT PRIMARY KEY REFERENCES targets(id),
    designation TEXT NOT NULL UNIQUE,
    cad_snapshot_id INTEGER NOT NULL REFERENCES global_source_snapshots(id),
    sbdb_snapshot_id INTEGER REFERENCES global_source_snapshots(id),
    sbdb_target TEXT,
    approach TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS survey_target_selections (
    workspace_id TEXT NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    target_id TEXT NOT NULL REFERENCES target_library_details(target_id) ON DELETE CASCADE,
    selected INTEGER NOT NULL DEFAULT 1 CHECK(selected IN (0, 1)),
    PRIMARY KEY(workspace_id, target_id)
);

CREATE TABLE IF NOT EXISTS survey_target_assessments (
    workspace_id TEXT NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    scope TEXT NOT NULL,
    target_id TEXT NOT NULL REFERENCES target_library_details(target_id) ON DELETE CASCADE,
    revision TEXT NOT NULL,
    assessment TEXT NOT NULL,
    opportunities BLOB NOT NULL,
    PRIMARY KEY(workspace_id, scope, target_id)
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
    ranking_mode TEXT NOT NULL DEFAULT '{INFORMATION_NEEDED}',
    g_status TEXT NOT NULL DEFAULT '{UNKNOWN}',
    feasibility_status TEXT NOT NULL DEFAULT '{UNKNOWN}',
    status TEXT NOT NULL DEFAULT '{ACTIVE}',
    payload TEXT NOT NULL DEFAULT '{{}}',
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
    coverage TEXT NOT NULL DEFAULT '{{}}',
    opportunities TEXT NOT NULL DEFAULT '[]',
    change_reason TEXT,
    status TEXT NOT NULL DEFAULT '{PUBLISHED}'
);

CREATE TABLE IF NOT EXISTS proposals (
    id TEXT PRIMARY KEY,
    workspace_id TEXT NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    catalog_version_id TEXT,
    event_id TEXT,
    target_id TEXT NOT NULL REFERENCES targets(id),
    target_orbit_version TEXT,
    target_snapshot_id INTEGER,
    target_input_hash TEXT,
    record_id TEXT,
    opportunity_id TEXT NOT NULL,
    version INTEGER NOT NULL DEFAULT 1,
    method TEXT NOT NULL DEFAULT 'range_rate',
    duration_s INTEGER NOT NULL,
    setup_seconds INTEGER NOT NULL,
    setup_scope TEXT NOT NULL,
    start_utc TEXT NOT NULL,
    end_utc TEXT NOT NULL,
    g_nats REAL,
    g_status TEXT NOT NULL DEFAULT '{UNKNOWN}',
    g_dim INTEGER NOT NULL DEFAULT 2,
    u_value REAL,
    ranking_mode TEXT NOT NULL DEFAULT '{INFORMATION_NEEDED}',
    feasibility_status TEXT NOT NULL DEFAULT '{UNKNOWN}',
    quality TEXT NOT NULL DEFAULT '{{}}',
    cost TEXT NOT NULL DEFAULT '{{}}',
    components TEXT NOT NULL DEFAULT '{{}}',
    assumptions TEXT NOT NULL DEFAULT '[]',
    evidence TEXT NOT NULL DEFAULT '[]',
    expires_at TEXT,
    status TEXT NOT NULL DEFAULT '{ACTIVE}',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS ai_explanations (
    id TEXT PRIMARY KEY,
    workspace_id TEXT NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    entity_type TEXT NOT NULL,
    entity_id TEXT NOT NULL,
    model TEXT NOT NULL,
    endpoint_host TEXT NOT NULL,
    prompt_version TEXT NOT NULL,
    input_hash TEXT NOT NULL,
    output_json TEXT,
    usage_json TEXT,
    status TEXT NOT NULL,
    error TEXT,
    latency_ms INTEGER,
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
    diff TEXT NOT NULL DEFAULT '{{}}',
    validation TEXT NOT NULL DEFAULT '{{}}',
    status TEXT NOT NULL DEFAULT '{READY}',
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS schedule_versions (
    id TEXT PRIMARY KEY,
    workspace_id TEXT NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    base_version_id TEXT,
    status TEXT NOT NULL DEFAULT '{PUBLISHED}',
    actor TEXT NOT NULL,
    idempotency_key TEXT,
    items TEXT NOT NULL DEFAULT '[]',
    validation TEXT NOT NULL DEFAULT '{{}}',
    diff TEXT NOT NULL DEFAULT '{{}}',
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
CREATE INDEX IF NOT EXISTS idx_ai_explanations_key
ON ai_explanations(workspace_id, entity_type, entity_id, prompt_version, input_hash, created_at);
CREATE INDEX IF NOT EXISTS idx_notifications_workspace ON notifications(workspace_id, id);
CREATE INDEX IF NOT EXISTS idx_schedule_workspace ON schedule_versions(workspace_id, created_at);
"""


def connect(path: Path | str) -> sqlite3.Connection | PostgresConnection:
    if isinstance(path, str) and path.startswith(("postgresql://", "postgres://")):
        return PostgresConnection(path)
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(str(target), timeout=30)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    connection.execute("PRAGMA journal_mode = WAL")
    return connection


def init_db(path: Path | str) -> None:
    with session(path) as connection:
        if isinstance(connection, PostgresConnection):
            with write_transaction(connection):
                for statement in schema_statements(SCHEMA):
                    connection.execute(statement)
                _set_schema_version(connection)
            return
        connection.executescript(SCHEMA)
        connection.execute("BEGIN IMMEDIATE")
        columns = {row["name"] for row in connection.execute("PRAGMA table_info(users)")}
        for flag in ("must_change_password", "awaiting_assignment"):
            if flag not in columns:
                connection.execute(f"ALTER TABLE users ADD COLUMN {flag} INTEGER NOT NULL DEFAULT 0")
        proposal_columns = {row["name"] for row in connection.execute("PRAGMA table_info(proposals)")}
        # 早期方案只记录积分时段。沿用 v0.4.12 首次引入准备字段时的迁移口径。
        if "setup_seconds" not in proposal_columns:
            connection.execute("ALTER TABLE proposals ADD COLUMN setup_seconds INTEGER NOT NULL DEFAULT 0")
        if "setup_scope" not in proposal_columns:
            connection.execute("ALTER TABLE proposals ADD COLUMN setup_scope TEXT NOT NULL DEFAULT 'window'")
        if "target_orbit_version" not in proposal_columns:
            connection.execute("ALTER TABLE proposals ADD COLUMN target_orbit_version TEXT")
        if "target_snapshot_id" not in proposal_columns:
            connection.execute("ALTER TABLE proposals ADD COLUMN target_snapshot_id INTEGER")
        if "target_input_hash" not in proposal_columns:
            connection.execute("ALTER TABLE proposals ADD COLUMN target_input_hash TEXT")
        if "record_id" not in proposal_columns:
            connection.execute("ALTER TABLE proposals ADD COLUMN record_id TEXT")
        selection_columns = {row["name"] for row in connection.execute("PRAGMA table_info(survey_target_selections)")}
        if "selected" not in selection_columns:
            connection.execute("ALTER TABLE survey_target_selections ADD COLUMN selected INTEGER NOT NULL DEFAULT 1 "
                               "CHECK(selected IN (0, 1))")
        _set_schema_version(connection)


def _set_schema_version(connection: sqlite3.Connection | PostgresConnection) -> None:
    connection.execute(
        "INSERT INTO meta(key, value) VALUES('schema_version', '13') "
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


def workspace_member_role(connection: sqlite3.Connection, workspace_id: str, user_id: str) -> str | None:
    row = connection.execute(
        "SELECT role FROM workspace_members WHERE workspace_id = ? AND user_id = ?", (workspace_id, user_id),
    ).fetchone()
    return None if row is None else row["role"]


def add_workspace_member(
    connection: sqlite3.Connection, workspace_id: str, user_id: str, *, role: str
) -> bool:
    if role not in {"owner", "member"}:
        raise ValueError("工作区角色需要是 owner 或 member")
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
) -> None:
    now = utcnow_iso()
    connection.execute(
        "INSERT INTO workspaces(id, name, simulation, created_at) VALUES(?, ?, ?, ?) "
        "ON CONFLICT(id) DO UPDATE SET name = excluded.name, simulation = excluded.simulation",
        (workspace_id, name, 1 if simulation else 0, now),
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
    """输入工作区ID，返回当前数据库中该工作区记录的字典

    Args:
        connection: 数据库
        workspace_id: 工作区ID
    Returns:
        workspaces 是数据库中的一个表，workspaces 表的每行都是一个工作区，第一列是工作区 ID，结构如下:
        -------------------------------------------------------------------------
        |id         | name             | simulation | created at                |
        |ws-station | 演示观测站（合成） | 1          | 2026-11-20T02:58:28+00:00 |
        |...        | ...              | ...        | ...                       |
        -------------------------------------------------------------------------
        返回的字典为
        {
            "id": "ws-station",
            "name": "演示观测站（合成）",
            "simulation": 1,
            "created_at": "2026-11-20T02:58:28+00:00",
        }
        如果输入的 workspace_id 在 id 列中不存在，则返回 None
    """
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
    validate_equipment(profile)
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


class EquipmentProfileReadError(EquipmentProfileError):
    """存储中的档案无法作为设备配置打开。"""


def _decode_profile(payload: str) -> dict[str, Any]:
    try:
        profile = json.loads(payload)
    except json.JSONDecodeError as exc:
        raise EquipmentProfileReadError("已保存的设备配置不是有效的 JSON") from exc
    if not isinstance(profile, dict):
        raise EquipmentProfileReadError("已保存的设备配置需要是一个对象")
    identity = profile.get("identity")
    if not isinstance(identity, dict) or any(
        not isinstance(identity.get(key), str) or not identity[key] for key in ("id", "version")
    ):
        raise EquipmentProfileReadError("已保存的设备配置缺少有效身份（identity.id、identity.version）")
    return profile


def latest_profile_for_edit(connection: sqlite3.Connection, workspace_id: str) -> dict[str, Any] | None:
    """
    从 connection 数据库的 equipment_profiles 表中读取 ID 为 workspace_id 的工作区的最新设备配置
    由于不做校验，因此允许缺少字段
    """
    row = connection.execute(
        "SELECT * FROM equipment_profiles WHERE workspace_id = ? ORDER BY created_at DESC, rowid DESC LIMIT 1",
        (workspace_id,),
    ).fetchone()
    if row is None:
        return None
    profile = _decode_profile(row["payload"])
    for section, label in (("station", "站址配置"), ("radar", "雷达配置"), ("constraints", "观测约束")):
        if section in profile and not isinstance(profile[section], dict):
            raise EquipmentProfileReadError(f"已保存的{label}（{section}）需要是一个对象")
    return profile


def latest_profile(connection: sqlite3.Connection, workspace_id: str) -> dict[str, Any] | None:
    """比 latest_profile_for_edit() 多一步校验"""
    profile = latest_profile_for_edit(connection, workspace_id)
    if profile is not None:
        validate_equipment(profile)
    return profile


def get_profile_version(connection: sqlite3.Connection, workspace_id: str,
                        profile_id: str, version: str) -> dict[str, Any] | None:
    row = connection.execute(
        "SELECT payload FROM equipment_profiles WHERE workspace_id=? AND id=? AND version=?",
        (workspace_id, profile_id, version),
    ).fetchone()
    if row is None:
        return None
    profile = _decode_profile(row["payload"])
    validate_equipment(profile)
    return profile


def list_profiles(connection: sqlite3.Connection, workspace_id: str) -> list[dict[str, Any]]:
    rows = connection.execute(
        "SELECT * FROM equipment_profiles WHERE workspace_id = ? ORDER BY created_at DESC, rowid DESC",
        (workspace_id,),
    ).fetchall()
    profiles = [_decode_profile(row["payload"]) for row in rows]
    for profile in profiles:
        validate_equipment(profile)
    return profiles


def upsert_target(connection: sqlite3.Connection, target: dict[str, Any]) -> None:
    """写入目标。独立生成的目标可省略 source_snapshot_id，库中存为 NULL。"""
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
            "" if target["name"] is None else target["name"],
            json_dumps(target["aliases"]),
            target["object_type"],
            target["orbit_version"],
            json_dumps(target["elements"]),
            json_dumps(target["physical"]),
            json_dumps(target["covariance"]),
            target["covariance_status"],
            target["source"],
            target.get("source_snapshot_id"),
            1 if target["is_synthetic"] else 0,
            now,
            now,
        ),
    )


def _target_from_row(row: sqlite3.Row) -> dict[str, Any]:
    data = dict(row)
    if not data["name"]:
        data["name"] = None
    for key, expected in (("aliases", list), ("elements", dict), ("physical", dict), ("covariance", dict)):
        data[key] = _stored_json(data, "目标", key, expected)
    data["is_synthetic"] = bool(data["is_synthetic"])
    return data


def get_target(connection: sqlite3.Connection, target_id: str) -> dict[str, Any] | None:
    row = connection.execute("SELECT * FROM targets WHERE id = ?", (target_id,)).fetchone()
    if not row:
        return None
    return _target_from_row(row)


def list_targets(connection: sqlite3.Connection, limit: int | None = None, *,
                 target_source: str | None = None) -> list[dict[str, Any]]:
    sql = "SELECT * FROM targets"
    parameters: list[int] = []
    if target_source is not None:
        sql += " WHERE is_synthetic = ?"
        parameters.append(int(target_source == "demo"))
    sql += " ORDER BY canonical_id"
    if limit is not None:
        sql += " LIMIT ?"
        parameters.append(limit)
    rows = connection.execute(sql, parameters)
    return [_target_from_row(row) for row in rows]


def survey_target_selections(connection: sqlite3.Connection, workspace_id: str) -> dict[str, bool]:
    return {row["target_id"]: bool(row["selected"]) for row in connection.execute(
        "SELECT target_id, selected FROM survey_target_selections WHERE workspace_id=?", (workspace_id,)
    )}


def set_survey_target_selection(connection: sqlite3.Connection, workspace_id: str, target_id: str,
                                *, selected: bool) -> bool:
    changed = connection.execute(
        "INSERT INTO survey_target_selections(workspace_id, target_id, selected) VALUES(?, ?, ?) "
        "ON CONFLICT(workspace_id, target_id) DO UPDATE SET selected=excluded.selected "
        "WHERE survey_target_selections.selected <> excluded.selected", (workspace_id, target_id, int(selected)),
    )
    return changed.rowcount > 0


def insert_snapshot(
    connection: sqlite3.Connection,
    *,
    workspace_id: str,
    source: str,
    url: str,
    fetched_at: str,
    http_status: int,
    sha256: str,
    payload_json: str,
    license_text: str = "",
    notes: str = "",
) -> int:
    cursor = connection.execute(
        "INSERT INTO source_snapshots(workspace_id, source, url, fetched_at, http_status, sha256, "
        "license, payload, notes) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?) RETURNING id",
        (workspace_id, source, url, fetched_at, http_status, sha256, license_text, payload_json, notes),
    )
    return int(cursor.fetchone()[0])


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
            event.get("ranking_mode", INFORMATION_NEEDED),
            event.get("g_status", UNKNOWN),
            event.get("feasibility_status", UNKNOWN),
            event.get("status", ACTIVE),
            json_dumps(event.get("payload", {})),
            utcnow_iso(),
        ),
    )


def require_canonical_event_keys(connection: sqlite3.Connection, workspace_id: str) -> None:
    """确认工作区内所有事件的去重键都符合规范，否则抛出 ValueError。

    规范为 JSON 数组 [来源, 编号, 事件版本]，三个元素类型依次为文本、文本、整数，且第三个元素等于 event_version
    无返回值，发现问题直接报错
    """
    if isinstance(connection, PostgresConnection):
        for row in connection.execute(
            "SELECT id, dedupe_key, event_version FROM events WHERE workspace_id=?", (workspace_id,),
        ):
            key = json_loads(row["dedupe_key"], None)
            if (not isinstance(key, list) or len(key) != 3 or not all(isinstance(value, str) for value in key[:2])
                    or type(key[2]) is not int or key[2] != row["event_version"]):
                raise _invalid_event_key(row)
        return
    row = connection.execute(
        "SELECT id, dedupe_key, event_version FROM events WHERE workspace_id = ? "
        "AND CASE WHEN json_valid(dedupe_key) AND typeof(event_version) = 'integer' THEN "
        "NOT (json_type(dedupe_key) = 'array' AND json_array_length(dedupe_key) = 3 "
        "AND json_type(dedupe_key, '$[0]') = 'text' AND json_type(dedupe_key, '$[1]') = 'text' "
        "AND json_type(dedupe_key, '$[2]') = 'integer' AND json_extract(dedupe_key, '$[2]') = event_version) "
        "ELSE 1 END LIMIT 1",
        (workspace_id,),
    ).fetchone()
    if row is not None:
        if type(row["event_version"]) is not int:
            raise ValueError(f"事件 {row['id']} 的去重键 {row['dedupe_key']!r} 使用了非整数版本 "
                             f"{row['event_version']!r}")
        raise _invalid_event_key(row)


def _invalid_event_key(row) -> ValueError:
    return ValueError(f"事件 {row['id']} 的去重键 {row['dedupe_key']!r} 格式无效，"
                      f"需要使用 [来源, 编号, {row['event_version']}]，请重建旧业务数据")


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
    return _event_row(row) if row is not None else None


def _event_row(row: sqlite3.Row) -> dict[str, Any]:
    data = dict(row)
    data["payload"] = _stored_json(data, "事件", "payload", dict)
    return data


def list_events(connection: sqlite3.Connection, workspace_id: str, limit: int = 50) -> list[dict[str, Any]]:
    rows = connection.execute(
        "SELECT * FROM events WHERE workspace_id = ? ORDER BY fetched_at DESC LIMIT ?",
        (workspace_id, limit),
    ).fetchall()
    return [_event_row(row) for row in rows]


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
            json_dumps(catalog["coverage"]),
            json_dumps(catalog["opportunities"]),
            catalog.get("change_reason", ""),
            catalog.get("status", PUBLISHED),
        ),
    )


class StoredRecordError(ValueError):
    """业务记录不符合当前存储契约。"""


class LegacyCatalogError(StoredRecordError):
    """目录缺少全量窗口或目标版本来源。"""


def _stored_json(data: dict[str, Any], record: str, field: str, expected: type) -> Any:
    try:
        value = json.loads(data[field])
    except json.JSONDecodeError as exc:
        raise StoredRecordError(f"{record} {data['id']} 的 {field} 包含无效 JSON") from exc
    if not isinstance(value, expected):
        shape = "对象" if expected is dict else "列表"
        raise StoredRecordError(f"{record} {data['id']} 的 {field} 需要 JSON {shape}")
    return value


def _catalog_opportunities(data: dict[str, Any]) -> list[dict[str, Any]]:
    opportunities = _stored_json(data, "目录", "opportunities", list)
    for index, item in enumerate(opportunities, start=1):
        if not isinstance(item, dict) or any(not isinstance(item.get(key), str)
                                              for key in ("target_id", "method", "start_utc", "end_utc")):
            raise StoredRecordError(f"目录 {data['id']} 的 opportunities 第 {index} 项需要目标 ID、观测方式和起止时间")
        if not isinstance(item.get("quality"), dict):
            raise StoredRecordError(f"目录 {data['id']} 的 opportunities 第 {index} 项的 quality 需要对象")
    return opportunities


def _catalog_coverage(data: dict[str, Any]) -> dict[str, Any]:
    coverage = _stored_json(data, "目录", "coverage", dict)
    if "failures" in coverage:
        failures = coverage["failures"]
        if not isinstance(failures, list) or any(not isinstance(item, dict) for item in failures):
            raise StoredRecordError(f"目录 {data['id']} 的 coverage.failures 需要对象列表")
    if "target_revisions" in coverage and not isinstance(coverage["target_revisions"], dict):
        raise StoredRecordError(f"目录 {data['id']} 的 coverage.target_revisions 需要对象")
    if coverage.get("full_windows") is not True or "target_revisions" not in coverage:
        raise LegacyCatalogError(f"目录 {data['id']}：该目录为旧格式，请重新生成年度目录")
    return coverage


def catalog_refresh_parent(connection: sqlite3.Connection, workspace_id: str) -> dict[str, Any] | None:
    row = connection.execute(
        "SELECT id, coverage, opportunities FROM catalog_versions WHERE workspace_id = ? "
        "ORDER BY generated_at DESC, rowid DESC LIMIT 1", (workspace_id,),
    ).fetchone()
    if row is None:
        return None
    data = dict(row)
    opportunities = _catalog_opportunities(data)
    try:
        _catalog_coverage(data)
    except LegacyCatalogError:
        return None
    return {"id": data["id"], "opportunities": opportunities}


def _catalog_row(row: sqlite3.Row) -> dict[str, Any]:
    data = dict(row)
    data["opportunities"] = _catalog_opportunities(data)
    coverage = _catalog_coverage(data)
    if data["parent_id"] is not None:
        counts = coverage.get("diff_counts")
        if not isinstance(counts, dict) or any(type(counts.get(key)) is not int for key in ("added", "removed", "changed")):
            raise StoredRecordError(f"目录 {data['id']}：coverage.diff_counts 缺失或无效")
    data["coverage"] = coverage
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


def catalog_source(catalog: dict[str, Any]) -> str | None:
    coverage = catalog["coverage"]
    if "target_source" in coverage:
        return coverage["target_source"]
    windows = catalog["opportunities"]
    if windows and all(window.get("is_synthetic") is True for window in windows):
        return "demo"
    return None


def latest_catalog_for_source(connection: sqlite3.Connection, workspace_id: str, source: str) -> dict[str, Any] | None:
    stored_source = ("CASE WHEN coverage IS JSON OBJECT THEN coverage::json ->> 'target_source' END"
                     if isinstance(connection, PostgresConnection)
                     else "CASE WHEN json_valid(coverage) THEN json_extract(coverage, '$.target_source') END")
    rows = connection.execute(
        f"SELECT * FROM catalog_versions WHERE workspace_id=? AND ({stored_source}=? "
        f"OR (?='demo' AND {stored_source} IS NULL)) ORDER BY generated_at DESC, rowid DESC",
        (workspace_id, source, source),
    )
    for row in rows:
        catalog = _catalog_row(row)
        if catalog_source(catalog) == source:
            return catalog
    return None


def latest_real_catalog(connection: sqlite3.Connection, workspace_id: str,
                        profile: dict[str, Any]) -> dict[str, Any] | None:
    stored_source = ("(coverage::json ->> 'target_source')" if isinstance(connection, PostgresConnection)
                     else "json_extract(coverage, '$.target_source')")
    row = connection.execute(
        "SELECT * FROM catalog_versions WHERE workspace_id=? AND equipment_profile_id=? AND profile_version=? "
        f"AND {stored_source}='real' ORDER BY generated_at DESC, rowid DESC LIMIT 1",
        (workspace_id, profile["identity"]["id"], profile["identity"]["version"]),
    ).fetchone()
    return _catalog_row(row) if row is not None else None


def list_catalogs(connection: sqlite3.Connection, workspace_id: str, limit: int = 20) -> list[dict[str, Any]]:
    rows = connection.execute(
        "SELECT id, generated_at, target_count, opportunity_count FROM catalog_versions "
        "WHERE workspace_id = ? ORDER BY generated_at DESC, rowid DESC LIMIT ?",
        (workspace_id, limit),
    ).fetchall()
    return [dict(row) for row in rows]


def insert_proposals(connection: sqlite3.Connection, proposals: list[dict[str, Any]]) -> None:
    for proposal in proposals:
        connection.execute(
            "INSERT INTO proposals(id, workspace_id, catalog_version_id, event_id, target_id, "
            "target_orbit_version, target_snapshot_id, target_input_hash, record_id, opportunity_id, version, "
            "method, duration_s, setup_seconds, setup_scope, start_utc, end_utc, g_nats, g_status, g_dim, u_value, "
            "ranking_mode, feasibility_status, quality, cost, components, assumptions, evidence, expires_at, "
            "status, created_at) "
            "VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(id) DO UPDATE SET status = excluded.status, g_nats = excluded.g_nats, "
            "g_status = excluded.g_status, u_value = excluded.u_value, ranking_mode = excluded.ranking_mode, "
            "feasibility_status = excluded.feasibility_status, quality = excluded.quality, "
            "cost = excluded.cost, components = excluded.components, assumptions = excluded.assumptions, "
            "evidence = excluded.evidence, expires_at = excluded.expires_at, "
            "setup_seconds = excluded.setup_seconds, setup_scope = excluded.setup_scope, "
            "target_orbit_version = excluded.target_orbit_version, "
            "target_snapshot_id = excluded.target_snapshot_id, "
            "target_input_hash = excluded.target_input_hash",
            (
                proposal["id"],
                proposal["workspace_id"],
                proposal["catalog_version_id"],
                proposal["event_id"],
                proposal["target_id"],
                proposal.get("target_orbit_version"),
                proposal.get("target_snapshot_id"),
                proposal.get("target_input_hash"),
                proposal.get("record_id"),
                proposal["opportunity_id"],
                proposal["version"],
                proposal["method"],
                proposal["duration_s"],
                proposal["setup_seconds"],
                proposal["setup_scope"],
                proposal["start_utc"],
                proposal["end_utc"],
                proposal["g_nats"],
                proposal["g_status"],
                proposal["g_dim"],
                proposal["u_value"],
                proposal["ranking_mode"],
                proposal["feasibility_status"],
                json_dumps(proposal["quality"]),
                json_dumps(proposal["cost"]),
                json_dumps(proposal["components"]),
                json_dumps(proposal["assumptions"]),
                json_dumps(proposal["evidence"]),
                proposal["expires_at"],
                proposal["status"],
                utcnow_iso(),
            ),
        )


def _proposal_row(row: sqlite3.Row) -> dict[str, Any]:
    data = dict(row)
    invalid = invalid_setup_field(data)
    if invalid is not None:
        raise StoredRecordError(f"方案 {data['id']} 的 {invalid} 缺失或无效")
    for key, expected in (("quality", dict), ("cost", dict), ("components", dict), ("assumptions", list), ("evidence", list)):
        data[key] = _stored_json(data, "方案", key, expected)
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
    *,
    target_id: str | None = None,
    observing_day: date | None = None,
) -> list[dict[str, Any]]:
    sql = "SELECT * FROM proposals WHERE workspace_id = ?"
    params: list[Any] = [workspace_id]
    if catalog_version_id:
        sql += " AND catalog_version_id = ?"
        params.append(catalog_version_id)
    if event_id:
        sql += " AND event_id = ?"
        params.append(event_id)
    if target_id:
        sql += " AND target_id = ?"
        params.append(target_id)
    if observing_day is not None:
        sql += " AND start_utc >= ? AND start_utc < ?"
        params.extend((observing_day.isoformat(), (observing_day + timedelta(days=1)).isoformat()))
    sql += " ORDER BY COALESCE(u_value, -1) DESC, target_id, duration_s"
    if limit:
        sql += " LIMIT ?"
        params.append(limit)
    rows = connection.execute(sql, params).fetchall()
    return [_proposal_row(row) for row in rows]


EXPLANATION_READY = "ready"
EXPLANATION_FAILED = "failed"
EXPLANATION_FIELDS = ("summary", "fills", "uncertainties", "tradeoffs", "boundary")


def save_explanation(
    connection: sqlite3.Connection,
    *,
    workspace_id: str,
    entity_type: str,
    entity_id: str,
    model: str,
    endpoint_host: str,
    prompt_version: str,
    input_hash: str,
    status: str,
    output: dict[str, Any] | None,
    usage: dict[str, Any] | None,
    error: str,
    latency_ms: int,
) -> dict[str, Any]:
    """写入一条解释记录，返回读取后的记录。

    ready 必须同时带输出与用量，failed 必须带错误原因且不带输出；两种状态不
    允许混用，也不靠补默认值绕过。本函数不提交事务，由调用方的 session 统一处理。
    """
    if status == EXPLANATION_READY:
        if not isinstance(output, dict) or not isinstance(usage, dict) or error:
            raise ValueError("ready 解释需要输出与用量，且错误为空")
    elif status == EXPLANATION_FAILED:
        if not error or output is not None or usage is not None:
            raise ValueError("failed 解释需要错误原因，且输出与用量为空")
    else:
        raise ValueError(f"未知解释状态 {status!r}")
    created_at = utcnow_iso()
    record_id = stable_id(
        "expl", workspace_id, entity_type, entity_id, input_hash, status,
        created_at, secrets.token_hex(8),
    )
    connection.execute(
        "INSERT INTO ai_explanations(id, workspace_id, entity_type, entity_id, model, endpoint_host, "
        "prompt_version, input_hash, output_json, usage_json, status, error, latency_ms, created_at) "
        "VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            record_id,
            workspace_id,
            entity_type,
            entity_id,
            model,
            endpoint_host,
            prompt_version,
            input_hash,
            json_dumps(output) if output is not None else None,
            json_dumps(usage) if usage is not None else None,
            status,
            error,
            latency_ms,
            created_at,
        ),
    )
    row = connection.execute("SELECT * FROM ai_explanations WHERE id = ?", (record_id,)).fetchone()
    return _explanation_row(row)


def _explanation_row(row: sqlite3.Row) -> dict[str, Any]:
    data = dict(row)
    status = data["status"]
    if status == EXPLANATION_READY:
        if data["output_json"] is None or data["usage_json"] is None:
            raise StoredRecordError(f"解释 {data['id']} 的 ready 记录缺少 output_json 或 usage_json")
        data["output_json"] = _stored_json(data, "解释", "output_json", dict)
        data["usage_json"] = _stored_json(data, "解释", "usage_json", dict)
        invalid = [field for field in EXPLANATION_FIELDS
                   if not isinstance(data["output_json"].get(field), str)]
        if invalid:
            raise StoredRecordError(f"解释 {data['id']} 的输出缺少字段或类型错误：{'、'.join(invalid)}")
        if data["error"]:
            raise StoredRecordError(f"解释 {data['id']} 的 ready 记录不应带 error")
    elif status == EXPLANATION_FAILED:
        if not data["error"]:
            raise StoredRecordError(f"解释 {data['id']} 的 failed 记录缺少 error")
        if data["output_json"] is not None or data["usage_json"] is not None:
            raise StoredRecordError(f"解释 {data['id']} 的 failed 记录不应带 output_json 或 usage_json")
    else:
        raise StoredRecordError(f"解释 {data['id']} 的状态 {status!r} 无效")
    return data


def explanation_for_key(
    connection: sqlite3.Connection,
    workspace_id: str,
    entity_type: str,
    entity_id: str,
    prompt_version: str,
    input_hash: str,
) -> dict[str, Any]:
    """读取当前缓存键下最近一次成功与最近一次尝试。

    返回 ``{"success": ..., "attempt": ...}``，两者各自可能为 None。attempt 是
    页面判断「本次失败」的唯一来源；success 用于失败后继续展示上次解释。
    """
    rows = connection.execute(
        "SELECT * FROM ai_explanations WHERE workspace_id = ? AND entity_type = ? AND entity_id = ? "
        "AND prompt_version = ? AND input_hash = ? ORDER BY created_at DESC, rowid DESC",
        (workspace_id, entity_type, entity_id, prompt_version, input_hash),
    ).fetchall()
    parsed = [_explanation_row(row) for row in rows]
    success = next((item for item in parsed if item["status"] == EXPLANATION_READY), None)
    return {"success": success, "attempt": parsed[0] if parsed else None}


def latest_explanation(
    connection: sqlite3.Connection,
    workspace_id: str,
    entity_type: str,
    entity_id: str,
) -> dict[str, Any] | None:
    """返回任意缓存键下最近一次 ready 解释，供页面判断历史解释。"""
    row = connection.execute(
        "SELECT * FROM ai_explanations WHERE workspace_id = ? AND entity_type = ? AND entity_id = ? "
        "AND status = ? ORDER BY created_at DESC, rowid DESC LIMIT 1",
        (workspace_id, entity_type, entity_id, EXPLANATION_READY),
    ).fetchone()
    return _explanation_row(row) if row is not None else None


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
        "VALUES(?, ?, ?, ?, ?, ?, ?, ?) RETURNING id",
        (workspace_id, event_id, proposal_id, type, dedupe_key, title, body, utcnow_iso()),
    )
    return int(cursor.fetchone()[0])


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


def notification_cursor(connection: sqlite3.Connection, workspace_id: str) -> int:
    row = connection.execute(
        "SELECT MAX(id) AS cursor FROM notifications WHERE workspace_id = ?", (workspace_id,),
    ).fetchone()
    return row["cursor"] if row["cursor"] is not None else 0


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
            # An empty base has no version ID. The preview column is NOT NULL.
            "" if preview["base_version_id"] is None else preview["base_version_id"],
            preview["proposal_id"],
            json_dumps(preview.get("diff", {})),
            json_dumps(preview.get("validation", {})),
            preview.get("status", READY),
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
    if data["base_version_id"] == "":
        data["base_version_id"] = None
    try:
        data["diff"] = _read_schedule_diff(data, "预览")
    except ScheduleItemsError as exc:
        data["diff"] = None
        data["diff_error"] = str(exc)
    data["validation"] = _schedule_json(data, "预览", "validation", dict)
    return data


def insert_schedule_version(connection: sqlite3.Connection, version: dict[str, Any]) -> None:
    connection.execute(
        "INSERT INTO schedule_versions(id, workspace_id, base_version_id, status, actor, idempotency_key, "
        "items, validation, diff, created_at) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            version["id"],
            version["workspace_id"],
            version.get("base_version_id"),
            version.get("status", PUBLISHED),
            version["actor"],
            version.get("idempotency_key"),
            json_dumps(version["items"]),
            json_dumps(version["validation"]),
            json_dumps(version["diff"]),
            version["created_at"],
        ),
    )


def invalid_setup_field(item: dict[str, Any]) -> str | None:
    seconds = item.get("setup_seconds")
    if type(seconds) is not int or seconds < 0:
        return "setup_seconds"
    if item.get("setup_scope") not in ("pre", "window"):
        return "setup_scope"
    return None


class ScheduleItemsError(StoredRecordError):
    """已保存的日程记录不满足读取契约。"""


def _schedule_json(data: dict[str, Any], record: str, key: str, expected: type) -> Any:
    try:
        return _stored_json(data, record, key, expected)
    except StoredRecordError as exc:
        raise ScheduleItemsError(str(exc)) from exc


def _check_schedule_item(item: Any, location: str) -> None:
    if not isinstance(item, dict):
        raise ScheduleItemsError(f"{location}需要任务对象")
    if item.get("kind") not in SCHEDULE_ITEM_KINDS:
        raise ScheduleItemsError(f"{location}的 kind 缺失或无效")
    for key in ("id", "start_utc", "end_utc"):
        if not isinstance(item.get(key), str) or not item[key].strip():
            raise ScheduleItemsError(f"{location}的 {key} 需要非空文本")
    if item["kind"] == KIND_PROPOSAL:
        invalid = invalid_setup_field(item)
        if invalid is not None:
            raise ScheduleItemsError(f"{location}的任务 {item['id']} 的 {invalid} 缺失或无效")


def _read_schedule_diff(data: dict[str, Any], record: str) -> dict[str, Any]:
    diff = _schedule_json(data, record, "diff", dict)
    location = f"{record} {data['id']} 的 diff"
    for key in ("added", "removed", "unschedulable"):
        if not isinstance(diff.get(key), list):
            raise ScheduleItemsError(f"{location}.{key} 需要列表")
    for index, item in enumerate(diff["added"], start=1):
        _check_schedule_item(item, f"{location}.added 第 {index} 项")
    for index, entry in enumerate(diff["removed"], start=1):
        item = entry.get("item") if isinstance(entry, dict) else None
        _check_schedule_item(item, f"{location}.removed 第 {index} 项")
    if any(not isinstance(entry, dict) for entry in diff["unschedulable"]):
        raise ScheduleItemsError(f"{location}.unschedulable 需要对象列表")
    return diff


def _schedule_row(row: sqlite3.Row) -> dict[str, Any]:
    data = dict(row)
    items = _schedule_json(data, "日程", "items", list)
    for index, item in enumerate(items, start=1):
        _check_schedule_item(item, f"日程 {data['id']} 的第 {index} 项")
    data["items"] = items
    data["validation"] = _schedule_json(data, "日程", "validation", dict)
    data["diff"] = _read_schedule_diff(data, "日程")
    return data


def get_schedule(connection: sqlite3.Connection, workspace_id: str, version_id: str) -> dict[str, Any] | None:
    row = connection.execute(
        "SELECT * FROM schedule_versions WHERE workspace_id = ? AND id = ?",
        (workspace_id, version_id),
    ).fetchone()
    return _schedule_row(row) if row else None


def latest_schedule(connection: sqlite3.Connection, workspace_id: str) -> dict[str, Any] | None:
    row = connection.execute(
        f"SELECT * FROM schedule_versions WHERE workspace_id = ? AND status = '{PUBLISHED}' "
        "ORDER BY created_at DESC, rowid DESC LIMIT 1",
        (workspace_id,),
    ).fetchone()
    return _schedule_row(row) if row else None


def list_schedule_history(connection: sqlite3.Connection, workspace_id: str, limit: int = 20) -> list[dict[str, Any]]:
    rows = connection.execute(
        "SELECT id, status, actor, created_at FROM schedule_versions WHERE workspace_id = ? "
        "ORDER BY created_at DESC, rowid DESC LIMIT ?",
        (workspace_id, limit),
    )
    return [dict(row) for row in rows]


def find_schedule_by_idempotency(
    connection: sqlite3.Connection, workspace_id: str, key: str
) -> dict[str, Any] | None:
    row = connection.execute(
        "SELECT * FROM schedule_versions WHERE workspace_id = ? AND idempotency_key = ?",
        (workspace_id, key),
    ).fetchone()
    return _schedule_row(row) if row else None


def update_proposal_status(
    connection: sqlite3.Connection, workspace_id: str, proposal_ids: list[str], status: str
) -> None:
    connection.executemany(
        "UPDATE proposals SET status = ? WHERE workspace_id = ? AND id = ?",
        [(status, workspace_id, proposal_id) for proposal_id in proposal_ids],
    )


def update_preview_status(
    connection: sqlite3.Connection, workspace_id: str, preview_id: str, status: str
) -> None:
    connection.execute(
        "UPDATE previews SET status = ? WHERE workspace_id = ? AND id = ?",
        (status, workspace_id, preview_id),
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

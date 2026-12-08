from __future__ import annotations

import secrets
import sqlite3
from contextlib import closing, contextmanager
from dataclasses import replace
from typing import Any

from beamplanner.auth import create_user, get_user_by_username
from beamplanner.config import Settings, load_equipment, load_settings, project_path
from beamplanner.storage import (
    add_workspace_member,
    audit,
    create_workspace,
    get_workspace,
    init_db,
    latest_catalog,
    latest_profile,
    latest_schedule,
    save_profile,
    session,
    workspace_member_role,
)

DEFAULT_WORKSPACE_NAME = "演示观测站（合成）"
DEFAULT_DISPLAY_NAME = "演示观测员"

_BUSINESS_TABLES = (
    "schedule_versions",
    "previews",
    "decisions",
    "notifications",
    "ai_explanations",
    "proposals",
    "events",
    "catalog_versions",
    "source_snapshots",
)


def settings_for(db: str, equipment: str | None) -> Settings:
    settings = load_settings()
    db_path = project_path(db)
    if db_path.resolve() == settings.db_path.resolve():
        raise ValueError(f"{db_path} 是产品库；演示脚本只操作独立演示库")
    return replace(
        settings,
        db_path=db_path,
        equipment_path=project_path(equipment) if equipment is not None else settings.equipment_path,
    )


@contextmanager
def open_demo(settings: Settings):
    if settings.db_path.is_file():
        with closing(sqlite3.connect(settings.db_path.resolve().as_uri() + "?mode=ro", uri=True)) as reader:
            tables = {name for (name,) in reader.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            has_library = "meta" in tables and reader.execute(
                "SELECT 1 FROM meta WHERE key='target_library_state'"
            ).fetchone() is not None
            has_real_targets = "targets" in tables and reader.execute(
                "SELECT 1 FROM targets WHERE is_synthetic=0 LIMIT 1"
            ).fetchone() is not None
            if has_library or has_real_targets:
                raise ValueError("此数据库含真实目标，请指定独立的演示库")
    init_db(settings.db_path)
    with session(settings.db_path) as connection:
        yield connection


def prepared_workspace(connection, workspace_id: str, username: str) -> tuple[dict[str, Any], dict[str, Any]]:
    workspace = get_workspace(connection, workspace_id)
    profile = latest_profile(connection, workspace_id)
    if workspace is None or profile is None:
        raise ValueError(f"工作区 {workspace_id} 尚未准备，请先运行 empty 或 full")
    if not workspace["simulation"]:
        raise ValueError(f"工作区 {workspace_id} 不是合成工作区")
    user = get_user_by_username(connection, username)
    if user is None or user["role"] != "member" or workspace_member_role(connection, workspace_id, user["id"]) != "owner":
        raise ValueError(f"账号 {username} 不是工作区 {workspace_id} 的 owner")
    return workspace, profile


def reset_business_data(connection, workspace_id: str, *, keep_audit: bool) -> None:
    for table in _BUSINESS_TABLES:
        connection.execute(f"DELETE FROM {table} WHERE workspace_id = ?", (workspace_id,))
    connection.execute("DELETE FROM targets")
    if not keep_audit:
        connection.execute("DELETE FROM audit_log WHERE workspace_id = ?", (workspace_id,))


def ensure_skeleton(
    connection,
    settings: Settings,
    *,
    workspace_id: str,
    workspace_name: str,
    username: str,
    display_name: str,
    password: str | None,
) -> dict[str, Any]:
    workspace = get_workspace(connection, workspace_id)
    user = get_user_by_username(connection, username)
    if user is not None and user["role"] != "member":
        raise ValueError(f"账号 {username} 不是业务账号")
    if workspace is not None and not workspace["simulation"]:
        raise ValueError(f"工作区 {workspace_id} 不是合成工作区")
    role = None
    if workspace is not None and user is not None:
        role = workspace_member_role(connection, workspace_id, user["id"])
        if role is not None and role != "owner":
            raise ValueError(f"账号 {username} 不是工作区 {workspace_id} 的 owner")

    created_user = False
    created_password = None
    if user is None:
        created_password = password or secrets.token_urlsafe(12)
        try:
            user = create_user(connection, username, created_password, display_name=display_name)
        except ValueError as exc:
            raise ValueError(f"演示账号创建失败：{exc}") from None
        created_user = True

    created_workspace = False
    if workspace is None:
        create_workspace(connection, workspace_id, workspace_name, simulation=True)
        audit(
            connection,
            workspace_id,
            "workspace",
            workspace_id,
            "workspace_created",
            user["id"],
            "演示场景入口创建工作区",
        )
        created_workspace = True
    if role is None:
        add_workspace_member(connection, workspace_id, user["id"], role="owner")

    created_profile = False
    profile = latest_profile(connection, workspace_id)
    if profile is None:
        profile = load_equipment(settings.equipment_path)
        profile["identity"]["id"] = f"eq-{workspace_id}"
        profile["identity"]["version"] = "1"
        save_profile(connection, workspace_id, profile)
        audit(
            connection,
            workspace_id,
            "equipment",
            profile["identity"]["id"],
            "equipment_created",
            user["id"],
            "版本 1",
        )
        created_profile = True

    return {
        "workspace": get_workspace(connection, workspace_id),
        "user": user,
        "profile": profile,
        "created_user": created_user,
        "created_workspace": created_workspace,
        "created_profile": created_profile,
        "password": created_password,
    }


def print_owner(skeleton: dict[str, Any], username: str) -> None:
    if skeleton["created_user"]:
        print(f"owner：{username}（已创建）")
        print(f"临时密码：{skeleton['password']}")
    else:
        print(f"owner：{username}（已存在，未修改密码）")


def print_status(settings: Settings, connection, workspace_id: str) -> None:
    workspace = get_workspace(connection, workspace_id)
    print(f"数据库：{settings.db_path}")
    if workspace is None:
        print(f"工作区：{workspace_id}（不存在）")
        return
    print(f"工作区：{workspace_id}（{workspace['name']}）")
    targets = connection.execute("SELECT count(*) FROM targets").fetchone()[0]
    events = _count(connection, "events", workspace_id)
    notifications = _count(connection, "notifications", workspace_id)
    audit_rows = _count(connection, "audit_log", workspace_id)
    catalog = latest_catalog(connection, workspace_id)
    schedule = latest_schedule(connection, workspace_id)
    print(f"目标：{targets}")
    if catalog is None:
        print("目录：尚未生成")
    else:
        print(
            f"目录：{catalog['id']}（{catalog['target_count']} 目标 / "
            f"{catalog['n_visible']} 可见 / {catalog['opportunity_count']} 机会，"
            f"{catalog['generated_at']}）"
        )
    print(f"事件：{events}")
    if schedule is None:
        print("日程：尚未生成")
    else:
        print(f"日程：{schedule['id']}（{len(schedule['items'])} 项，{schedule['status']}）")
    print(f"通知：{notifications}")
    print(f"审计：{audit_rows}")


def _count(connection, table: str, workspace_id: str) -> int:
    return connection.execute(
        f"SELECT count(*) FROM {table} WHERE workspace_id = ?", (workspace_id,)
    ).fetchone()[0]

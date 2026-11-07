"""平台管理：用户与工作区的最小管理操作。

管理员只看用户、工作区、审计与系统状态；不读取工作区科研业务数据。
"""

from __future__ import annotations

import secrets
import sqlite3
from typing import Any

from beamplanner.auth import (
    create_user,
    get_user,
    get_user_by_username,
    is_platform_admin,
    set_user_status,
)
from beamplanner.storage import (
    add_workspace_member,
    audit,
    create_workspace,
    get_workspace,
    list_all_workspaces,
    list_platform_audit,
    list_users,
)

STATUS_VALUES = {"active", "disabled"}
ROLE_VALUES = {"admin", "member"}


def require_admin(connection: sqlite3.Connection, actor_id: str) -> dict[str, Any]:
    actor = get_user(connection, actor_id)
    if not is_platform_admin(actor):
        raise PermissionError("需要平台管理员权限")
    return actor


def overview(connection: sqlite3.Connection, actor_id: str) -> dict[str, Any]:
    require_admin(connection, actor_id)
    return {
        "users": list_users(connection),
        "workspaces": list_all_workspaces(connection),
        "audit": list_platform_audit(connection),
    }


def create_user_as_admin(
    connection: sqlite3.Connection,
    actor_id: str,
    username: str,
    password: str,
    *,
    display_name: str | None = None,
    role: str = "member",
) -> dict[str, Any]:
    require_admin(connection, actor_id)
    if role not in ROLE_VALUES:
        raise ValueError("角色只能是 admin 或 member")
    user = create_user(connection, username, password, display_name=display_name, role=role)
    audit(connection, None, "user", user["id"], "user_created", actor_id, f'{user["username"]} · {role}')
    return user


def set_user_status_as_admin(
    connection: sqlite3.Connection,
    actor_id: str,
    user_id: str,
    status: str,
) -> dict[str, Any]:
    require_admin(connection, actor_id)
    if status not in STATUS_VALUES:
        raise ValueError("状态只能是 active 或 disabled")
    if user_id == actor_id and status == "disabled":
        raise ValueError("不能禁用当前登录的管理员账号")
    target = get_user(connection, user_id)
    if not target:
        raise ValueError("用户不存在")
    connection.execute("BEGIN IMMEDIATE")
    try:
        set_user_status(connection, user_id, status)
        audit(connection, None, "user", user_id, f"user_{status}", actor_id, target["username"])
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    updated = get_user(connection, user_id)
    if updated is None:
        raise RuntimeError("用户状态更新失败")
    return updated


def create_workspace_as_admin(
    connection: sqlite3.Connection,
    actor_id: str,
    name: str,
    owner_username: str,
) -> dict[str, Any]:
    require_admin(connection, actor_id)
    clean_name = (name or "").strip()
    if not clean_name:
        raise ValueError("请填写工作区名称")
    if len(clean_name) > 60:
        raise ValueError("工作区名称最多 60 个字符")
    owner = get_user_by_username(connection, owner_username)
    if owner is None:
        raise ValueError("owner 用户不存在")
    if owner["id"] == actor_id:
        raise ValueError("管理员不能把自己设为 owner，请指定已有业务用户")
    if owner["status"] != "active":
        raise ValueError("owner 账号已禁用")
    workspace_id = f"ws-{secrets.token_hex(6)}"
    connection.execute("BEGIN IMMEDIATE")
    try:
        create_workspace(
            connection,
            workspace_id,
            clean_name,
            simulation=True,
            user_id=owner["id"],
            role="owner",
        )
        audit(
            connection,
            None,
            "workspace",
            workspace_id,
            "workspace_created",
            actor_id,
            f'{clean_name} · owner {owner["username"]}',
        )
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    workspace = get_workspace(connection, workspace_id)
    if workspace is None:
        raise RuntimeError("工作区创建失败")
    return workspace


def add_member_as_admin(
    connection: sqlite3.Connection,
    actor_id: str,
    workspace_id: str,
    username: str,
    role: str = "member",
) -> None:
    require_admin(connection, actor_id)
    if role not in {"owner", "member"}:
        raise ValueError("工作区角色只能是 owner 或 member")
    user = get_user_by_username(connection, username)
    if user is None:
        raise ValueError("用户不存在")
    if user["id"] == actor_id:
        raise ValueError("管理员默认不加入工作区")
    if not get_workspace(connection, workspace_id):
        raise ValueError("工作区不存在")
    connection.execute("BEGIN IMMEDIATE")
    try:
        add_workspace_member(connection, workspace_id, user["id"], role)
        audit(connection, None, "workspace", workspace_id, "member_added", actor_id, f'{username} · {role}')
        connection.commit()
    except Exception:
        connection.rollback()
        raise
"""平台管理：用户与工作区的最小管理操作。

管理员只看用户、工作区、审计与系统状态；不读取工作区科研业务数据。
"""

from __future__ import annotations

import secrets
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from .ownership import disable_snapshot, sole_owner_workspaces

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
    write_transaction,
)

STATUS_VALUES = {"active", "disabled"}


def require_admin(connection: sqlite3.Connection, actor_id: str) -> dict[str, Any]:
    actor = get_user(connection, actor_id)
    if not is_platform_admin(actor) or actor["status"] != "active" or actor["must_change_password"]:
        raise PermissionError("需要平台管理员权限")
    return actor


@contextmanager
def _admin_write(connection: sqlite3.Connection, actor_id: str) -> Iterator[None]:
    with write_transaction(connection):
        require_admin(connection, actor_id)
        yield


def _workspace_account(connection: sqlite3.Connection, username: str) -> dict[str, Any]:
    account = get_user_by_username(connection, username)
    if not account or account["role"] != "member" or account["status"] != "active":
        raise ValueError("请选择已启用的业务账号")
    return account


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
    with _admin_write(connection, actor_id):
        if role != "member":
            raise ValueError("平台管理页面仅可创建业务账号")
        user = create_user(connection, username, password, display_name=display_name, temporary_password=True)
        audit(connection, None, "user", user["id"], "user_created", actor_id, user["username"])
    return user


def set_user_status_as_admin(
    connection: sqlite3.Connection,
    actor_id: str,
    user_id: str,
    status: str,
    *,
    expected_impact: str | None = None,
) -> dict[str, Any]:
    with _admin_write(connection, actor_id):
        if status not in STATUS_VALUES:
            raise ValueError("无效的账号状态")
        target = get_user(connection, user_id)
        if not target:
            raise ValueError("账号不存在")
        if target["role"] != "member":
            raise ValueError("平台管理页面仅可启用或停用业务账号")
        if target["status"] != status:
            if status == "disabled" and expected_impact is not None:
                affected = sole_owner_workspaces(list_all_workspaces(connection)).get(user_id, [])
                if disable_snapshot(user_id, affected) != expected_impact:
                    raise ValueError("请重新打开该账号的禁用确认，核对当前需要交接的工作区。")
            set_user_status(connection, user_id, status)
            audit(connection, None, "user", user_id, f"user_{status}", actor_id, target["username"])
            target["status"] = status
    return target


def create_workspace_as_admin(
    connection: sqlite3.Connection,
    actor_id: str,
    name: str,
    owner_username: str,
) -> dict[str, Any]:
    with _admin_write(connection, actor_id):
        clean_name = (name or "").strip()
        if not clean_name:
            raise ValueError("请填写工作区名称")
        if len(clean_name) > 60:
            raise ValueError("工作区名称最多 60 个字符")
        owner = _workspace_account(connection, owner_username)
        workspace_id = f"ws-{secrets.token_hex(6)}"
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
            f'{clean_name} · 负责人 {owner["username"]}',
        )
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
    with _admin_write(connection, actor_id):
        if role not in {"owner", "member"}:
            raise ValueError("请选择有效的工作区角色")
        user = _workspace_account(connection, username)
        workspace = get_workspace(connection, workspace_id)
        if not workspace:
            raise ValueError("工作区不存在")
        if add_workspace_member(connection, workspace_id, user["id"], role):
            label = "负责人" if role == "owner" else "成员"
            audit(connection, None, "workspace", workspace_id, "member_added", actor_id,
                  f'{workspace["name"]} · {user["username"]} · {label}')


def _membership(connection: sqlite3.Connection, workspace_id: str, username: str):
    workspace = get_workspace(connection, workspace_id)
    user = get_user_by_username(connection, username)
    if not workspace or not user:
        raise ValueError("工作区或账号不存在")
    membership = connection.execute(
        "SELECT role FROM workspace_members WHERE workspace_id = ? AND user_id = ?", (workspace_id, user["id"]),
    ).fetchone()
    return workspace, user, membership["role"] if membership else None


def _protect_owner(connection: sqlite3.Connection, workspace_id: str, user: dict, current_role: str) -> None:
    if current_role != "owner" or user["status"] != "active" or user["role"] != "member":
        return
    another = connection.execute(
        "SELECT 1 FROM workspace_members m JOIN users u ON u.id = m.user_id "
        "WHERE m.workspace_id = ? AND m.role = 'owner' AND u.role = 'member' AND u.status = 'active' "
        "AND m.user_id != ? LIMIT 1", (workspace_id, user["id"]),
    ).fetchone()
    if not another:
        raise ValueError("请先指定另一位已启用的负责人")


def change_member_role_as_admin(
    connection: sqlite3.Connection, actor_id: str, workspace_id: str, username: str, role: str,
) -> None:
    with _admin_write(connection, actor_id):
        if role not in {"owner", "member"}:
            raise ValueError("请选择有效的工作区角色")
        workspace, user, previous = _membership(connection, workspace_id, username)
        if previous is None:
            raise ValueError("该账号尚未加入此工作区")
        if user["role"] != "member" or user["status"] != "active":
            raise ValueError("只有已启用的业务账号可以变更工作区角色")
        if previous == role:
            return
        _protect_owner(connection, workspace_id, user, previous)
        connection.execute("UPDATE workspace_members SET role = ? WHERE workspace_id = ? AND user_id = ?",
                           (role, workspace_id, user["id"]))
        label = "负责人" if role == "owner" else "成员"
        audit(connection, None, "workspace", workspace_id, "member_role_changed", actor_id,
              f'{workspace["name"]} · {user["username"]} · {label}')


def remove_member_as_admin(
    connection: sqlite3.Connection, actor_id: str, workspace_id: str, username: str,
) -> None:
    with _admin_write(connection, actor_id):
        workspace, user, previous = _membership(connection, workspace_id, username)
        if previous is None:
            return
        _protect_owner(connection, workspace_id, user, previous)
        connection.execute("DELETE FROM workspace_members WHERE workspace_id = ? AND user_id = ?",
                           (workspace_id, user["id"]))
        # Accounts removed from their last station wait for the next assignment.
        connection.execute("UPDATE users SET awaiting_assignment=1 WHERE id=?", (user["id"],))
        audit(connection, None, "workspace", workspace_id, "member_removed", actor_id,
              f'{workspace["name"]} · {user["username"]}')

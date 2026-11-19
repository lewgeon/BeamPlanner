"""首次引导：创建观测站工作区与第一份设备配置。"""

from __future__ import annotations

import secrets
import sqlite3
from copy import deepcopy
from typing import Any, Mapping

from beamplanner_status import ACTIVE
from beamplanner.auth import get_user
from beamplanner.config import EQUIPMENT_SCHEMA_VERSION
from beamplanner.storage import (
    audit,
    add_workspace_member,
    create_workspace,
    get_workspace,
    is_member,
    latest_profile,
    list_workspaces,
    save_profile,
    write_transaction,
)

from .equipment_fields import parse_equipment_form


class WorkspaceAlreadyAssigned(ValueError):
    """The first-run form is stale because the user already has a workspace."""


def _require_observer(connection: sqlite3.Connection, user_id: str) -> None:
    actor = get_user(connection, user_id)
    if not actor or actor["role"] != "member" or actor["status"] != ACTIVE:
        raise PermissionError("需要已启用的业务账号")

DEFAULT_POLICY = {
    "version": "policy-default-v1",
    "weights": {"w_g": 0.5, "w_u": 0.2, "w_t": 0.3, "w_e": 0.0, "w_c": 0.0},
    "refs": {
        "g_ref_nats": 1.0,
        "t_ref_seconds": 3600.0,
        "e_ref_kwh": 1000.0,
        "c_ref_money": 1000.0,
        "policy_note": "首次引导使用默认权重；用电项默认不参与排序",
    },
}
DEFAULT_SURVEY = {
    "annual_start": "2027-01-01T00:00:00+00:00",
    "annual_end": "2028-01-01T00:00:00+00:00",
    "coarse_step_s": 3600,
    "refine_step_s": 60,
    "max_targets": 100,
    "max_proposals": 220,
}


def _policy() -> dict[str, Any]:
    return deepcopy(DEFAULT_POLICY)


def build_profile(form: Mapping[str, str], name: str, workspace_id: str, *, new_station: bool = False) -> dict[str, Any]:
    profile: dict[str, Any] = {
        "schema_version": EQUIPMENT_SCHEMA_VERSION,
        "identity": {
            "id": f"eq-{workspace_id}",
            "version": "1",
            "name": name,
            "is_real_facility": False,
            "upload_allowed": True,
            "provenance": "用户在首次引导中录入；未校验真实台站信息",
            "data_nature": "simulation",
        },
        "station": {"reference": "用户录入；UTC；简化二体几何"},
        "radar": {"power_note": "未填写整机用电假设，能耗按未知处理"},
        "constraints": {
            "setup_scope": "window",
            "switch_seconds": 300,
            "supported_methods": ["range_rate"],
            "unsupported_methods": ["imaging", "speckle", "period"],
        },
        "policy": _policy(),
        "survey": deepcopy(DEFAULT_SURVEY),
    }
    for field, value in parse_equipment_form(form, station_name=name if new_station else None).items():
        profile[field.group][field.key] = value
    return profile


def create_station(
    connection: sqlite3.Connection,
    user_id: str,
    workspace_name: str,
    form: Mapping[str, str],
) -> dict[str, Any]:
    with write_transaction(connection):
        _require_observer(connection, user_id)
        if list_workspaces(connection, user_id):
            raise WorkspaceAlreadyAssigned("账号已有工作区")
        if get_user(connection, user_id)["awaiting_assignment"]:
            raise WorkspaceAlreadyAssigned("请等待管理员分配工作区")
        name = (workspace_name or "").strip()
        workspace_id = f"ws-{secrets.token_hex(6)}"
        profile = build_profile(form, name, workspace_id, new_station=True)
        create_workspace(
            connection,
            workspace_id,
            name,
            simulation=True,
        )
        add_workspace_member(connection, workspace_id, user_id, role="owner")
        save_profile(connection, workspace_id, profile)
        audit(connection, workspace_id, "workspace", workspace_id, "workspace_created", user_id, f"首次引导创建观测站：{name}")
        audit(connection, workspace_id, "equipment", profile["identity"]["id"], "equipment_created", user_id, "版本 1")
    return {"workspace": get_workspace(connection, workspace_id), "profile": profile}


def create_profile(
    connection: sqlite3.Connection,
    workspace_id: str,
    user_id: str,
    form: Mapping[str, str],
) -> dict[str, Any]:
    with write_transaction(connection):
        _require_observer(connection, user_id)
        if not is_member(connection, workspace_id, user_id):
            raise PermissionError("当前用户不属于该工作区")
        workspace = get_workspace(connection, workspace_id)
        if latest_profile(connection, workspace_id):
            raise ValueError("该工作区已有设备配置，请使用编辑参数")
        profile = build_profile(form, workspace["name"], workspace_id)
        save_profile(connection, workspace_id, profile)
        audit(connection, workspace_id, "equipment", profile["identity"]["id"], "equipment_created", user_id, "版本 1")
    return {"workspace": workspace, "profile": profile}

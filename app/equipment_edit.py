"""仿真设备版本化写入与旧方案失效。"""

from __future__ import annotations

import re
import sqlite3
from copy import deepcopy
from typing import Any, Callable, Mapping

from beamplanner_status import ACTIVE, PROFILE_CHANGED
from beamplanner.config import validate_equipment
from beamplanner.storage import audit, get_workspace, is_member, latest_profile_for_edit, save_profile, write_transaction
from beamplanner.events import prepare_workspace_reassessment, save_workspace_reassessment

from .equipment_fields import can_edit_equipment, parse_equipment_form


def _next_version(connection: sqlite3.Connection, workspace: str, profile_id: str) -> str:
    rows = connection.execute(
        "SELECT version FROM equipment_profiles WHERE workspace_id=? AND id=? AND version LIKE 'edit-%'",
        (workspace, profile_id),
    )
    versions = {row[0] for row in rows}
    sequences = (int(v[5:]) for v in versions if re.fullmatch(r"edit-[0-9]{1,18}", v))
    sequence = max(sequences, default=0) + 1
    while f"edit-{sequence:04d}" in versions:
        sequence += 1
    return f"edit-{sequence:04d}"


def _editable_profile(connection: sqlite3.Connection, workspace_id: str, base_version: str,
                      actor: str) -> dict[str, Any]:
    if not is_member(connection, workspace_id, actor):
        raise PermissionError("当前用户不属于该工作区")
    profile = latest_profile_for_edit(connection, workspace_id)
    if not can_edit_equipment(get_workspace(connection, workspace_id), profile):
        raise PermissionError("该工作区的设备配置只读")
    if not base_version or base_version != profile["identity"]["version"]:
        raise ValueError("设备配置版本已变化，请重新载入设备配置后编辑")
    return profile


def save_equipment_edit(connection: sqlite3.Connection, workspace_id: str, base_version: str,
                        form: Mapping[str, str], actor: str, *,
                        authorize_write: Callable[[], None] | None = None) -> dict[str, Any]:
    """先计算活动事件的方案，再核对基准并原子保存设备与方案。"""
    profile = _editable_profile(connection, workspace_id, base_version, actor)
    updated = deepcopy(profile)
    fields = parse_equipment_form(form)
    changes = []
    for field, value in fields.items():
        current = profile.get(field.group, {}).get(field.key)
        if value != current or isinstance(current, bool) or (field.integer and type(current) is not int):
            updated.setdefault(field.group, {})[field.key] = value
            changes.append(field.label)
    validate_equipment(updated)
    prepared = None
    if changes:
        updated["identity"]["version"] = _next_version(connection, workspace_id, profile["identity"]["id"])
        prepared = prepare_workspace_reassessment(connection, workspace_id, updated)
    with write_transaction(connection):
        if authorize_write is not None:
            authorize_write()
        if _editable_profile(connection, workspace_id, base_version, actor) != profile:
            raise ValueError("设备配置版本已变化，请重新载入设备配置后编辑")
        if prepared is None:
            return profile
        save_profile(connection, workspace_id, updated)
        connection.execute(f"UPDATE proposals SET status='{PROFILE_CHANGED}' WHERE workspace_id=? AND status='{ACTIVE}'",
                           (workspace_id,))
        save_workspace_reassessment(connection, workspace_id, updated, actor, prepared)
        audit(connection, workspace_id, "equipment", updated["identity"]["id"], "equipment_edited", actor,
              f'{base_version} → {updated["identity"]["version"]} · {", ".join(changes)}')
        return updated

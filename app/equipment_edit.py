"""仿真设备版本化写入与旧方案失效。"""

from __future__ import annotations

import re
import sqlite3
from copy import deepcopy
from typing import Any, Mapping

from beamplanner.storage import audit, get_workspace, is_member, latest_profile, save_profile
from beamplanner.events import reassess_workspace_events

from .equipment_fields import FIELDS, can_edit_equipment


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


def save_equipment_edit(connection: sqlite3.Connection, workspace_id: str, base_version: str,
                        form: Mapping[str, str], actor: str) -> dict[str, Any]:
    """在独立事务中保存新版本，并使依赖上一份设备参数的活动方案失效。"""
    connection.execute("BEGIN IMMEDIATE")
    try:
        if not is_member(connection, workspace_id, actor):
            raise PermissionError("当前用户不属于该工作区")
        profile = latest_profile(connection, workspace_id)
        if not can_edit_equipment(get_workspace(connection, workspace_id), profile):
            raise PermissionError("该工作区的设备配置只读")
        if not base_version or base_version != profile["version"]:
            raise ValueError("设备配置版本已变化，请重新载入设备配置后编辑")
        updated = deepcopy(profile)
        changes = []
        for field in FIELDS:
            value = field.parse(form)
            if value != profile[field.group].get(field.key):
                updated[field.group][field.key] = value
                changes.append(field.label)
        if changes:
            updated["version"] = _next_version(connection, workspace_id, profile["id"])
            save_profile(connection, workspace_id, updated)
            connection.execute("UPDATE proposals SET status='profile_changed' WHERE workspace_id=? AND status='active'",
                               (workspace_id,))
            reassess_workspace_events(connection, workspace_id, updated, actor)
            audit(connection, workspace_id, "equipment", updated["id"], "equipment_edited", actor,
                  f'{base_version} → {updated["version"]} · {", ".join(changes)}')
        connection.commit()
        return updated if changes else profile
    except Exception:
        connection.rollback()
        raise

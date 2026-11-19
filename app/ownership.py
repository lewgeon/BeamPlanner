"""The active business owners shown to administrators and checked on confirmation."""
from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Mapping
from typing import Any
from beamplanner_status import ACTIVE


def active_owners(workspace: Mapping[str, Any]) -> list:
    return [
        member for member in workspace["members"]
        if member["role"] == "owner" and member["status"] == ACTIVE and member["platform_role"] == "member"
    ]


def sole_owner_workspaces(workspaces: Iterable[Mapping[str, Any]]) -> dict[str, list[tuple[str, str]]]:
    affected: dict[str, list[tuple[str, str]]] = {}
    for workspace in workspaces:
        owners = active_owners(workspace)
        if len(owners) == 1:
            affected.setdefault(owners[0]["id"], []).append((workspace["id"], workspace["name"]))
    return affected


def disable_snapshot(user_id: str, workspaces: list[tuple[str, str]]) -> str:
    # IDs distinguish identically named stations. A rename changes what the operator saw.
    payload = json.dumps([user_id, sorted(workspaces)], ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()

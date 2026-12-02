from __future__ import annotations

from typing import Any

from beamplanner.schedule import (
    KIND_OUTAGE,
    KIND_RESERVATION,
    KIND_TASK,
    PUBLISHED,
    seed_schedule,
    validate_items,
)
from beamplanner.storage import audit, insert_schedule_version, latest_schedule
from beamplanner.utils import iso, stable_id, utcnow

_DENSE_PREFIX = "dense-"


def _dense_items(per_month: int = 8) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for month in range(1, 13):
        days = list(dict.fromkeys(int(2 + index * 26 / per_month) for index in range(per_month)))
        for index, day in enumerate(days, start=1):
            items.append(
                {
                    "id": f"dense-task-{month:02d}-{index:02d}",
                    "kind": KIND_TASK,
                    "label": f"既有观测任务 2027-{month:02d}-{day:02d}（可调整）",
                    "start_utc": f"2027-{month:02d}-{day:02d}T18:00:00+00:00",
                    "end_utc": f"2027-{month:02d}-{day:02d}T18:20:00+00:00",
                    "locked": False,
                    "source": "simulation",
                }
            )
    items.append(
        {
            "id": "dense-task-conflict",
            "kind": KIND_TASK,
            "label": "既有机会任务（可调整，与演示注入窗口重叠）",
            "start_utc": "2027-01-29T21:00:00+00:00",
            "end_utc": "2027-01-29T21:30:00+00:00",
            "locked": False,
            "source": "simulation",
        }
    )
    items.append(
        {
            "id": "dense-reservation-1",
            "kind": KIND_RESERVATION,
            "label": "合作观测（锁定，不可移除）",
            "start_utc": "2027-03-14T00:00:00+00:00",
            "end_utc": "2027-03-14T01:00:00+00:00",
            "locked": True,
            "source": "simulation",
        }
    )
    items.extend(
        [
            {
                "id": "dense-outage-1",
                "kind": KIND_OUTAGE,
                "label": "设备维护（停机）",
                "start_utc": "2027-05-08T16:50:00+00:00",
                "end_utc": "2027-05-08T17:15:00+00:00",
                "locked": True,
                "source": "simulation",
            },
            {
                "id": "dense-outage-2",
                "kind": KIND_OUTAGE,
                "label": "设备维护（停机）",
                "start_utc": "2027-12-15T07:00:00+00:00",
                "end_utc": "2027-12-15T09:00:00+00:00",
                "locked": True,
                "source": "simulation",
            },
        ]
    )
    return items


def prepare_dense_schedule(
    connection,
    workspace_id: str,
    profile: dict[str, Any],
    *,
    per_month: int = 8,
) -> dict[str, Any]:
    latest = latest_schedule(connection, workspace_id)
    if latest is None:
        latest = seed_schedule(connection, workspace_id, profile)

    base_items = [item for item in latest["items"] if not item["id"].startswith(_DENSE_PREFIX)]
    dense_items = _dense_items(per_month)
    items = base_items + dense_items
    validation = validate_items(items, profile)
    if not validation["ok"]:
        reasons = "；".join(item["message"] for item in validation["violations"])
        raise ValueError(f"密集日程校验未通过：{reasons}")

    now = utcnow()
    version = {
        "id": stable_id("sch", workspace_id, "dense", iso(now)),
        "workspace_id": workspace_id,
        "base_version_id": latest["id"],
        "status": PUBLISHED,
        "actor": "demo/prepare",
        "idempotency_key": None,
        "items": items,
        "validation": validation,
        "diff": {
            "added": dense_items,
            "removed": [],
            "kept": base_items,
            "moved": [],
            "unschedulable": [],
        },
        "created_at": iso(now),
    }
    insert_schedule_version(connection, version)
    audit(
        connection,
        workspace_id,
        "schedule",
        version["id"],
        "dense_demo_created",
        "demo/prepare",
        "密集日程场景",
    )
    return {"version": version, "items": items}

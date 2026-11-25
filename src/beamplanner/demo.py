from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from beamplanner_status import KNOWN, UNKNOWN
from .catalog import build_catalog
from .config import (
    PROJECT_ROOT,
    Settings,
    load_equipment,
)
from .events import ingest_fixture_events
from .schedule import seed_schedule
from .storage import (
    add_workspace_member,
    create_workspace,
    insert_catalog,
    insert_proposals,
    latest_catalog,
    list_targets,
    save_profile,
    upsert_target,
)
from .utils import iso, parse_iso, stable_id

KNOWN_NAMES = [
    ("99942", "Apophis", ["阿波菲斯"]),
    ("65803", "Didymos", ["迪迪莫斯"]),
    ("162173", "Ryugu", ["龙宫"]),
    ("101955", "Bennu", ["贝努"]),
    ("433", "Eros", ["爱神星"]),
    ("25143", "Itokawa", ["丝川"]),
]


DEMO_DB_PATH = "data/demo.db"
DEMO_WORKSPACE_ID = "ws-station"


def synthetic_target(index: int) -> dict[str, Any]:
    """按索引生成确定性的合成小行星目标档案。

    同一索引始终得到同一份参数，便于演示和测试复现。
    前 len(KNOWN_NAMES) 个索引沿用真实小行星命名，其余使用 SYN-NNN；
    协方差每五个目标缺一个，用来覆盖「已知协方差」与「短弧未知收益」两条分支。
    本函数只返回字典，不写数据库。

    Args:
        index: 目标序号，从 0 开始。

    Returns:
        目标字典，含 id、canonical_id、name、aliases、object_type、
        orbit_version、elements、physical、covariance、covariance_status、
        source 与 is_synthetic。
    """
    if index < len(KNOWN_NAMES):
        canonical_id, name, aliases = KNOWN_NAMES[index]
        canonical = canonical_id
    else:
        canonical_id = f"SYN-{index + 1:03d}"
        canonical = canonical_id
        name = canonical_id
        aliases = []
    a = 0.90 + (index % 11) * 0.02
    e = 0.03 + (index % 7) * 0.02
    inc = (index * 7) % 18
    raan = (index * 37) % 360
    argp = (index * 53) % 360
    mean_anomaly = (index * 29) % 360
    diameter = 0.05 + (index % 20) * 0.08
    albedo = 0.05 + (index % 9) * 0.02
    known_covariance = index % 5 != 0
    covariance = (
        {
            "sigma_range_m": 5000.0 + (index % 9) * 1500.0,
            "sigma_range_rate_mps": 0.5 + (index % 7) * 0.2,
            "correlation": 0.0 if index % 3 else 0.1,
        }
        if known_covariance
        else {}
    )
    return {
        "id": f"tgt-{canonical.lower().replace(' ', '-')}",
        "canonical_id": canonical,
        "name": name,
        "aliases": aliases,
        "object_type": "asteroid",
        "orbit_version": "sim-2027",
        "elements": {
            "a_au": round(a, 4),
            "e": round(e, 4),
            "i_deg": inc,
            "raan_deg": raan,
            "argp_deg": argp,
            "mean_anomaly_deg": mean_anomaly,
        },
        "physical": {"diameter_km": round(diameter, 3), "albedo": round(albedo, 3)},
        "covariance": covariance,
        "covariance_status": KNOWN if known_covariance else UNKNOWN,
        "source": "synthetic-demo",
        "is_synthetic": True,
    }


def seed_targets(connection: sqlite3.Connection, count: int = 100) -> None:
    for index in range(count):
        upsert_target(connection, synthetic_target(index))


def seed_workspace(
    connection: sqlite3.Connection,
    settings: Settings,
    *,
    workspace_id: str,
    user_id: str,
    with_catalog: bool = True,
    target_count: int = 100,
    schedule_at: datetime | None = None,
) -> dict[str, Any]:
    profile = load_equipment(settings.equipment_path)
    create_workspace(
        connection,
        workspace_id,
        "演示观测站（合成）",
        simulation=True,
    )
    add_workspace_member(connection, workspace_id, user_id, role="owner")
    create_workspace(
        connection,
        "ws-other",
        "另一租户合成工作区",
        simulation=True,
    )
    save_profile(connection, workspace_id, profile)
    save_profile(connection, "ws-other", profile)
    seed_targets(connection, target_count)
    baseline = seed_schedule(connection, workspace_id, profile, now=schedule_at)
    event_fixture = settings.fixture_dir / "events.json"
    event_fixture_status = "loaded"
    if event_fixture.is_file():
        events = ingest_fixture_events(
            connection,
            workspace_id=workspace_id,
            profile=profile,
            path=event_fixture,
            backfill=True,
            actor="seed/backfill",
        )
    else:
        events = {"inserted": 0, "attempted": 0, "notifications": 0}
        event_fixture_status = "missing"
    catalog = latest_catalog(connection, workspace_id)
    if with_catalog and catalog is None:
        survey = profile["survey"]
        limit = int(survey["max_targets"])
        if target_count > 0:
            limit = min(limit, target_count)
        catalog, proposal_rows = build_catalog(
            workspace_id=workspace_id,
            profile=profile,
            targets=list_targets(connection, limit),
            start=parse_iso(survey["annual_start"]),
            end=parse_iso(survey["annual_end"]),
            parent=None,
            change_reason="首次年度目录（合成工作区）",
            coarse_step_s=int(survey["coarse_step_s"]),
            refine_step_s=int(survey["refine_step_s"]),
            max_proposals=int(survey["max_proposals"]),
        )
        insert_catalog(connection, catalog)
        insert_proposals(connection, proposal_rows)
    proposals = 0
    if catalog is not None:
        proposals = connection.execute(
            "SELECT count(*) FROM proposals WHERE workspace_id = ? AND catalog_version_id = ?",
            (workspace_id, catalog["id"]),
        ).fetchone()[0]
    return {
        "workspace": workspace_id,
        "targets": connection.execute("SELECT count(*) FROM targets").fetchone()[0],
        "backfill_events_added": events["inserted"],
        "event_fixture": event_fixture_status,
        "catalog": catalog["id"] if catalog else None,
        "opportunities": catalog["opportunity_count"] if catalog else 0,
        "proposals": proposals,
        "schedule": baseline["id"],
    }

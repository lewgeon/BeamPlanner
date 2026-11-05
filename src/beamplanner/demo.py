from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .catalog import build_catalog
from .config import (
    PROJECT_ROOT,
    Settings,
    equipment_profile_payload,
    load_equipment,
)
from .events import ingest_fixture_events
from .schedule import seed_schedule
from .storage import (
    create_workspace,
    insert_catalog,
    insert_proposals,
    latest_catalog,
    latest_schedule,
    list_targets,
    save_profile,
    session,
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


def synthetic_target(index: int) -> dict[str, Any]:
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
        "covariance_status": "known" if known_covariance else "unknown",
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
    with_catalog: bool = True,
    target_count: int = 100,
) -> dict[str, Any]:
    config = load_equipment(settings.equipment_path)
    profile = equipment_profile_payload(config)
    create_workspace(
        connection,
        settings.default_workspace,
        "DEMO-1 合成工作区",
        simulation=True,
        user_id=settings.demo_user,
        role="researcher",
    )
    create_workspace(
        connection,
        "ws-other",
        "另一租户合成工作区",
        simulation=True,
        user_id="user-b",
        role="researcher",
    )
    save_profile(connection, settings.default_workspace, profile)
    save_profile(connection, "ws-other", profile)
    seed_targets(connection, target_count)
    baseline = seed_schedule(connection, settings.default_workspace, profile)
    events = ingest_fixture_events(
        connection,
        workspace_id=settings.default_workspace,
        profile=profile,
        path=settings.fixture_dir / "events.json",
        backfill=True,
        actor="seed/backfill",
    )
    catalog = None
    proposals = 0
    if with_catalog and latest_catalog(connection, settings.default_workspace) is None:
        survey = profile["survey"]
        catalog, proposal_rows, _diff = build_catalog(
            workspace_id=settings.default_workspace,
            profile=profile,
            targets=list_targets(connection, target_count),
            start=parse_iso(survey["annual_start"]),
            end=parse_iso(survey["annual_end"]),
            parent=None,
            policy_version=profile["policy"]["version"],
            change_reason="首次年度目录（合成工作区）",
            max_targets=int(survey["max_targets"]),
            coarse_step_s=int(survey["coarse_step_s"]),
            refine_step_s=int(survey["refine_step_s"]),
            max_proposals=int(survey["max_proposals"]),
        )
        insert_catalog(connection, catalog)
        insert_proposals(connection, proposal_rows)
        proposals = len(proposal_rows)
    schedule = latest_schedule(connection, settings.default_workspace) or baseline
    return {
        "workspace": settings.default_workspace,
        "targets": len(list_targets(connection, target_count)),
        "backfill_events": events["inserted"],
        "catalog": catalog["id"] if catalog else None,
        "opportunities": catalog["opportunity_count"] if catalog else 0,
        "proposals": proposals,
        "schedule": schedule["id"],
    }


def ensure_seeded(connection: sqlite3.Connection, settings: Settings) -> dict[str, Any] | None:
    row = connection.execute(
        "SELECT COUNT(*) AS n FROM workspaces WHERE id = ?", (settings.default_workspace,)
    ).fetchone()
    if row["n"]:
        return None
    return seed_workspace(connection, settings)


def main() -> None:
    from .config import load_settings
    from .storage import init_db

    settings = load_settings()
    init_db(settings.db_path)
    with session(settings.db_path) as connection:
        summary = seed_workspace(connection, settings)
    for key, value in summary.items():
        print(f"{key}: {value}")


if __name__ == "__main__":
    main()
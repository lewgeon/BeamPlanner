from __future__ import annotations

from typing import Any

from beamplanner.catalog import build_catalog
from beamplanner.demo import seed_targets
from beamplanner.events import ingest_fixture_events
from beamplanner.schedule import seed_schedule
from beamplanner.storage import insert_catalog, insert_proposals, list_targets
from beamplanner.utils import parse_iso

from .schedule import prepare_dense_schedule

LIVE_READY = False


def full(
    connection,
    settings,
    workspace_id: str,
    profile: dict[str, Any],
    *,
    target_count: int,
    per_month: int,
) -> None:
    seed_targets(connection, target_count)
    seed_schedule(connection, workspace_id, profile)

    fixture = settings.fixture_dir / "events.json"
    if fixture.is_file():
        ingest_fixture_events(
            connection,
            workspace_id=workspace_id,
            profile=profile,
            path=fixture,
            backfill=True,
            actor="demo/full",
        )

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
        change_reason="合成目标与日程",
        coarse_step_s=int(survey["coarse_step_s"]),
        refine_step_s=int(survey["refine_step_s"]),
        max_proposals=int(survey["max_proposals"]),
    )
    insert_catalog(connection, catalog)
    insert_proposals(connection, proposal_rows)

    prepare_dense_schedule(connection, workspace_id, profile, per_month=per_month)
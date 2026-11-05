from __future__ import annotations

import sys
from dataclasses import replace
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))

from app.render import render_page  # noqa: E402
from app.server import BeamHandler  # noqa: E402
from beamplanner.config import load_settings  # noqa: E402
from beamplanner.demo import seed_workspace  # noqa: E402
from beamplanner.events import ingest_fixture_events  # noqa: E402
from beamplanner.schedule import confirm_preview, preview_proposal  # noqa: E402
from beamplanner.storage import (  # noqa: E402
    get_proposal,
    init_db,
    latest_schedule,
    list_notifications,
    list_proposals,
    session,
)


def main() -> None:
    settings = replace(load_settings(), db_path=ROOT / "data" / "test_v2.db", auto_seed=False)
    if settings.db_path.exists():
        settings.db_path.unlink()
    init_db(settings.db_path)
    with session(settings.db_path) as connection:
        summary = seed_workspace(connection, settings, target_count=8)
        print("seed:", summary)

    handler = object.__new__(BeamHandler)
    handler.settings = settings
    for tab in ("equipment", "catalog", "events", "proposal", "schedule"):
        ctx = handler._context({"tab": [tab], "workspace": [settings.default_workspace]})
        page = render_page(ctx)
        assert "beamplanner" in page
        print(tab, "page", len(page))

    ctx = handler._context({"tab": ["catalog"], "workspace": [settings.default_workspace]})
    utility = [item for item in ctx["proposals"] if item["ranking_mode"] == "utility"]
    if not utility:
        raise AssertionError("没有收益轨方案")
    proposal = utility[0]
    print("selected proposal:", proposal["id"], "U", proposal["u_value"])
    with session(settings.db_path) as connection:
        profile = handler._context({"workspace": [settings.default_workspace]})["profile"]
        base = latest_schedule(connection, settings.default_workspace)
        preview = preview_proposal(
            connection,
            workspace_id=settings.default_workspace,
            profile=profile,
            proposal=proposal,
            base_version=base,
            actor="smoke",
        )
        print("preview:", preview["status"], preview["validation"]["ok"])
        if preview["status"] == "ready":
            result = confirm_preview(
                connection,
                workspace_id=settings.default_workspace,
                profile=profile,
                preview_id=preview["id"],
                idempotency_key="smoke-key",
                actor="smoke",
            )
            again = confirm_preview(
                connection,
                workspace_id=settings.default_workspace,
                profile=profile,
                preview_id=preview["id"],
                idempotency_key="smoke-key",
                actor="smoke",
            )
            assert again["status"] == "idempotent"
            print("confirmed:", result["version"]["id"])
        else:
            print("proposal blocked by locked schedule; preview retained")

        injected = ingest_fixture_events(
            connection,
            workspace_id=settings.default_workspace,
            profile=profile,
            path=settings.fixture_dir / "events.json",
            backfill=False,
            only_keys={"evt-2027-tc3-live"},
            actor="smoke",
        )
        print("injected:", injected["inserted"], "notifications:", injected["notifications"])
        duplicate = ingest_fixture_events(
            connection,
            workspace_id=settings.default_workspace,
            profile=profile,
            path=settings.fixture_dir / "events.json",
            backfill=False,
            only_keys={"evt-2027-tc3-live"},
            actor="smoke",
        )
        assert duplicate["inserted"] == 0
        notifications = list_notifications(connection, settings.default_workspace)
        assert notifications
        assert get_proposal(connection, "ws-other", proposal["id"]) is None
        print("notifications:", len(notifications), "tenant isolation: ok")

    try:
        settings.db_path.unlink()
    except PermissionError:
        pass
    print("smoke passed")


if __name__ == "__main__":
    main()
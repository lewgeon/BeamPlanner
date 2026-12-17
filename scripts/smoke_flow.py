from __future__ import annotations

import argparse
import secrets
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))

from beamplanner_status import IDEMPOTENT, READY, UTILITY  # noqa: E402
from app.render import render_page  # noqa: E402
from app.server import BeamHandler, COOKIE_NAME  # noqa: E402
from beamplanner.auth import create_session, create_user  # noqa: E402
from beamplanner.config import ConfigError, StartupConfig, add_env_file_option  # noqa: E402
from beamplanner.demo import DEMO_WORKSPACE_ID, seed_workspace, synthetic_target  # noqa: E402
from beamplanner.events import ingest_fixture_events  # noqa: E402
from beamplanner.schedule import confirm_preview, preview_proposal  # noqa: E402
from beamplanner.storage import (  # noqa: E402
    get_proposal,
    init_db,
    latest_schedule,
    list_notifications,
    session,
)
from beamplanner.utils import parse_iso, utcnow  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser(description="在独立的新数据库中验证工作台流程")
    add_env_file_option(parser)
    parser.add_argument("--replay-at", help="指定排程回放时刻（ISO 8601）")
    args = parser.parse_args()
    try:
        replay_at = parse_iso(args.replay_at) if args.replay_at is not None else None
    except ValueError:
        parser.error("--replay-at 需要 ISO 8601 日期时间")
    try:
        config = StartupConfig(args.env_file)
        settings = config.smoke_settings()
        profile = config.equipment()
    except ConfigError as exc:
        parser.error(str(exc))
    if replay_at is not None:
        print("排程回放时刻：", replay_at.isoformat())
    database = settings.database_target
    init_db(database)
    with session(database) as connection:
        if connection.execute("SELECT 1 FROM workspaces LIMIT 1").fetchone():
            parser.error("验证需要空的独立数据库")
        owner = create_user(connection, "owner", secrets.token_urlsafe(16))
        token, _ = create_session(connection, owner["id"])
        summary = seed_workspace(
            connection,
            profile=profile,
            fixture_dir=settings.fixture_dir,
            workspace_id=DEMO_WORKSPACE_ID,
            user_id=owner["id"],
            target_count=8,
            schedule_at=replay_at,
        )
        print("seed:", summary)

    handler = object.__new__(BeamHandler)
    handler.settings = settings
    handler.headers = {"Cookie": f"{COOKIE_NAME}={token}"}
    for tab in ("equipment", "catalog", "events", "proposal", "schedule"):
        ctx = handler._context({"tab": [tab], "workspace": [DEMO_WORKSPACE_ID]})
        page = render_page(ctx)
        assert " · BeamPlanner</title>" in page
        print(tab, "page", len(page))

    selection = {"catalog": summary["catalog"], "target": synthetic_target(2)["id"], "day": "2027-01-01"}
    with session(database) as connection:
        handler._begin_authorized_write(connection, owner["id"], "member", DEMO_WORKSPACE_ID)
        handler._dispatch("generate_day_proposals", selection, connection, DEMO_WORKSPACE_ID, owner["id"],
                          now=utcnow() if replay_at is None else replay_at)
    ctx = handler._context({"tab": ["catalog"], "workspace": [DEMO_WORKSPACE_ID],
                            **{key: [value] for key, value in selection.items()}})
    utility = [item for item in ctx["proposals"] if item["ranking_mode"] == UTILITY]
    if not utility:
        raise AssertionError("没有收益轨方案")
    proposal = utility[0]
    print("selected proposal:", proposal["id"], "U", proposal["u_value"])
    confirmed = None
    with session(database) as connection:
        profile = ctx["profile"]
        base = latest_schedule(connection, DEMO_WORKSPACE_ID)
        preview = preview_proposal(
            connection,
            workspace_id=DEMO_WORKSPACE_ID,
            profile=profile,
            proposal=proposal,
            base_version=base,
            actor="smoke",
            now=replay_at,
        )
        print("preview:", preview["status"], preview["validation"]["ok"])
        if preview["status"] == READY:
            result = confirm_preview(
                connection,
                workspace_id=DEMO_WORKSPACE_ID,
                profile=profile,
                preview_id=preview["id"],
                idempotency_key="smoke-key",
                actor="smoke",
                now=replay_at,
            )
            again = confirm_preview(
                connection,
                workspace_id=DEMO_WORKSPACE_ID,
                profile=profile,
                preview_id=preview["id"],
                idempotency_key="smoke-key",
                actor="smoke",
                now=replay_at,
            )
            assert again["status"] == IDEMPOTENT
            assert again["version"]["id"] == result["version"]["id"]
            assert latest_schedule(connection, DEMO_WORKSPACE_ID)["id"] == result["version"]["id"]
            confirmed = result["version"]["id"]
            print("confirmed:", result["version"]["id"])
        else:
            print("proposal blocked by locked schedule; preview retained")

        injected = ingest_fixture_events(
            connection,
            workspace_id=DEMO_WORKSPACE_ID,
            profile=profile,
            path=settings.fixture_dir / "events.json",
            backfill=False,
            only_keys={"evt-2027-tc3-live"},
            actor="smoke",
        )
        print("injected:", injected["inserted"], "notifications:", injected["notifications"])
        duplicate = ingest_fixture_events(
            connection,
            workspace_id=DEMO_WORKSPACE_ID,
            profile=profile,
            path=settings.fixture_dir / "events.json",
            backfill=False,
            only_keys={"evt-2027-tc3-live"},
            actor="smoke",
        )
        assert duplicate["inserted"] == 0
        notifications = list_notifications(connection, DEMO_WORKSPACE_ID)
        assert notifications
        assert get_proposal(connection, "ws-other", proposal["id"]) is None
        print("notifications:", len(notifications), "tenant isolation: ok")

    if confirmed is not None:
        with session(database, read_snapshot=True) as connection:
            assert latest_schedule(connection, DEMO_WORKSPACE_ID)["id"] == confirmed
        print("schedule read from a new connection:", confirmed)

    print("smoke passed")


if __name__ == "__main__":
    main()

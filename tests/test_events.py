from __future__ import annotations

import unittest
from unittest.mock import patch

from tests.support import TempV2

from beamplanner.events import ingest_event, ingest_fixture_events, load_fixture_events
from beamplanner.proposals import rank_proposals
from beamplanner.storage import (
    insert_notification,
    latest_profile,
    list_events,
    list_notifications,
    mark_notifications_read,
    unread_notifications,
    list_proposals,
    session,
)
from beamplanner.utils import sha256_text


class EventTests(unittest.TestCase):
    def test_event_order_matches_notification_policy(self) -> None:
        def option(id_, mode, duration, u):
            return dict(id=id_, target_id="A", ranking_mode=mode, duration_s=duration,
                        expires_at="2027-01-01T00:00:00Z", u_value=u)
        groups = rank_proposals([
            option("negative", "utility", 300, -0.2), option("zero", "utility", 300, 0),
            option("unknown", "utility", 300, None),
            option("short", "feasibility_urgency", 300, None),
            option("long", "feasibility_urgency", 1800, None),
        ])
        self.assertEqual([p["id"] for p in groups["utility"]], ["zero", "negative", "unknown"])
        self.assertEqual([p["id"] for p in groups["feasibility_urgency"]], ["long", "short"])
        options = [
            {**option("later", "feasibility_urgency", 900, None), "expires_at": "2027-01-31T23:00Z"},
            {**option("unknown", "feasibility_urgency", 900, None), "expires_at": None},
            {**option("earlier", "feasibility_urgency", 900, None), "expires_at": "2027-02-01T00:30+08:00"},
        ]
        self.assertEqual([p["id"] for p in rank_proposals(options)["feasibility_urgency"]], ["earlier", "later", "unknown"])
    def setUp(self) -> None:
        self.temp = TempV2(target_count=8)

    def tearDown(self) -> None:
        self.temp.cleanup()

    def test_recent_inbox_and_poll_cursor_do_not_consume_newer_unread(self) -> None:
        workspace = self.temp.workspace
        with session(self.temp.settings.db_path) as db:
            ids = [insert_notification(db, workspace_id=workspace, event_id=None,
                                       proposal_id=None, type="test", dedupe_key=str(i),
                                       title=str(i), body="") for i in range(52)]
            recent = list_notifications(db, workspace, limit=50, latest=True)
            self.assertEqual([n["id"] for n in recent], ids[-50:])
            cursor = recent[-1]["id"]
            new = insert_notification(db, workspace_id=workspace, event_id=None, proposal_id=None,
                                      type="test", dedupe_key="new", title="new", body="")
            mark_notifications_read(db, workspace, cursor)
            self.assertEqual(unread_notifications(db, workspace), 1)
            self.assertEqual([n["id"] for n in list_notifications(db, workspace, cursor)], [new])

    def test_backfill_does_not_create_notifications(self) -> None:
        with session(self.temp.settings.db_path) as connection:
            workspace = self.temp.workspace
            self.assertEqual(len(list_events(connection, workspace)), 2)
            self.assertEqual(list_notifications(connection, workspace), [])
            profile = latest_profile(connection, workspace)
            result = ingest_fixture_events(
                connection,
                workspace_id=workspace,
                profile=profile,
                path=self.temp.settings.fixture_dir / "events.json",
                backfill=False,
                only_keys={"evt-2027-tc3-live"},
                actor="test",
            )
            self.assertEqual(result["inserted"], 1)
            self.assertEqual(result["notifications"], 1)
            self.assertEqual(len(list_notifications(connection, workspace)), 1)

    def test_duplicate_event_is_idempotent(self) -> None:
        with session(self.temp.settings.db_path) as connection:
            workspace = self.temp.workspace
            profile = latest_profile(connection, workspace)
            first = ingest_fixture_events(
                connection,
                workspace_id=workspace,
                profile=profile,
                path=self.temp.settings.fixture_dir / "events.json",
                backfill=False,
                only_keys={"evt-2027-tc3-live"},
                actor="test",
            )
            second = ingest_fixture_events(
                connection,
                workspace_id=workspace,
                profile=profile,
                path=self.temp.settings.fixture_dir / "events.json",
                backfill=False,
                only_keys={"evt-2027-tc3-live"},
                actor="test",
            )
            self.assertEqual(first["inserted"], 1)
            self.assertEqual(second["inserted"], 0)
            self.assertEqual(second["duplicate"], 1)
            self.assertEqual(len(list_notifications(connection, workspace)), 1)

    def test_candidate_ranking_is_shared_and_snapshot_digest_matches_stored_json(self) -> None:
        fixtures = load_fixture_events(self.temp.settings.fixture_dir / "events.json")
        fixture = next(event for event in fixtures if event["key"] == "evt-2027-tc3-live")
        workspace = self.temp.workspace
        with session(self.temp.settings.db_path) as connection:
            profile = latest_profile(connection, workspace)
            for backfill in (False, True):
                with self.subTest(backfill=backfill), patch("beamplanner.events.rank_proposals", wraps=rank_proposals) as rank:
                    result = ingest_event(connection, workspace_id=workspace, profile=profile,
                                          event={**fixture, "key": f"candidate-ranking-{backfill}"}, backfill=backfill)
                    self.assertEqual(result["proposals"], 3)
                    self.assertEqual(result["notifications"], int(not backfill))
                    self.assertEqual(rank.call_count, 1)
                    snapshot = connection.execute(
                        "SELECT payload, sha256 FROM source_snapshots WHERE workspace_id=? ORDER BY id DESC LIMIT 1",
                        (workspace,),
                    ).fetchone()
                    self.assertEqual(snapshot["sha256"], sha256_text(snapshot["payload"]))

    def test_short_arc_enters_feasibility_track(self) -> None:
        with session(self.temp.settings.db_path) as connection:
            workspace = self.temp.workspace
            profile = latest_profile(connection, workspace)
            ingest_fixture_events(
                connection,
                workspace_id=workspace,
                profile=profile,
                path=self.temp.settings.fixture_dir / "events.json",
                backfill=False,
                only_keys={"evt-2027-qb2-short-arc"},
                actor="test",
            )
            event = next(item for item in list_events(connection, workspace) if "qb2" in (item["target_id"] or "").lower())
            self.assertEqual(event["ranking_mode"], "feasibility_urgency")
            proposals = list_proposals(connection, workspace, event_id=event["id"])
            self.assertTrue(proposals)
            self.assertTrue(all(item["g_status"] == "unknown" for item in proposals))

    def test_orbit_update_supersedes_old_proposals(self) -> None:
        with session(self.temp.settings.db_path) as connection:
            workspace = self.temp.workspace
            profile = latest_profile(connection, workspace)
            ingest_fixture_events(
                connection,
                workspace_id=workspace,
                profile=profile,
                path=self.temp.settings.fixture_dir / "events.json",
                backfill=False,
                only_keys={"evt-2027-qb2-update"},
                actor="test",
            )
            event = next(item for item in list_events(connection, workspace) if item["event_type"] == "orbit_update")
            self.assertEqual(event["ranking_mode"], "utility")
            proposals = list_proposals(connection, workspace, event_id=event["id"])
            self.assertTrue(any(item["g_status"] == "known" for item in proposals))


if __name__ == "__main__":
    unittest.main()

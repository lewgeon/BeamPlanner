from __future__ import annotations

import unittest
from unittest.mock import patch

from tests.support import TempV2

from beamplanner_status import FEASIBILITY_URGENCY, KNOWN, SUPERSEDED, UNKNOWN, UTILITY
from beamplanner.events import ingest_event, ingest_fixture_events, load_fixture_events
from beamplanner.live_event import build_event_from_target
from beamplanner.proposals import rank_proposals
from beamplanner.storage import (
    insert_notification,
    get_event,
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
    def test_new_events_require_explicit_metadata_and_license_before_writing(self):
        workspace = self.temp.workspace
        event = {"key": "missing-provenance", "source": "jpl_cad+sbdb", "event_type": "new_discovery",
                 "event_version": 1, "license": "JPL SSD API 使用政策"}
        with session(self.temp.settings.db_path) as connection:
            profile = latest_profile(connection, workspace)
            original_events = list_events(connection, workspace)
            snapshot_count = connection.execute("SELECT count(*) FROM source_snapshots").fetchone()[0]
            for field in ("source", "event_type", "event_version", "license"):
                invalid = {key: value for key, value in event.items() if key != field}
                with self.subTest(missing=field), self.assertRaisesRegex(ValueError, rf"（{field}）"):
                    ingest_event(connection, workspace_id=workspace, profile=profile, event=invalid)
            for invalid in (None, "", " ", 42):
                with self.subTest(license=invalid), self.assertRaisesRegex(ValueError, "（license）"):
                    ingest_event(connection, workspace_id=workspace, profile=profile, event={**event, "license": invalid})
            self.assertEqual(list_events(connection, workspace), original_events)
            self.assertEqual(connection.execute("SELECT count(*) FROM source_snapshots").fetchone()[0], snapshot_count)

    def test_real_event_builder_requires_license_and_synthetic_builder_supplies_it(self):
        target = {"id": "test-target"}
        start, end = "2027-01-29T00:00:00Z", "2027-01-31T00:00:00Z"
        steps = {"coarse_step_s": 3600, "refine_step_s": 60}
        self.assertEqual(build_event_from_target(target, start, end, **steps)["license"], "团队合成虚拟目标")
        with self.assertRaisesRegex(ValueError, "（license）"):
            build_event_from_target(target, start, end, **steps, source="jpl_cad+sbdb", is_synthetic=False)

    def test_event_order_matches_notification_policy(self) -> None:
        def option(id_, mode, duration, u):
            return dict(id=id_, target_id="A", ranking_mode=mode, duration_s=duration,
                        expires_at="2027-01-01T00:00:00Z", u_value=u)
        groups = rank_proposals([
            option("negative", UTILITY, 300, -0.2), option("zero", UTILITY, 300, 0),
            option("unknown", UTILITY, 300, None),
            option("short", FEASIBILITY_URGENCY, 300, None),
            option("long", FEASIBILITY_URGENCY, 1800, None),
        ])
        self.assertEqual([p["id"] for p in groups[UTILITY]], ["zero", "negative", "unknown"])
        self.assertEqual([p["id"] for p in groups[FEASIBILITY_URGENCY]], ["long", "short"])
        options = [
            {**option("later", FEASIBILITY_URGENCY, 900, None), "expires_at": "2027-01-31T23:00Z"},
            {**option("unknown", FEASIBILITY_URGENCY, 900, None), "expires_at": None},
            {**option("earlier", FEASIBILITY_URGENCY, 900, None), "expires_at": "2027-02-01T00:30+08:00"},
        ]
        self.assertEqual([p["id"] for p in rank_proposals(options)[FEASIBILITY_URGENCY]], ["earlier", "later", "unknown"])
    def setUp(self) -> None:
        self.temp = TempV2(target_count=8)

    def tearDown(self) -> None:
        self.temp.cleanup()

    def test_fixture_distinguishes_an_empty_list_from_a_missing_field(self):
        path = self.temp.directory / "events.json"
        path.write_text('{"events": []}', encoding="utf-8")
        self.assertEqual(load_fixture_events(path), [])
        for content in ("{}", '{"events": null}'):
            with self.subTest(content=content):
                path.write_text(content, encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "events.json.*events"):
                    load_fixture_events(path)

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

    def test_covariance_status_controls_gain_and_orbit_update_can_restore_it(self) -> None:
        fixture = next(event for event in load_fixture_events(self.temp.settings.fixture_dir / "events.json")
                       if event["key"] == "evt-2027-tc3-live")
        workspace = self.temp.workspace
        with session(self.temp.settings.db_path) as connection:
            profile = latest_profile(connection, workspace)
            previous_id = None
            for version, status in enumerate((None, "unknown", "non_gaussian", "known"), start=1):
                with self.subTest(status=status):
                    target = dict(fixture["target"], orbit_version=f"orbit-{version}")
                    if status is None:
                        del target["covariance_status"]
                    else:
                        target["covariance_status"] = status
                    result = ingest_event(connection, workspace_id=workspace, profile=profile, event={
                        **fixture, "event_type": "new_discovery" if version == 1 else "orbit_update",
                        "event_version": version, "target": target,
                    })
                    known = status == "known"
                    self.assertEqual((result["proposals"], result["notifications"]), (3, 1))
                    self.assertEqual(result["ranking_mode"], UTILITY if known else FEASIBILITY_URGENCY)
                    self.assertEqual(result["g_status"], KNOWN if known else UNKNOWN)
                    for proposal in list_proposals(connection, workspace, event_id=result["event_id"]):
                        self.assertEqual(proposal["g_nats"] is not None, known)
                        self.assertEqual(proposal["u_value"] is not None, known)
                    if previous_id is not None:
                        previous = get_event(connection, workspace, previous_id)
                        self.assertEqual(previous["status"], SUPERSEDED)
                        self.assertEqual(previous["g_status"], UNKNOWN)
                    previous_id = result["event_id"]

    def test_invalid_covariance_status_is_rejected_before_writing(self) -> None:
        fixture = next(event for event in load_fixture_events(self.temp.settings.fixture_dir / "events.json")
                       if event["key"] == "evt-2027-tc3-live")
        workspace = self.temp.workspace
        with session(self.temp.settings.db_path) as connection:
            profile = latest_profile(connection, workspace)
            original = list_events(connection, workspace)
            for status in ("typo", "", None, [], {}):
                with self.subTest(status=status), self.assertRaisesRegex(ValueError, "covariance_status"):
                    ingest_event(connection, workspace_id=workspace, profile=profile, event={
                        **fixture, "target": {**fixture["target"], "covariance_status": status},
                    })
            self.assertEqual(list_events(connection, workspace), original)
            self.assertEqual(list_notifications(connection, workspace), [])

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
            self.assertEqual(event["ranking_mode"], UTILITY)
            proposals = list_proposals(connection, workspace, event_id=event["id"])
            self.assertTrue(any(item["g_status"] == KNOWN for item in proposals))


if __name__ == "__main__":
    unittest.main()

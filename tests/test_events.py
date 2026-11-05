from __future__ import annotations

import unittest

from tests.support import TempV2

from beamplanner.events import ingest_fixture_events
from beamplanner.storage import (
    latest_profile,
    list_events,
    list_notifications,
    list_proposals,
    session,
)


class EventTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = TempV2(target_count=8)

    def tearDown(self) -> None:
        self.temp.cleanup()

    def test_backfill_does_not_create_notifications(self) -> None:
        with session(self.temp.settings.db_path) as connection:
            workspace = self.temp.settings.default_workspace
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
            workspace = self.temp.settings.default_workspace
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

    def test_short_arc_enters_feasibility_track(self) -> None:
        with session(self.temp.settings.db_path) as connection:
            workspace = self.temp.settings.default_workspace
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
            workspace = self.temp.settings.default_workspace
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
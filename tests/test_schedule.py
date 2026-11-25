from __future__ import annotations

import unittest
from unittest.mock import patch

from tests.support import PLANNING_FIXTURE_TIME, TempV2

from beamplanner_status import READY, SUPERSEDED
from beamplanner.schedule import (
    confirm_preview,
    preview_proposal,
    proposal_schedule_status,
    reject_proposal,
    validate_items,
)
from beamplanner.storage import (
    get_preview,
    latest_profile,
    latest_schedule,
    list_proposals,
    list_schedule_history,
    session,
)


class ScheduleTests(unittest.TestCase):
    def setUp(self) -> None:
        self.enterContext(patch("beamplanner.schedule.utcnow", return_value=PLANNING_FIXTURE_TIME))
        self.temp = TempV2(target_count=8)

    def tearDown(self) -> None:
        self.temp.cleanup()

    def _ready_proposal(self, connection):
        workspace = self.temp.workspace
        proposals = list_proposals(connection, workspace)
        profile = latest_profile(connection, workspace)
        for proposal in proposals:
            preview = preview_proposal(
                connection,
                workspace_id=workspace,
                profile=profile,
                proposal=proposal,
                base_version=latest_schedule(connection, workspace),
                actor="test",
            )
            if preview["status"] == READY:
                return proposal, preview
        return None, None

    def test_candidate_schedule_status_distinguishes_published_hard_and_adjustable_occupancy(self) -> None:
        proposal = {"id": "candidate", "start_utc": "2027-01-16T00:02:00Z",
                    "end_utc": "2027-01-16T00:07:00Z", "setup_seconds": 480}
        reservation = {"id": "reservation", "kind": "reservation", "locked": True, "label": "合作预约",
                       "start_utc": "2027-01-15T23:00:00Z", "end_utc": "2027-01-15T23:54:00Z"}
        task = {"id": "task", "kind": "task", "locked": False, "label": "可调观测",
                "start_utc": "2027-01-16T00:04:00Z", "end_utc": "2027-01-16T00:06:00Z"}
        self.assertEqual(proposal_schedule_status(proposal, [reservation], 1800)[0], "clear")
        blocker = {**reservation, "end_utc": "2027-01-15T23:55:00Z"}
        self.assertEqual(proposal_schedule_status(proposal, [blocker], 1800), ("blocked", "准备时段与锁定预约“合作预约”冲突。"))
        self.assertEqual(proposal_schedule_status(proposal, [task], 1800)[0], "adjustment")
        self.assertEqual(proposal_schedule_status(proposal, [{**task, "locked": True}], 1800)[0], "blocked")
        saved = {**task, "kind": "proposal", "proposal_id": "candidate"}
        self.assertEqual(proposal_schedule_status(proposal, [blocker, saved], 1800)[0], "scheduled")

    def test_preview_and_confirm_create_new_version(self) -> None:
        with session(self.temp.settings.db_path) as connection:
            workspace = self.temp.workspace
            profile = latest_profile(connection, workspace)
            proposal, preview = self._ready_proposal(connection)
            self.assertIsNotNone(proposal)
            self.assertIsNotNone(preview)
            before = latest_schedule(connection, workspace)
            result = confirm_preview(
                connection,
                workspace_id=workspace,
                profile=profile,
                preview_id=preview["id"],
                idempotency_key="test-key",
                actor="test",
            )
            self.assertEqual(result["status"], "published")
            after = latest_schedule(connection, workspace)
            self.assertNotEqual(before["id"], after["id"])
            self.assertEqual(after["base_version_id"], before["id"])
            again = confirm_preview(
                connection,
                workspace_id=workspace,
                profile=profile,
                preview_id=preview["id"],
                idempotency_key="test-key",
                actor="test",
            )
            self.assertEqual(again["status"], "idempotent")
            self.assertEqual(len(list_schedule_history(connection, workspace)), 2)
            with self.assertRaisesRegex(ValueError, "已结束"):
                reject_proposal(connection, workspace_id=workspace, preview_id=preview["id"], actor="test")
            self.assertEqual(get_preview(connection, workspace, preview["id"])["status"], "confirmed")

    def test_reject_does_not_change_schedule(self) -> None:
        with session(self.temp.settings.db_path) as connection:
            workspace = self.temp.workspace
            _proposal, preview = self._ready_proposal(connection)
            self.assertIsNotNone(preview)
            before = latest_schedule(connection, workspace)
            result = reject_proposal(
                connection, workspace_id=workspace, preview_id=preview["id"], actor="test"
            )
            self.assertFalse(result["schedule_changed"])
            self.assertEqual(before["id"], latest_schedule(connection, workspace)["id"])
            count = connection.execute("SELECT COUNT(*) FROM decisions").fetchone()[0]
            reject_proposal(connection, workspace_id=workspace, preview_id=preview["id"], actor="test")
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM decisions").fetchone()[0], count)

    def test_orbit_update_invalidates_open_preview_and_historical_proposal(self) -> None:
        with session(self.temp.settings.db_path) as connection:
            workspace = self.temp.workspace
            profile = latest_profile(connection, workspace)
            proposal, preview = self._ready_proposal(connection)
            self.assertEqual(preview["status"], READY)
            base = latest_schedule(connection, workspace)
            connection.execute(
                "UPDATE proposals SET status = 'superseded' WHERE workspace_id = ? AND id = ?",
                (workspace, proposal["id"]),
            )
            with self.assertRaisesRegex(ValueError, "替代"):
                confirm_preview(connection, workspace_id=workspace, profile=profile,
                                preview_id=preview["id"], idempotency_key="superseded", actor="test")
            proposal["status"] = SUPERSEDED
            with self.assertRaisesRegex(ValueError, "轨道已更新"):
                preview_proposal(connection, workspace_id=workspace, profile=profile,
                                 proposal=proposal, base_version=base, actor="test")
            self.assertEqual(base["id"], latest_schedule(connection, workspace)["id"])

    def test_locked_conflict_blocks_preview(self) -> None:
        profile = {
            "constraints": {"max_continuous_seconds": 3600},
        }
        items = [
            {
                "id": "locked-1",
                "kind": "reservation",
                "label": "锁定预约",
                "start_utc": "2027-01-01T00:00:00+00:00",
                "end_utc": "2027-01-01T01:00:00+00:00",
                "locked": True,
            },
            {
                "id": "candidate",
                "kind": "proposal",
                "label": "候选",
                "start_utc": "2027-01-01T00:30:00+00:00",
                "end_utc": "2027-01-01T00:45:00+00:00",
                "locked": False,
            },
        ]
        validation = validate_items(items, profile)
        self.assertFalse(validation["ok"])
        self.assertIn("locked_conflict", {item["code"] for item in validation["violations"]})

    def test_cross_tenant_preview_denied(self) -> None:
        with session(self.temp.settings.db_path) as connection:
            workspace = self.temp.workspace
            _proposal, preview = self._ready_proposal(connection)
            self.assertIsNotNone(preview)
            self.assertIsNone(get_preview(connection, "ws-other", preview["id"]))


if __name__ == "__main__":
    unittest.main()

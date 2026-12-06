from __future__ import annotations

import unittest
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from tests.support import TempV2

from beamplanner_status import KNOWN, UNKNOWN
from beamplanner.config import PROJECT_ROOT, load_equipment
from beamplanner.demo import synthetic_target
from beamplanner.live_event import EventSearch, select_event_window
from beamplanner.models import Window
from beamplanner.quality import prepare_physical
from beamplanner.utility import prepare_policy
from beamplanner.proposals import build_proposal, setup_plan
from beamplanner.schedule import validate_items
from beamplanner.storage import get_proposal, insert_proposals, latest_profile, list_targets, session
from beamplanner.utils import iso, parse_iso

_PROFILE = load_equipment(PROJECT_ROOT / "configs" / "equipment_demo.toml")


def _profile(scope: str | None) -> dict:
    profile = deepcopy(_PROFILE)
    if scope is None:
        profile["constraints"].pop("setup_scope", None)
    else:
        profile["constraints"]["setup_scope"] = scope
    return profile


def _window(seconds: int = 600) -> Window:
    start = datetime(2030, 1, 1, tzinfo=timezone.utc)
    return Window(
        start=start,
        end=start + timedelta(seconds=seconds),
        max_elevation_deg=45.0,
        min_range_au=0.1,
        coarse_step_s=60,
        min_range_at=start,
    )


def _proposal(profile: dict, target: dict, seconds: int = 600, workspace: str = "ws-test"):
    window = _window(seconds)
    return build_proposal(
        workspace_id=workspace,
        profile=profile,
        target=target,
        physical=prepare_physical(target["physical"]),
        policy=prepare_policy(profile["policy"]),
        window=window,
        duration_s=300,
        catalog_version_id=None,
        now=window.start - timedelta(days=1),
        schedule_items=[],
    )


class SetupPlanTests(unittest.TestCase):
    def test_known_target_with_pre_scope_uses_short_window(self) -> None:
        target = synthetic_target(2)
        proposal = _proposal(_profile("pre"), target)
        self.assertIsNotNone(proposal)
        self.assertEqual(proposal["duration_s"], 300)
        self.assertEqual(proposal["start_utc"], iso(_window().start))
        self.assertEqual(proposal["setup_scope"], "pre")
        self.assertEqual(proposal["setup_seconds"], 480)

    def test_same_window_is_rejected_under_window_scope(self) -> None:
        target = synthetic_target(2)
        self.assertIsNone(_proposal(_profile("window"), target))

    def test_window_scope_overrides_known_covariance(self) -> None:
        target = synthetic_target(2)
        self.assertEqual(setup_plan(_profile("window"), target)[1], "window")
        self.assertIsNone(_proposal(_profile("window"), target))

    def test_unknown_covariance_falls_back_to_window_scope(self) -> None:
        target = synthetic_target(0)
        self.assertEqual(target["covariance_status"], UNKNOWN)
        self.assertEqual(setup_plan(_profile("pre"), target)[1], "window")
        self.assertIsNone(_proposal(_profile("pre"), target))

    def test_unknown_covariance_keeps_setup_inside_window(self) -> None:
        target = synthetic_target(0)
        proposal = _proposal(_profile("pre"), target, seconds=800)
        self.assertIsNotNone(proposal)
        self.assertEqual(proposal["setup_scope"], "window")
        self.assertEqual(
            proposal["start_utc"], iso(_window().start + timedelta(seconds=480))
        )

    def test_known_covariance_without_values_falls_back_to_window_scope(self) -> None:
        target = dict(synthetic_target(2))
        target["covariance"] = {}
        self.assertEqual(setup_plan(_profile("pre"), target)[1], "window")

    def test_profile_without_scope_defaults_to_window(self) -> None:
        target = synthetic_target(2)
        self.assertEqual(setup_plan(_profile(None), target)[1], "window")
        self.assertIsNone(_proposal(_profile(None), target))


class EventWindowTests(unittest.TestCase):
    def _select(self, profile: dict, target: dict, seconds: int):
        window = _window(seconds)
        with patch("beamplanner.live_event.coarse_windows", return_value=[window]), patch(
            "beamplanner.live_event.refine_window", return_value=window
        ):
            return select_event_window(target, profile, EventSearch(window.start, window.end, 3600, 60))

    def test_pre_scope_accepts_window_shorter_than_setup_plus_floor(self) -> None:
        window, note = self._select(_profile("pre"), synthetic_target(2), 600)
        self.assertEqual(note, "")
        self.assertEqual(window.start, _window().start)
        self.assertEqual(window.end, _window().start + timedelta(seconds=600))

    def test_window_scope_rejects_same_window_with_scope_message(self) -> None:
        window, note = self._select(_profile("window"), synthetic_target(2), 600)
        self.assertEqual(window, _window(600))
        self.assertIn("无法容纳候选时长", note)

    def test_pre_scope_with_unknown_covariance_uses_window_message(self) -> None:
        window, note = self._select(_profile("pre"), synthetic_target(0), 600)
        self.assertEqual(window, _window(600))
        self.assertIn("无法容纳候选时长", note)

    def test_later_window_can_fit_when_highest_window_is_too_short(self) -> None:
        short = _window(299)
        start = short.end + timedelta(hours=1)
        long = Window(start, start + timedelta(seconds=300), 40, 0.1, 60, min_range_at=start)
        search = EventSearch(short.start, long.end, 60, 30)
        with patch("beamplanner.live_event.coarse_windows", return_value=[long, short]), patch(
            "beamplanner.live_event.refine_window", side_effect=lambda window, *_: window,
        ) as refine:
            window, note = select_event_window(synthetic_target(2), _profile("pre"), search)
        self.assertEqual([call.args[0] for call in refine.call_args_list], [short, long])
        self.assertEqual((window, note), (long, ""))

    def test_event_keeps_its_coarse_window_when_refinement_is_disjoint(self) -> None:
        window, note = select_event_window(
            synthetic_target(11), _profile("pre"), EventSearch(
                parse_iso("2027-01-01T21:00:00Z"), parse_iso("2027-01-08T21:00:00Z"), 108000, 86400,
            ),
        )
        self.assertEqual(note, "")
        self.assertEqual(iso(window.start), "2027-01-04T09:00:00+00:00")
        self.assertEqual(iso(window.end), "2027-01-06T21:00:00+00:00")


class SetupOverlapTests(unittest.TestCase):
    profile = {"constraints": {"max_continuous_seconds": 3600}}

    def _task(self, **overrides) -> dict:
        item = {
            "id": "task-1",
            "kind": "task",
            "label": "观测任务 A",
            "start_utc": "2030-01-01T02:00:00+00:00",
            "end_utc": "2030-01-01T02:30:00+00:00",
            "locked": False,
            "setup_seconds": 480,
            "setup_scope": "pre",
        }
        item.update(overrides)
        return item

    def _codes(self, validation: dict) -> set[str]:
        return {item["code"] for item in validation["violations"]}

    def test_setup_interval_conflicts_with_locked_reservation(self) -> None:
        items = [
            self._task(),
            {
                "id": "reservation-1",
                "kind": "reservation",
                "label": "合作观测（锁定）",
                "start_utc": "2030-01-01T01:50:00+00:00",
                "end_utc": "2030-01-01T01:55:00+00:00",
                "locked": True,
            },
        ]
        validation = validate_items(items, self.profile)
        self.assertFalse(validation["ok"])
        self.assertIn("setup_overlap", self._codes(validation))
        self.assertNotIn("locked_conflict", self._codes(validation))
        message = next(
            item["message"] for item in validation["violations"]
            if item["code"] == "setup_overlap"
        )
        self.assertIn("合作观测（锁定）", message)

    def test_setup_interval_conflicts_with_another_task(self) -> None:
        items = [
            self._task(),
            {
                "id": "task-2",
                "kind": "task",
                "label": "观测任务 B",
                "start_utc": "2030-01-01T01:40:00+00:00",
                "end_utc": "2030-01-01T01:55:00+00:00",
                "locked": False,
            },
        ]
        for order in (items, items[::-1]):
            validation = validate_items(order, self.profile)
            self.assertFalse(validation["ok"])
            self.assertEqual(self._codes(validation), {"setup_overlap"})

    def test_two_preparation_intervals_conflict_even_when_integrations_do_not(self) -> None:
        first = self._task(id="first", kind="proposal", setup_scope="window",
                           start_utc="2030-01-01T02:04:00Z", end_utc="2030-01-01T02:09:00Z")
        second = self._task(id="second", kind="proposal", setup_scope="pre", setup_seconds=1080,
                            start_utc="2030-01-01T02:11:00Z", end_utc="2030-01-01T02:16:00Z")
        for items in ([first, second], [second, first]):
            result = validate_items(items, self.profile)
            self.assertFalse(result["ok"])
            self.assertEqual(self._codes(result), {"setup_overlap"})

    def test_occupations_that_touch_at_boundary_do_not_conflict(self) -> None:
        previous = self._task(id="previous", end_utc="2030-01-01T01:52:00Z", start_utc="2030-01-01T01:45:00Z",
                              setup_seconds=0)
        following = self._task(id="following", kind="proposal", setup_scope="window")
        for items in ([previous, following], [following, previous]):
            self.assertTrue(validate_items(items, self.profile)["ok"])

    def test_unnamed_task_can_conflict_with_preparation(self) -> None:
        previous = self._task(id="previous", start_utc="2030-01-01T01:45:00Z", end_utc="2030-01-01T01:55:00Z",
                              setup_seconds=0)
        del previous["label"]
        candidate = self._task(id="next", kind="proposal", setup_scope="window")
        violation, = validate_items([previous, candidate], self.profile)["violations"]
        self.assertEqual(violation["code"], "setup_overlap")
        self.assertIn("未命名任务", violation["message"])

    def test_free_setup_interval_passes(self) -> None:
        validation = validate_items([self._task()], self.profile)
        self.assertTrue(validation["ok"])
        self.assertEqual(validation["violations"], [])

    def test_window_scope_counts_preparation_against_reservations(self) -> None:
        items = [
            self._task(kind="proposal", setup_scope="window"),
            {
                "id": "reservation-1",
                "kind": "reservation",
                "label": "合作观测（锁定）",
                "start_utc": "2030-01-01T01:50:00+00:00",
                "end_utc": "2030-01-01T01:55:00+00:00",
                "locked": True,
            },
        ]
        validation = validate_items(items, self.profile)
        self.assertFalse(validation["ok"])
        self.assertEqual(self._codes(validation), {"setup_overlap"})

    def test_legacy_item_without_scope_does_not_trigger_setup_overlap(self) -> None:
        item = self._task()
        item.pop("setup_scope")
        items = [
            item,
            {
                "id": "reservation-1",
                "kind": "reservation",
                "label": "合作观测（锁定）",
                "start_utc": "2030-01-01T01:50:00+00:00",
                "end_utc": "2030-01-01T01:55:00+00:00",
                "locked": True,
            },
        ]
        self.assertTrue(validate_items(items, self.profile)["ok"])


class SetupPersistenceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = TempV2(target_count=2)
        self.addCleanup(self.temp.cleanup)

    def test_proposal_setup_fields_round_trip(self) -> None:
        with session(self.temp.settings.db_path) as connection:
            workspace = self.temp.workspace
            profile = latest_profile(connection, workspace)
            target = next(
                item for item in list_targets(connection, 2)
                if item["covariance_status"] == KNOWN
            )
            proposal = _proposal(profile, target, workspace=workspace)
            self.assertIsNotNone(proposal)
            insert_proposals(connection, [proposal])
            stored = get_proposal(connection, workspace, proposal["id"])
        self.assertEqual(stored["setup_scope"], "pre")
        self.assertEqual(stored["setup_seconds"], 480)


if __name__ == "__main__":
    unittest.main()

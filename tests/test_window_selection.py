"""窗口内选时、日程占用与候选重算。"""

from __future__ import annotations

import json
import re
import sys
import unittest
from datetime import date, datetime, timedelta, timezone
from unittest.mock import patch

from tests.support import PLANNING_FIXTURE_TIME, ROOT, TempV2

sys.path.insert(0, str(ROOT / "scripts"))
from demo_scripts.inject import inject  # noqa: E402
from demo_scripts.schedule import prepare_dense_schedule  # noqa: E402

from beamplanner.catalog import (
    build_catalog, build_day_proposals, catalog_window_trace, day_refined_windows, rank_day_proposals,
)
from beamplanner.config import PROJECT_ROOT, load_equipment
from beamplanner.demo import synthetic_target
from beamplanner.live_event import EventSearch, select_event_window_from_search
from beamplanner.models import Window
from beamplanner.proposals import integration_start
from beamplanner.schedule import preview_proposal

from beamplanner.storage import (
    insert_proposals,
    insert_schedule_version,
    latest_catalog,
    latest_profile,
    latest_schedule,
    list_proposals,
    save_profile,
    session,
    upsert_target,
)
from beamplanner_status import ACTIVE, READY, RESCHEDULED, WITHDRAWN
from beamplanner.utils import parse_iso


PROFILE = load_equipment(PROJECT_ROOT / "configs" / "equipment_demo.toml")


def _window(start: datetime, minutes: int, nearest: datetime) -> Window:
    return Window(
        start=start,
        end=start + timedelta(minutes=minutes),
        max_elevation_deg=45.0,
        min_range_au=0.1,
        coarse_step_s=60,
        refined_step_s=60,
        min_range_at=nearest,
    )


class IntegrationStartTests(unittest.TestCase):
    def setUp(self) -> None:
        self.target = synthetic_target(2)
        self.start = datetime(2030, 1, 1, 8, 0, tzinfo=timezone.utc)
        self.nearest = datetime(2030, 1, 1, 9, 0, tzinfo=timezone.utc)
        self.window = _window(self.start, 120, self.nearest)
        self.now = datetime(2029, 12, 1, tzinfo=timezone.utc)

    def _start(self, schedule_items):
        selected = integration_start(self.window, self.target, PROFILE, 1800, schedule_items, now=self.now)
        return None if selected is None else selected[0]

    def test_puts_midpoint_on_nearest_sample(self):
        self.assertEqual(self._start([]), datetime(2030, 1, 1, 8, 45, tzinfo=timezone.utc))

    def test_moves_after_a_reservation_that_blocks_only_preparation(self):
        reservation = {
            "id": "reservation-1",
            "kind": "reservation",
            "label": "锁定预约",
            "start_utc": "2030-01-01T08:20:00+00:00",
            "end_utc": "2030-01-01T08:40:00+00:00",
            "locked": True,
            "source": "test",
        }
        self.assertEqual(self._start([reservation]), datetime(2030, 1, 1, 8, 48, tzinfo=timezone.utc))

    def test_moves_before_a_reservation_after_the_nearest_sample(self):
        reservation = {
            "id": "reservation-2",
            "kind": "reservation",
            "label": "锁定预约",
            "start_utc": "2030-01-01T09:00:00+00:00",
            "end_utc": "2030-01-01T09:20:00+00:00",
            "locked": True,
            "source": "test",
        }
        self.assertEqual(self._start([reservation]), datetime(2030, 1, 1, 8, 30, tzinfo=timezone.utc))

    def test_keeps_the_only_start_touching_a_reservation_edge(self):
        reservation = {
            "id": "reservation-3",
            "kind": "reservation",
            "label": "锁定预约",
            "start_utc": "2030-01-01T08:30:00+00:00",
            "end_utc": "2030-01-01T10:00:00+00:00",
            "locked": True,
            "source": "test",
        }
        self.assertEqual(self._start([reservation]), datetime(2030, 1, 1, 8, 0, tzinfo=timezone.utc))

    def test_returns_none_when_publication_deadline_has_passed(self):
        late = datetime(2030, 1, 1, 9, 30, tzinfo=timezone.utc)
        self.assertIsNone(integration_start(self.window, self.target, PROFILE, 1800, [], now=late))


class DayProposalReconciliationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = TempV2(target_count=8)
        self.addCleanup(self.temp.cleanup)

    def test_recalculates_with_latest_schedule_and_keeps_published_choice(self):
        with session(self.temp.settings.db_path) as connection:
            workspace = self.temp.workspace
            catalog = latest_catalog(connection, workspace)
            profile = latest_profile(connection, workspace)
            target = synthetic_target(2)
            day = date(2027, 1, 16)
            baseline = latest_schedule(connection, workspace)
            initial = build_day_proposals(
                catalog, profile, target, day, now=PLANNING_FIXTURE_TIME, schedule=baseline,
            )
            insert_proposals(connection, initial)
            self.assertEqual(len(initial), 6)

            second_window = next(
                proposal for proposal in initial
                if proposal["duration_s"] == 300
                and catalog_window_trace(proposal)["refined_window"]["start_utc"] == "2027-01-16T22:46:00+00:00"
            )
            published = {
                "id": "cand-" + second_window["id"],
                "kind": "proposal",
                "label": "已发布候选",
                "start_utc": second_window["start_utc"],
                "end_utc": second_window["end_utc"],
                "locked": False,
                "proposal_id": second_window["id"],
                "setup_seconds": second_window["setup_seconds"],
                "setup_scope": second_window["setup_scope"],
                "source": "proposal",
            }
            blocked = {
                "id": "block-first-window",
                "kind": "reservation",
                "label": "占满第一段",
                "start_utc": "2027-01-16T00:00:00+00:00",
                "end_utc": "2027-01-16T12:00:00+00:00",
                "locked": True,
                "source": "test",
            }
            version = {
                **baseline,
                "id": "sch-test-reconcile",
                "base_version_id": baseline["id"],
                "idempotency_key": "test-reconcile",
                "items": [*baseline["items"], blocked, published],
                "created_at": PLANNING_FIXTURE_TIME.isoformat(),
            }
            insert_schedule_version(connection, version)

            from app.server import _reconcile_day_proposals

            count, replaced, withdrawn = _reconcile_day_proposals(
                connection, workspace, catalog, profile, target, day, now=PLANNING_FIXTURE_TIME,
            )
            self.assertEqual((count, replaced, withdrawn), (2, 2, 3))
            stored = {proposal["id"]: proposal for proposal in list_proposals(connection, workspace)}
            first_window = [
                proposal for proposal in initial
                if catalog_window_trace(proposal)["refined_window"]["start_utc"].startswith("2027-01-16T00:00")
            ]
            self.assertEqual(len(first_window), 3)
            self.assertTrue(all(stored[proposal["id"]]["status"] == WITHDRAWN for proposal in first_window))
            second_others = [proposal for proposal in initial
                             if proposal not in first_window and proposal["id"] != second_window["id"]]
            self.assertEqual(len(second_others), 2)
            self.assertTrue(all(stored[proposal["id"]]["status"] == RESCHEDULED for proposal in second_others))
            self.assertEqual(stored[second_window["id"]]["status"], ACTIVE)
            self.assertEqual(stored[second_window["id"]]["start_utc"], "2027-01-16T22:46:00+00:00")
            self.assertTrue(any(
                item.get("proposal_id") == second_window["id"]
                for item in latest_schedule(connection, workspace)["items"]
            ))


class SynWindowTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = TempV2(target_count=1)
        self.addCleanup(self.temp.cleanup)
        with session(self.temp.settings.db_path) as connection:
            profile = latest_profile(connection, self.temp.workspace)
            profile["station"]["max_range_au"] = 0.26977168247
            target = synthetic_target(51)
            catalog = build_catalog(
                workspace_id=self.temp.workspace,
                profile=profile,
                targets=[target],
                start=parse_iso("2027-01-01T00:00:00Z"),
                end=parse_iso("2028-01-01T00:00:00Z"),
                parent=None,
                change_reason="SYN-052 两段窗口",
                coarse_step_s=3600,
                refine_step_s=60,
            )
        self.profile = profile
        self.target = target
        self.catalog = catalog
        self.day = date(2027, 3, 12)
        self.now = parse_iso("2026-12-01T00:00:00Z")

    def _proposals(self):
        return build_day_proposals(self.catalog, self.profile, self.target, self.day,
                                   now=self.now, schedule=None)

    def _segments(self, proposals):
        segments = {}
        for proposal in proposals:
            refined = catalog_window_trace(proposal)["refined_window"]
            segments.setdefault((refined["start_utc"], refined["end_utc"]), refined["window_id"])
        return segments

    def test_day_keeps_both_visible_segments_and_the_gap(self):
        segments = self._segments(self._proposals())
        expected = (
            ("2027-03-12T11:28:00Z", "2027-03-12T14:27:00Z"),
            ("2027-03-12T14:57:00Z", "2027-03-12T21:32:00Z"),
        )
        for start, end in expected:
            self.assertTrue(any(
                abs(parse_iso(window_start) - parse_iso(start)) <= timedelta(minutes=2)
                and abs(parse_iso(window_end) - parse_iso(end)) <= timedelta(minutes=2)
                for window_start, window_end in segments
            ), (start, end))
        gap = parse_iso("2027-03-12T14:30:00Z")
        self.assertFalse(any(
            parse_iso(window_start) < gap < parse_iso(window_end) for window_start, window_end in segments
        ))

    def test_segments_produce_distinct_stable_candidates(self):
        proposals = self._proposals()
        by_segment = {}
        for proposal in proposals:
            refined = catalog_window_trace(proposal)["refined_window"]
            by_segment.setdefault((refined["start_utc"], refined["end_utc"]), []).append(proposal)
        first = next(items for key, items in by_segment.items() if key[0].startswith("2027-03-12T11:2"))
        second = next(items for key, items in by_segment.items() if key[0].startswith("2027-03-12T14:5"))
        first_300 = next(item for item in first if item["duration_s"] == 300)
        second_300 = next(item for item in second if item["duration_s"] == 300)
        self.assertNotEqual(first_300["id"], second_300["id"])
        self.assertNotEqual(catalog_window_trace(first_300)["refined_window"]["window_id"],
                            catalog_window_trace(second_300)["refined_window"]["window_id"])
        for proposal in (first_300, second_300):
            refined = catalog_window_trace(proposal)["refined_window"]
            self.assertGreaterEqual(parse_iso(proposal["start_utc"]), parse_iso(refined["start_utc"]))
            self.assertLessEqual(parse_iso(proposal["end_utc"]), parse_iso(refined["end_utc"]))
        self.assertEqual(
            {proposal["id"] for proposal in proposals},
            {proposal["id"] for proposal in self._proposals()},
        )

    def test_ranking_keeps_each_segments_durations_together(self):
        ranked = rank_day_proposals(self._proposals(), self.catalog)
        windows = []
        for proposal in ranked:
            window_id = catalog_window_trace(proposal)["refined_window"]["window_id"]
            if not windows or windows[-1] != window_id:
                windows.append(window_id)
        self.assertEqual(len(windows), len(set(windows)))
        for window_id in set(windows):
            durations = [proposal["duration_s"] for proposal in ranked
                         if catalog_window_trace(proposal)["refined_window"]["window_id"] == window_id]
            self.assertEqual(durations, sorted(durations))


    def test_date_browser_uses_refined_segments(self):
        from app.ui.pages.catalog import _date_browser

        refined = [
            {**window.as_dict(), "target_id": self.target["id"], "opportunity_id": source_id}
            for source_id, window in day_refined_windows(
                self.catalog, self.profile, self.target, self.day)
        ]
        ctx = {
            "catalog": self.catalog,
            "catalog_targets": {self.target["id"]: {"name": self.target["name"], "dates": {self.day}}},
            "catalog_day_windows": {self.target["id"]: refined},
            "day": self.day,
        }
        params = {"workspace": self.temp.workspace, "catalog": self.catalog["id"]}
        html = _date_browser(
            ctx, params, (date(2027, 1, 1), date(2027, 12, 31)), self.catalog["opportunities"],
        )
        times = re.findall(r'class="cat-daily-time"[^>]*>([^<]+)<', html)
        self.assertTrue(any(value.startswith("11:28") for value in times))
        self.assertTrue(any(value.startswith("14:27") for value in times))
        self.assertTrue(any(value.startswith("14:57") for value in times))
        self.assertTrue(any(value.startswith("21:32") for value in times))

    def test_target_chart_uses_refined_segments(self):
        from app.ui.pages.catalog import _target_browser

        refined = [
            {**window.as_dict(), "target_id": self.target["id"], "opportunity_id": source_id}
            for source_id, window in day_refined_windows(
                self.catalog, self.profile, self.target, self.day)
        ]
        ctx = {
            "catalog": self.catalog,
            "catalog_targets": {self.target["id"]: {"name": self.target["name"], "dates": {self.day}}},
            "catalog_day_windows": {self.target["id"]: refined},
            "day": self.day,
        }
        params = {
            "workspace": self.temp.workspace, "catalog": self.catalog["id"],
            "target": self.target["id"], "mode": "target", "q": "", "day": self.day.isoformat(),
            "chart_month": "",
        }
        html = _target_browser(
            ctx, params, (date(2027, 1, 1), date(2027, 12, 31)),
            [date(2027, 3, 1)], self.catalog["opportunities"],
        )
        series = json.loads(re.search(r'data-series="([^"]+)"', html)[1])
        day_index = (self.day - date(2027, 1, 1)).days
        self.assertEqual(series[day_index], [[0, 34380], [41280, 52020], [53820, 77520]])

    def test_server_context_builds_refined_day_windows(self):
        from app.server import _catalog_results_context
        from app.ui.pages.catalog import render_results

        with session(self.temp.settings.db_path) as connection:
            save_profile(connection, self.temp.workspace, self.profile)
            upsert_target(connection, self.target)
            connection.commit()
            ctx = _catalog_results_context(
                connection, self.catalog,
                {"mode": ["target"], "target": [self.target["id"]], "day": [self.day.isoformat()]},
            )
        windows = ctx["catalog_day_windows"][self.target["id"]]
        starts = [window["start_utc"] for window in windows]
        self.assertTrue(any(value.startswith("2027-03-12T11:28") for value in starts))
        self.assertTrue(any(value.startswith("2027-03-12T14:57") for value in starts))
        table = render_results({**ctx, "catalog": self.catalog, "workspace": {"id": self.temp.workspace},
                                "view": "windows", "mode": "target"})
        self.assertIn("11:28–14:27", table)
        self.assertIn("14:57–21:32", table)
        self.assertNotIn("11:28–21:32", table)

    def test_target_chart_keeps_adjacent_cross_midnight_segments(self):
        from app.ui.pages.catalog import _target_browser

        target_id = self.target["id"]
        day = date(2027, 1, 16)
        cross = {
            "target_id": target_id,
            "opportunity_id": "cross-midnight",
            "start_utc": "2027-01-15T23:00:00+00:00",
            "end_utc": "2027-01-17T12:00:00+00:00",
            "coarse_step_s": 3600,
            "min_range_au": 0.1,
            "max_elevation_deg": 40,
        }
        refined = [{
            **Window(datetime(2027, 1, 16, 8, tzinfo=timezone.utc),
                     datetime(2027, 1, 16, 10, tzinfo=timezone.utc),
                     40, 0.1, 60, refined_step_s=60).as_dict(),
            "target_id": target_id,
            "opportunity_id": "cross-midnight",
        }]
        ctx = {
            "catalog": self.catalog,
            "catalog_targets": {target_id: {
                "name": self.target["name"],
                "dates": {date(2027, 1, 15), day, date(2027, 1, 17)},
            }},
            "catalog_day_windows": {target_id: refined},
            "day": day,
        }
        params = {
            "workspace": self.temp.workspace, "catalog": self.catalog["id"],
            "target": target_id, "mode": "target", "q": "", "day": day.isoformat(),
            "chart_month": "",
        }
        html = _target_browser(
            ctx, params, (date(2027, 1, 15), date(2027, 1, 17)),
            [date(2027, 1, 1)], [cross],
        )
        self.assertIn("82800", html)
        self.assertIn("43200", html)

    def test_date_browser_counts_only_targets_with_refined_segments(self):
        from app.ui.pages.catalog import _date_browser

        target_id = self.target["id"]
        day = date(2027, 3, 12)
        ctx = {
            "catalog": self.catalog,
            "catalog_targets": {target_id: {"name": self.target["name"], "dates": {day}}},
            "catalog_day_windows": {target_id: []},
            "day": day,
        }
        params = {"workspace": self.temp.workspace, "catalog": self.catalog["id"], "mode": "day"}
        html = _date_browser(
            ctx, params, (date(2027, 1, 1), date(2027, 12, 31)), self.catalog["opportunities"],
        )
        self.assertIn("0 个可见目标", html)
        self.assertNotIn("规划该目标", html)


class DemoXa1ConflictTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = TempV2(target_count=3)
        self.addCleanup(self.temp.cleanup)

    def test_injected_xa1_keeps_fixed_conflict_preview(self):
        with session(self.temp.settings.db_path) as connection:
            profile = latest_profile(connection, self.temp.workspace)
            prepare_dense_schedule(connection, self.temp.workspace, profile, per_month=8)
            connection.commit()
            payload = inject(connection, self.temp.workspace, profile, "demo-xa1")
            connection.commit()
            self.assertEqual(payload["result"]["notifications"], 1)
            self.assertGreater(len(payload["proposals"]), 0)
            proposal = next(item for item in payload["proposals"] if item["duration_s"] == 300)
            self.assertTrue(proposal["start_utc"].startswith("2027-01-29T21:10:00"))
            preview = preview_proposal(
                connection, workspace_id=self.temp.workspace, profile=profile,
                proposal=proposal, base_version=latest_schedule(connection, self.temp.workspace),
                actor=self.temp.user["id"],
            )
            removed = {item["item"]["id"] for item in preview["diff"]["removed"]}
            self.assertIn("dense-task-conflict", removed)
            self.assertNotIn("dense-reservation-1", removed)
            self.assertEqual(preview["status"], READY)


class SegmentOrderingTests(unittest.TestCase):
    def test_checks_all_refined_segments_by_distance(self):
        target = synthetic_target(2)
        start = datetime(2030, 1, 1, 8, tzinfo=timezone.utc)
        long = Window(
            start, start + timedelta(minutes=120), 30.0, 0.3, 60,
            refined_step_s=60, min_range_at=start + timedelta(minutes=30),
        )
        short = Window(
            start + timedelta(hours=3), start + timedelta(hours=3, minutes=40),
            40.0, 0.1, 60, refined_step_s=60,
            min_range_at=start + timedelta(hours=3, minutes=5),
        )
        coarse = Window(start, start + timedelta(hours=4), 40.0, 0.4, 3600)
        search = EventSearch(start, start + timedelta(hours=4), 3600, 60)
        with patch("beamplanner.live_event.coarse_windows", return_value=[coarse]), \
                patch("beamplanner.live_event.refine_windows", return_value=[long, short]):
            window, start, note, requires_preview = select_event_window_from_search(
                target, PROFILE, search, schedule_items=[],
                now=datetime(2029, 12, 1, tzinfo=timezone.utc),
            )
        self.assertEqual(note, "")
        self.assertFalse(requires_preview)
        self.assertEqual(window.start, short.start)

    def test_published_observation_blocks_adjustable_fallback(self):
        target = synthetic_target(2)
        start = datetime(2030, 1, 1, 8, tzinfo=timezone.utc)
        end = start + timedelta(minutes=20)
        segment = Window(start, end, 40.0, 0.1, 60, refined_step_s=60,
                         min_range_at=start + timedelta(minutes=10))
        coarse = Window(start, end, 40.0, 0.1, 3600)
        search = EventSearch(start, end, 3600, 60)
        published = {
            "id": "published",
            "kind": "proposal",
            "label": "已发布观测",
            "start_utc": start.isoformat(),
            "end_utc": end.isoformat(),
            "locked": False,
            "proposal_id": "other",
            "setup_seconds": 0,
            "source": "proposal",
        }
        with patch("beamplanner.live_event.coarse_windows", return_value=[coarse]), \
                patch("beamplanner.live_event.refine_windows", return_value=[segment]):
            window, start, note, requires_preview = select_event_window_from_search(
                target, PROFILE, search, schedule_items=[published],
                now=datetime(2029, 12, 1, tzinfo=timezone.utc),
            )
        self.assertNotEqual(note, "")
        self.assertFalse(requires_preview)

    def test_adjustable_fallback_keeps_searching_within_window(self):
        profile = {
            **PROFILE,
            "constraints": {**PROFILE["constraints"], "setup_seconds": 0},
        }
        target = synthetic_target(2)
        start = datetime(2030, 1, 1, 18, tzinfo=timezone.utc)
        end = start + timedelta(minutes=15)
        segment = Window(start, end, 40.0, 0.1, 60, refined_step_s=60,
                         min_range_at=start + timedelta(minutes=5))
        coarse = Window(start, end, 40.0, 0.1, 3600)
        search = EventSearch(start, end, 3600, 60)
        published = {
            "id": "published",
            "kind": "proposal",
            "label": "已发布观测",
            "start_utc": start.isoformat(),
            "end_utc": (start + timedelta(minutes=10)).isoformat(),
            "locked": False,
            "proposal_id": "other",
            "setup_seconds": 0,
            "source": "proposal",
        }
        adjustable = {
            "id": "adjustable",
            "kind": "task",
            "label": "可调整任务",
            "start_utc": (start + timedelta(minutes=10)).isoformat(),
            "end_utc": end.isoformat(),
            "locked": False,
            "source": "test",
        }
        with patch("beamplanner.live_event.coarse_windows", return_value=[coarse]), \
                patch("beamplanner.live_event.refine_windows", return_value=[segment]):
            window, start, note, requires_preview = select_event_window_from_search(
                target, profile, search, schedule_items=[published, adjustable],
                now=datetime(2029, 12, 1, tzinfo=timezone.utc),
            )
        self.assertEqual(note, "")
        self.assertTrue(requires_preview)
        self.assertEqual(start.isoformat(), "2030-01-01T18:10:00+00:00")

    def test_preparation_only_task_retries_other_start(self):
        target = synthetic_target(2)
        start = datetime(2030, 1, 1, 18, tzinfo=timezone.utc)
        end = start + timedelta(minutes=20)
        segment = Window(start, end, 40.0, 0.1, 60, refined_step_s=60, min_range_at=start)
        coarse = Window(start, end, 40.0, 0.1, 3600)
        search = EventSearch(start, end, 3600, 60)
        preparation = {
            "id": "preparation-only",
            "kind": "task",
            "label": "前一项任务",
            "start_utc": (start - timedelta(minutes=5)).isoformat(),
            "end_utc": (start - timedelta(minutes=2)).isoformat(),
            "locked": False,
            "source": "test",
        }
        adjustable = {
            "id": "adjustable-later",
            "kind": "task",
            "label": "后一项可调整任务",
            "start_utc": (start + timedelta(minutes=8)).isoformat(),
            "end_utc": (start + timedelta(minutes=13)).isoformat(),
            "locked": False,
            "source": "test",
        }
        with patch("beamplanner.live_event.coarse_windows", return_value=[coarse]), \
                patch("beamplanner.live_event.refine_windows", return_value=[segment]):
            window, start, note, requires_preview = select_event_window_from_search(
                target, PROFILE, search,
                schedule_items=[preparation, adjustable],
                now=datetime(2029, 12, 1, tzinfo=timezone.utc),
            )
        self.assertEqual(note, "")
        self.assertTrue(requires_preview)
        self.assertEqual(start.isoformat(), "2030-01-01T18:06:00+00:00")


if __name__ == "__main__":
    unittest.main()

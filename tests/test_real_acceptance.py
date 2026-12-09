"""用离线 JPL 快照验收真实接近事件的窗口选择。"""

from __future__ import annotations

import copy
import json
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from tests.support import ROOT, TempV2  # noqa: F401

from app.equipment_edit import save_equipment_edit
from app.equipment_fields import FIELDS
from beamplanner.ephemeris import coarse_windows, refine_windows
from beamplanner.demo import synthetic_target
from beamplanner.events import ingest_event, reconcile_event_proposals
from beamplanner.live_event import (
    EventSearch, build_event_from_target, select_real_event_window, select_event_window,
)
from beamplanner.models import Window
from beamplanner.proposals import setup_plan
from beamplanner.sources import parse_cad_rows, parse_sbdb_target
from beamplanner.schedule import preview_proposal, validate_items
from beamplanner.storage import (
    get_event, insert_schedule_version, latest_profile, latest_schedule, list_proposals, save_profile, session,
)
from beamplanner.utils import iso, parse_iso
from beamplanner_status import (
    ACTIVE, DUPLICATE, PROFILE_CHANGED, READY, RESCHEDULED, WITHDRAWN,
)

FIXTURE_DIR = Path(__file__).resolve().parent / "fixtures" / "jpl"


def _load(name: str) -> dict:
    return json.loads((FIXTURE_DIR / name).read_text(encoding="utf-8"))


class RealAcceptanceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.manifest = _load("manifest.json")
        cls.profile = _load("profile_demo1.json")
        cls.cad = _load("cad_2027.json")

    def target(self, designation: str) -> dict:
        return parse_sbdb_target(
            _load(f"sbdb_{designation.lower().replace(' ', '_')}.json"),
            designation=designation,
            snapshot_id=1,
            source_url="fixture",
        )

    def assert_window(self, window, expected, *, minutes: int = 2, range_tolerance: float = 0.001) -> None:
        self.assertLess(
            abs(window.start - parse_iso(expected["window_start_utc"])), timedelta(minutes=minutes),
        )
        self.assertLess(
            abs(window.end - parse_iso(expected["window_end_utc"])), timedelta(minutes=minutes),
        )
        self.assertAlmostEqual(window.min_range_au, expected["min_range_au"], delta=range_tolerance)

    def search(self, anchor: str, days: int) -> EventSearch:
        center = parse_iso(anchor)
        return EventSearch(center - timedelta(days=days), center + timedelta(days=days), 3600, 60)

    def test_218017_uses_closest_approach_window_at_15_degrees(self):
        sample = self.manifest["samples"]["218017"]
        window, note = select_event_window(
            self.target("218017"), self.profile, self.search(sample["anchor_utc"], 14),
            distance_first=True, now=parse_iso("2027-04-08T00:00:00Z"),
        )
        self.assertEqual(note, "")
        self.assert_window(window, sample["window_15"])

    def test_218017_moves_to_20_degree_window_after_device_edit(self):
        sample = self.manifest["samples"]["218017"]
        profile = copy.deepcopy(self.profile)
        profile["station"]["min_elevation_deg"] = 20
        window, note = select_event_window(
            self.target("218017"), profile, self.search(sample["anchor_utc"], 14),
            distance_first=True, now=parse_iso("2027-04-08T00:00:00Z"),
        )
        self.assertEqual(note, "")
        self.assert_window(window, sample["window_20"])

    def test_7341_respects_publication_deadline(self):
        sample = self.manifest["samples"]["7341"]
        search = self.search(sample["anchor_utc"], 14)
        same_day, note = select_event_window(
            self.target("7341"), self.profile, search,
            distance_first=True, now=parse_iso("2027-01-22T00:00:00Z"),
        )
        self.assertEqual(note, "")
        self.assert_window(same_day, sample["window_15_same_day"])
        next_day, note = select_event_window(
            self.target("7341"), self.profile, search,
            distance_first=True, now=parse_iso("2027-01-22T12:00:00Z"),
        )
        self.assertEqual(note, "")
        self.assert_window(next_day, sample["window_15_next_day"])

    def test_462238_needs_the_expanded_search_range(self):
        sample = self.manifest["samples"]["462238"]
        _, narrow = select_event_window(
            self.target("462238"), self.profile, self.search(sample["anchor_utc"], 14),
            distance_first=True, now=parse_iso("2027-03-24T00:00:00Z"),
        )
        self.assertIn("无可见窗口", narrow)
        expanded, note = select_event_window(
            self.target("462238"), self.profile, self.search(sample["anchor_utc"], 60),
            distance_first=True, now=parse_iso("2027-03-24T00:00:00Z"),
        )
        self.assertEqual(note, "")
        self.assert_window(expanded, sample["window_15_expanded"])

    def test_2020_lv_keeps_the_closer_approach_row(self):
        rows = parse_cad_rows(self.cad)
        row = next(item for item in rows if item["designation"] == "2020 LV")
        self.assertAlmostEqual(row["distance_au"], 0.022706, places=5)


class RealEquipmentReassessmentTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = TempV2(target_count=2)
        self.addCleanup(self.temp.cleanup)
        self.manifest = _load("manifest.json")
        self.profile = _load("profile_demo1.json")
        self.actor = self.temp.user["id"]
        self.target = parse_sbdb_target(
            _load("sbdb_218017.json"), designation="218017", snapshot_id=1, source_url="fixture")
        cad = _load("cad_2027.json")
        row = next(item for item in parse_cad_rows(cad) if item["designation"] == "218017")
        self.target["physical"]["diameter_km"] = row["diameter_km"]
        self.target["data_nature"] = "jpl_cad+sbdb"
        sample = self.manifest["samples"]["218017"]
        self.anchor_at = parse_iso(sample["anchor_utc"])
        self.anchor = {
            "tdb_jd": sample["anchor_tdb_jd"],
            "utc": sample["anchor_utc"],
            "distance_au": sample["anchor_distance_au"],
        }
        self.source_refs = {
            "cad_sha256": "fixture-cad",
            "sbdb_sha256": "fixture-sbdb",
            "cad_snapshot_id": 1,
            "sbdb_snapshot_id": 1,
        }

    def _event(self, *, days: int = 14, max_days: int | None = None) -> dict:
        event = build_event_from_target(
            self.target,
            iso(self.anchor_at - timedelta(days=days)),
            iso(self.anchor_at + timedelta(days=days)),
            coarse_step_s=3600,
            refine_step_s=60,
            source="jpl_cad+sbdb",
            license_text="JPL SSD API 使用政策",
            data_nature="jpl_cad+sbdb",
            is_synthetic=False,
        )
        event["search"]["cad_anchor"] = self.anchor
        event["search"]["cad_search"] = {
            "first_days": days,
            "max_days": days if max_days is None else max_days,
        }
        event["source_refs"] = {**self.source_refs}
        return event

    def test_real_event_retains_window_without_a_supported_measurement_method(self):
        self.profile["constraints"]["supported_methods"] = ["imaging"]
        with session(self.temp.settings.db_path) as connection:
            save_profile(connection, self.temp.workspace, self.profile)
            result = ingest_event(connection, workspace_id=self.temp.workspace,
                                  profile=self.profile, event=self._event(), backfill=True)
            self.assertEqual(result["proposals"], 0)
            self.assertIn("设备未配置测距/测速方式", result["assessment_note"])
            saved = get_event(connection, self.temp.workspace, result["event_id"])["payload"]
            self.assertTrue(saved["assessment_window"]["start_utc"].startswith("2027-04-10"))

    def test_equipment_edit_reassesses_with_cad_anchor_and_invalidates_old(self):
        with session(self.temp.settings.db_path) as connection:
            save_profile(connection, self.temp.workspace, self.profile)
            connection.commit()
            profile = latest_profile(connection, self.temp.workspace)
            self.assertEqual(profile["station"]["min_elevation_deg"], 15)
            result = ingest_event(
                connection, workspace_id=self.temp.workspace, profile=profile,
                event=self._event(), backfill=True,
            )
            connection.commit()
            self.assertGreater(result["proposals"], 0)
            first_ids = {
                proposal["id"]
                for proposal in list_proposals(connection, self.temp.workspace, event_id=result["event_id"])
            }
            first_payload = get_event(connection, self.temp.workspace, result["event_id"])["payload"]
            self.assertTrue(first_payload["assessment_window"]["start_utc"].startswith("2027-04-10"))
            form = {field.name: field.input_value(profile) for field in FIELDS}
            updated = save_equipment_edit(
                connection, self.temp.workspace, profile["identity"]["version"],
                {**form, "min_elevation_deg": "20"}, self.actor,
            )
            connection.commit()
            self.assertEqual(updated["station"]["min_elevation_deg"], 20)
            payload = get_event(connection, self.temp.workspace, result["event_id"])["payload"]
            self.assertTrue(payload["assessment_window"]["start_utc"].startswith("2027-04-14"))
            self.assertEqual(payload["search"]["cad_anchor"], self.anchor)
            self.assertEqual(payload["source_refs"], self.source_refs)
            after = list_proposals(connection, self.temp.workspace, event_id=result["event_id"])
            self.assertTrue(any(item["id"] in first_ids and item["status"] == PROFILE_CHANGED for item in after))
            self.assertTrue(any(item["id"] not in first_ids and item["status"] == ACTIVE for item in after))


    def test_different_cad_snapshot_is_rejected(self):
        with session(self.temp.settings.db_path) as connection:
            save_profile(connection, self.temp.workspace, self.profile)
            connection.commit()
            profile = latest_profile(connection, self.temp.workspace)
            first = ingest_event(
                connection, workspace_id=self.temp.workspace, profile=profile,
                event=self._event(), backfill=True,
            )
            connection.commit()
            self.assertGreater(first["proposals"], 0)
            changed = self._event()
            changed["search"]["cad_anchor"] = {
                **self.anchor, "distance_au": self.anchor["distance_au"] + 0.01,
            }
            with self.assertRaisesRegex(ValueError, "不同 CAD 或 SBDB 快照"):
                ingest_event(
                    connection, workspace_id=self.temp.workspace, profile=profile,
                    event=changed, backfill=True,
                )

    def _install_schedule(self, connection, profile, items):
        baseline = latest_schedule(connection, self.temp.workspace)
        merged = [*baseline["items"], *items]
        insert_schedule_version(connection, {
            **baseline,
            "id": "test-schedule",
            "base_version_id": baseline["id"],
            "idempotency_key": "test-schedule",
            "items": merged,
            "validation": validate_items(merged, profile),
            "diff": {"added": items, "removed": [], "kept": baseline["items"],
                     "moved": [], "unschedulable": []},
            "created_at": "2027-01-02T00:00:00+00:00",
        })

    def test_reassessment_respects_saved_search_limit(self):
        with session(self.temp.settings.db_path) as connection:
            save_profile(connection, self.temp.workspace, self.profile)
            connection.commit()
            profile = latest_profile(connection, self.temp.workspace)
            result = ingest_event(
                connection, workspace_id=self.temp.workspace, profile=profile,
                event=self._event(days=4), backfill=True,
            )
            connection.commit()
            self.assertGreater(result["proposals"], 0)
            before = get_event(connection, self.temp.workspace, result["event_id"])["payload"]
            self.assertEqual(before["search"]["cad_search"], {"first_days": 4, "max_days": 4})
            self.assertEqual(
                (parse_iso(before["search"]["end_utc"]) - parse_iso(before["search"]["start_utc"])).days, 8,
            )
            form = {field.name: field.input_value(profile) for field in FIELDS}
            save_equipment_edit(
                connection, self.temp.workspace, profile["identity"]["version"],
                {**form, "min_elevation_deg": "20"}, self.actor,
            )
            connection.commit()
            after = get_event(connection, self.temp.workspace, result["event_id"])["payload"]
            self.assertEqual(after["search"]["cad_search"], {"first_days": 4, "max_days": 4})
            self.assertEqual(
                (parse_iso(after["search"]["end_utc"]) - parse_iso(after["search"]["start_utc"])).days, 8,
            )
            window = after.get("assessment_window")
            self.assertTrue(window is None or not window["start_utc"].startswith("2027-04-14"))
            self.assertFalse(any(
                proposal["status"] == ACTIVE
                for proposal in list_proposals(connection, self.temp.workspace, event_id=result["event_id"])
            ))

    def test_adjustable_task_conflict_reaches_preview(self):
        with session(self.temp.settings.db_path) as connection:
            save_profile(connection, self.temp.workspace, self.profile)
            connection.commit()
            profile = latest_profile(connection, self.temp.workspace)
            self._install_schedule(connection, profile, [{
                "id": "adjustable-window-task",
                "kind": "task",
                "label": "可调整任务",
                "start_utc": "2027-04-10T00:00:00+00:00",
                "end_utc": "2027-04-12T06:00:00+00:00",
                "locked": False,
                "source": "test",
            }])
            connection.commit()
            result = ingest_event(
                connection, workspace_id=self.temp.workspace, profile=profile,
                event=self._event(days=4), backfill=True,
            )
            connection.commit()
            self.assertGreater(result["proposals"], 0)
            payload = get_event(connection, self.temp.workspace, result["event_id"])["payload"]
            self.assertEqual(payload["assessment_window"]["start_utc"][:10], "2027-04-10")
            self.assertIn("可调整任务", payload["assessment_note"])
            proposal = next(
                item for item in list_proposals(connection, self.temp.workspace, event_id=result["event_id"])
                if item["duration_s"] == 300
            )
            preview = preview_proposal(
                connection, workspace_id=self.temp.workspace, profile=profile,
                proposal=proposal, base_version=latest_schedule(connection, self.temp.workspace),
                actor=self.actor,
            )
            removed = {row["item"]["id"] for row in preview["diff"]["removed"]}
            self.assertIn("adjustable-window-task", removed)

    def test_different_sbdb_snapshot_is_rejected(self):
        with session(self.temp.settings.db_path) as connection:
            save_profile(connection, self.temp.workspace, self.profile)
            connection.commit()
            profile = latest_profile(connection, self.temp.workspace)
            first = ingest_event(
                connection, workspace_id=self.temp.workspace, profile=profile,
                event=self._event(), backfill=True,
            )
            connection.commit()
            self.assertGreater(first["proposals"], 0)
            changed = self._event()
            changed["source_refs"] = {**self.source_refs, "sbdb_sha256": "other-sbdb"}
            with self.assertRaisesRegex(ValueError, "不同 CAD 或 SBDB 快照"):
                ingest_event(
                    connection, workspace_id=self.temp.workspace, profile=profile,
                    event=changed, backfill=True,
                )

    def test_same_content_with_new_snapshot_row_is_duplicate(self):
        with session(self.temp.settings.db_path) as connection:
            save_profile(connection, self.temp.workspace, self.profile)
            connection.commit()
            profile = latest_profile(connection, self.temp.workspace)
            first = ingest_event(
                connection, workspace_id=self.temp.workspace, profile=profile,
                event=self._event(), backfill=True,
            )
            connection.commit()
            self.assertNotEqual(first["status"], DUPLICATE)
            repeated = self._event()
            repeated["source_refs"]["sbdb_snapshot_id"] = 2
            second = ingest_event(
                connection, workspace_id=self.temp.workspace, profile=profile,
                event=repeated, backfill=True,
            )
            connection.commit()
            self.assertEqual(second["status"], DUPLICATE)
            self.assertEqual(second["event_id"], first["event_id"])

    def _block_all_real_windows(self, connection, profile):
        self._install_schedule(connection, profile, [{
            "id": "block-real-windows",
            "kind": "reservation",
            "label": "停机",
            "start_utc": "2027-04-08T00:00:00+00:00",
            "end_utc": "2027-06-10T00:00:00+00:00",
            "locked": True,
            "source": "test",
        }])

    def test_same_event_is_duplicate_when_schedule_blocks_replanning(self):
        with session(self.temp.settings.db_path) as connection:
            save_profile(connection, self.temp.workspace, self.profile)
            connection.commit()
            profile = latest_profile(connection, self.temp.workspace)
            first = ingest_event(
                connection, workspace_id=self.temp.workspace, profile=profile,
                event=self._event(days=4), backfill=True,
            )
            connection.commit()
            self.assertGreater(first["proposals"], 0)
            self._block_all_real_windows(connection, profile)
            connection.commit()
            second = ingest_event(
                connection, workspace_id=self.temp.workspace, profile=profile,
                event=self._event(days=4), backfill=True,
            )
            connection.commit()
            self.assertEqual(second["status"], DUPLICATE)
            self.assertEqual(second["event_id"], first["event_id"])

    def test_reconcile_withdraws_blocked_event_candidates(self):
        with session(self.temp.settings.db_path) as connection:
            save_profile(connection, self.temp.workspace, self.profile)
            connection.commit()
            profile = latest_profile(connection, self.temp.workspace)
            first = ingest_event(
                connection, workspace_id=self.temp.workspace, profile=profile,
                event=self._event(), backfill=True,
            )
            connection.commit()
            old = list_proposals(connection, self.temp.workspace, event_id=first["event_id"])
            self.assertGreater(len(old), 0)
            self._block_all_real_windows(connection, profile)
            connection.commit()
            created, _, withdrawn, _ = reconcile_event_proposals(
                connection=connection, workspace_id=self.temp.workspace,
                event_id=first["event_id"], profile=profile,
            )
            connection.commit()
            self.assertEqual(created, 0)
            self.assertGreater(withdrawn, 0)
            stored = {
                proposal["id"]: proposal
                for proposal in list_proposals(connection, self.temp.workspace, event_id=first["event_id"])
            }
            self.assertTrue(all(stored[proposal["id"]]["status"] == WITHDRAWN for proposal in old))

    def test_reconcile_replaces_event_candidates_across_windows(self):
        with session(self.temp.settings.db_path) as connection:
            save_profile(connection, self.temp.workspace, self.profile)
            connection.commit()
            profile = latest_profile(connection, self.temp.workspace)
            first = ingest_event(
                connection, workspace_id=self.temp.workspace, profile=profile,
                event=self._event(), backfill=True,
            )
            connection.commit()
            old = list_proposals(connection, self.temp.workspace, event_id=first["event_id"])
            self.assertGreater(len(old), 0)
            self._install_schedule(connection, profile, [{
                "id": "block-first-approach",
                "kind": "reservation",
                "label": "停机",
                "start_utc": "2027-04-10T00:00:00+00:00",
                "end_utc": "2027-04-11T00:00:00+00:00",
                "locked": True,
                "source": "test",
            }])
            connection.commit()
            created, replaced, withdrawn, _ = reconcile_event_proposals(
                connection=connection, workspace_id=self.temp.workspace,
                event_id=first["event_id"], profile=profile,
            )
            connection.commit()
            self.assertGreater(created, 0)
            self.assertGreater(replaced, 0)
            self.assertEqual(withdrawn, 0)
            stored = {
                proposal["id"]: proposal
                for proposal in list_proposals(connection, self.temp.workspace, event_id=first["event_id"])
            }
            self.assertTrue(all(stored[proposal["id"]]["status"] == RESCHEDULED for proposal in old))


class RealBaselineComparisonTests(unittest.TestCase):
    def test_ten_frozen_targets_compare_old_and_new_selection(self):
        manifest = _load("manifest.json")
        profile = _load("profile_demo1.json")
        rows = {row["designation"]: row for row in parse_cad_rows(_load("cad_2027.json"))}
        now = parse_iso("2026-12-01T00:00:00Z")
        epoch = datetime(2000, 1, 1, 12, tzinfo=timezone.utc)
        cases = []
        for designation in manifest["baseline_targets"]:
            row = rows.get(designation)
            if row is None or row["tdb_jd"] is None:
                continue
            target = parse_sbdb_target(
                _load(f"sbdb_{designation.lower().replace(' ', '_')}.json"),
                designation=designation, snapshot_id=1, source_url="fixture",
            )
            anchor = epoch + timedelta(days=row["tdb_jd"] - 2451545.0) - timedelta(seconds=69.184)
            cases.append((designation, target, anchor))

        def new_run():
            result = {}
            for designation, target, anchor in cases:
                _, window, _, note, _ = select_real_event_window(
                    target, profile, anchor,
                    first_days=14, max_days=60, coarse_step_s=3600, refine_step_s=60,
                    schedule_items=[], now=now,
                )
                result[designation] = (
                    None if window is None or note
                    else (window.start.isoformat(), round(window.min_range_au, 6))
                )
            return result

        def old_run():
            result = {}
            for designation, target, anchor in cases:
                setup_seconds, scope = setup_plan(profile, target)
                required = 300 + (setup_seconds if scope == "window" else 0)
                window = None
                for days in (60,):
                    search = EventSearch(
                        anchor - timedelta(days=days), anchor + timedelta(days=days), 3600, 60,
                    )
                    for coarse in sorted(
                        coarse_windows(target, profile, search.start, search.end, 3600),
                        key=lambda item: (-item.max_elevation_deg, item.min_range_au, item.start),
                    ):
                        refined = refine_windows(
                            coarse, target, profile, search.start, search.end, 60,
                        )
                        if not refined:
                            continue
                        candidate = refined[0]
                        if (candidate.end - candidate.start).total_seconds() >= required:
                            window = candidate
                            break
                    if window is not None:
                        break
                result[designation] = (
                    None if window is None
                    else (window.start.isoformat(), round(window.min_range_au, 6))
                )
            return result

        started = time.perf_counter()
        old = old_run()
        old_elapsed = time.perf_counter() - started
        started = time.perf_counter()
        new = new_run()
        new_elapsed = time.perf_counter() - started
        old_available = sum(value is not None for value in old.values())
        new_available = sum(value is not None for value in new.values())
        self.assertEqual(len(new), len(cases))
        self.assertGreaterEqual(new_available, old_available)
        date_delta_days = {}
        for designation, old_value in old.items():
            new_value = new.get(designation)
            if old_value is None:
                continue
            self.assertIsNotNone(new_value)
            self.assertLessEqual(new_value[1], old_value[1] + 1e-9)
            date_delta_days[designation] = round(
                abs((parse_iso(new_value[0]) - parse_iso(old_value[0])).total_seconds()) / 86400, 3,
            )
        print({
            "old_seconds": round(old_elapsed, 3),
            "new_seconds": round(new_elapsed, 3),
            "old_available": old_available,
            "new_available": new_available,
            "date_delta_days": date_delta_days,
            "distance_au": {
                key: {"old": old[key][1] if old.get(key) else None, "new": value[1]}
                for key, value in new.items() if value is not None
            },
        })


class RealExpandedSearchTests(unittest.TestCase):
    def test_locked_near_window_expands_to_later_window(self):
        profile = _load("profile_demo1.json")
        sample = _load("manifest.json")["samples"]["218017"]
        anchor = parse_iso(sample["anchor_utc"])
        target = parse_sbdb_target(
            _load("sbdb_218017.json"), designation="218017", snapshot_id=1, source_url="fixture")
        blocked = {
            "id": "lock-near-window",
            "kind": "reservation",
            "label": "锁定预约",
            "start_utc": "2027-04-08T00:00:00+00:00",
            "end_utc": "2027-04-22T04:05:00+00:00",
            "locked": True,
            "source": "test",
        }
        search, window, _, note, _ = select_real_event_window(
            target, profile, anchor,
            first_days=14, max_days=60, coarse_step_s=3600, refine_step_s=60,
            schedule_items=[blocked], now=parse_iso("2027-04-08T00:00:00Z"),
        )
        self.assertEqual(note, "")
        self.assertEqual((search.end - search.start).days, 120)
        self.assertEqual(window.start.date().isoformat(), "2027-04-22")

    def test_near_adjustable_conflict_prefers_far_clear_window(self):
        profile = _load("profile_demo1.json")
        sample = _load("manifest.json")["samples"]["218017"]
        anchor = parse_iso(sample["anchor_utc"])
        target = parse_sbdb_target(
            _load("sbdb_218017.json"), designation="218017", snapshot_id=1, source_url="fixture")
        adjustable = {
            "id": "adjustable-near-window",
            "kind": "task",
            "label": "可调整任务",
            "start_utc": "2027-04-08T00:00:00+00:00",
            "end_utc": "2027-04-22T04:05:00+00:00",
            "locked": False,
            "source": "test",
        }
        search, window, _, note, requires_preview = select_real_event_window(
            target, profile, anchor,
            first_days=14, max_days=60, coarse_step_s=3600, refine_step_s=60,
            schedule_items=[adjustable], now=parse_iso("2027-04-08T00:00:00Z"),
        )
        self.assertEqual(note, "")
        self.assertFalse(requires_preview)
        self.assertEqual((search.end - search.start).days, 120)
        self.assertEqual(window.start.date().isoformat(), "2027-04-22")


class EventCandidateBoundaryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = TempV2(target_count=2)
        self.addCleanup(self.temp.cleanup)

    def test_ingested_candidate_keeps_validated_start_and_previews_ready(self):
        profile = _load("profile_demo1.json")
        target = synthetic_target(6)
        start = datetime(2030, 1, 1, 18, tzinfo=timezone.utc)
        end = start + timedelta(minutes=20)
        segment = Window(start, end, 40.0, 0.1, 60, refined_step_s=60, min_range_at=start)
        coarse = Window(start, end, 40.0, 0.1, 3600)
        with session(self.temp.settings.db_path) as connection:
            save_profile(connection, self.temp.workspace, profile)
            baseline = latest_schedule(connection, self.temp.workspace)
            items = [
                {
                    "id": "boundary-preparation-task",
                    "kind": "task",
                    "label": "前一项任务",
                    "start_utc": "2030-01-01T17:55:00+00:00",
                    "end_utc": "2030-01-01T17:58:00+00:00",
                    "locked": False,
                    "source": "test",
                },
                {
                    "id": "boundary-adjustable-task",
                    "kind": "task",
                    "label": "后一项可调整任务",
                    "start_utc": "2030-01-01T18:08:00+00:00",
                    "end_utc": "2030-01-01T18:13:00+00:00",
                    "locked": False,
                    "source": "test",
                },
            ]
            merged = [*baseline["items"], *items]
            insert_schedule_version(connection, {
                **baseline,
                "id": "boundary-schedule",
                "base_version_id": baseline["id"],
                "idempotency_key": "boundary-schedule",
                "items": merged,
                "validation": validate_items(merged, profile),
                "diff": {"added": items, "removed": [], "kept": baseline["items"],
                         "moved": [], "unschedulable": []},
                "created_at": "2030-01-02T00:00:00+00:00",
            })
            connection.commit()
            profile = latest_profile(connection, self.temp.workspace)
            event = build_event_from_target(
                target,
                iso(start - timedelta(minutes=10)),
                iso(end + timedelta(minutes=10)),
                coarse_step_s=3600,
                refine_step_s=60,
                source="jpl_cad+sbdb",
                license_text="JPL SSD API 使用政策",
                data_nature="jpl_cad+sbdb",
                is_synthetic=False,
            )
            event["search"]["cad_anchor"] = {
                "tdb_jd": 0.0,
                "utc": iso(start),
                "distance_au": 0.1,
            }
            event["search"]["cad_search"] = {"first_days": 1, "max_days": 1}
            event["source_refs"] = {"cad_sha256": "boundary-cad", "sbdb_sha256": "boundary-sbdb"}
            with patch("beamplanner.live_event.coarse_windows", return_value=[coarse]), \
                    patch("beamplanner.live_event.refine_windows", return_value=[segment]):
                result = ingest_event(
                    connection, workspace_id=self.temp.workspace,
                    profile=profile, event=event, backfill=True,
                )
            connection.commit()
            proposal = next(
                item for item in list_proposals(
                    connection, self.temp.workspace, event_id=result["event_id"])
                if item["duration_s"] == 300
            )
            self.assertEqual(proposal["start_utc"], "2030-01-01T18:06:00+00:00")
            preview = preview_proposal(
                connection, workspace_id=self.temp.workspace, profile=profile,
                proposal=proposal, base_version=latest_schedule(connection, self.temp.workspace),
                actor=self.temp.user["id"],
            )
            self.assertEqual(preview["status"], READY)
            removed = {row["item"]["id"] for row in preview["diff"]["removed"]}
            self.assertEqual(removed, {"boundary-adjustable-task"})

    def test_ingested_candidate_keeps_later_start_when_existing_task_has_preparation(self):
        profile = _load("profile_demo1.json")
        target = synthetic_target(6)
        start = datetime(2030, 1, 1, 17, 45, tzinfo=timezone.utc)
        end = start + timedelta(minutes=45)
        segment = Window(
            start, end, 40.0, 0.1, 60, refined_step_s=60,
            min_range_at=start + timedelta(minutes=10, seconds=30),
        )
        coarse = Window(start, end, 40.0, 0.1, 3600)
        with session(self.temp.settings.db_path) as connection:
            save_profile(connection, self.temp.workspace, profile)
            baseline = latest_schedule(connection, self.temp.workspace)
            task = {
                "id": "boundary-task-with-preparation",
                "kind": "task",
                "label": "既有任务",
                "start_utc": "2030-01-01T17:57:00+00:00",
                "end_utc": "2030-01-01T18:22:00+00:00",
                "locked": False,
                "setup_seconds": 480,
                "setup_scope": "pre",
                "source": "test",
            }
            merged = [*baseline["items"], task]
            insert_schedule_version(connection, {
                **baseline,
                "id": "boundary-schedule-with-preparation",
                "base_version_id": baseline["id"],
                "idempotency_key": "boundary-schedule-with-preparation",
                "items": merged,
                "validation": validate_items(merged, profile),
                "diff": {"added": [task], "removed": [], "kept": baseline["items"],
                         "moved": [], "unschedulable": []},
                "created_at": "2030-01-02T00:00:00+00:00",
            })
            connection.commit()
            profile = latest_profile(connection, self.temp.workspace)
            event = build_event_from_target(
                target,
                iso(start - timedelta(minutes=10)),
                iso(end + timedelta(minutes=10)),
                coarse_step_s=3600,
                refine_step_s=60,
                source="jpl_cad+sbdb",
                license_text="JPL SSD API 使用政策",
                data_nature="jpl_cad+sbdb",
                is_synthetic=False,
            )
            event["search"]["cad_anchor"] = {
                "tdb_jd": 0.0,
                "utc": "2030-01-01T17:55:30+00:00",
                "distance_au": 0.1,
            }
            event["search"]["cad_search"] = {"first_days": 1, "max_days": 1}
            event["source_refs"] = {"cad_sha256": "boundary-cad", "sbdb_sha256": "boundary-sbdb"}
            with patch("beamplanner.live_event.coarse_windows", return_value=[coarse]), \
                    patch("beamplanner.live_event.refine_windows", return_value=[segment]):
                result = ingest_event(
                    connection, workspace_id=self.temp.workspace,
                    profile=profile, event=event, backfill=True,
                )
            connection.commit()
            proposal = next(
                item for item in list_proposals(
                    connection, self.temp.workspace, event_id=result["event_id"])
                if item["duration_s"] == 300
            )
            self.assertEqual(proposal["start_utc"], "2030-01-01T17:53:00+00:00")
            preview = preview_proposal(
                connection, workspace_id=self.temp.workspace, profile=profile,
                proposal=proposal, base_version=latest_schedule(connection, self.temp.workspace),
                actor=self.temp.user["id"],
            )
            self.assertEqual(preview["status"], READY)
            removed = {row["item"]["id"] for row in preview["diff"]["removed"]}
            self.assertEqual(removed, {"boundary-task-with-preparation"})

    def test_ingested_candidate_keeps_start_after_existing_task_preparation(self):
        profile = _load("profile_demo1.json")
        target = synthetic_target(6)
        start = datetime(2030, 1, 1, 17, 49, tzinfo=timezone.utc)
        end = start + timedelta(minutes=45)
        segment = Window(
            start, end, 40.0, 0.1, 60, refined_step_s=60,
            min_range_at=start + timedelta(minutes=20, seconds=30),
        )
        coarse = Window(start, end, 40.0, 0.1, 3600)
        with session(self.temp.settings.db_path) as connection:
            save_profile(connection, self.temp.workspace, profile)
            baseline = latest_schedule(connection, self.temp.workspace)
            items = [
                {
                    "id": "boundary-task-short-preparation",
                    "kind": "task",
                    "label": "前一项既有任务",
                    "start_utc": "2030-01-01T17:55:00+00:00",
                    "end_utc": "2030-01-01T18:00:00+00:00",
                    "locked": False,
                    "setup_seconds": 120,
                    "setup_scope": "pre",
                    "source": "test",
                },
                {
                    "id": "boundary-later-adjustable",
                    "kind": "task",
                    "label": "后一项可调整任务",
                    "start_utc": "2030-01-01T18:08:00+00:00",
                    "end_utc": "2030-01-01T18:28:00+00:00",
                    "locked": False,
                    "source": "test",
                },
            ]
            merged = [*baseline["items"], *items]
            insert_schedule_version(connection, {
                **baseline,
                "id": "boundary-schedule-short-preparation",
                "base_version_id": baseline["id"],
                "idempotency_key": "boundary-schedule-short-preparation",
                "items": merged,
                "validation": validate_items(merged, profile),
                "diff": {"added": items, "removed": [], "kept": baseline["items"],
                         "moved": [], "unschedulable": []},
                "created_at": "2030-01-02T00:00:00+00:00",
            })
            connection.commit()
            profile = latest_profile(connection, self.temp.workspace)
            event = build_event_from_target(
                target,
                iso(start - timedelta(minutes=10)),
                iso(end + timedelta(minutes=10)),
                coarse_step_s=3600,
                refine_step_s=60,
                source="jpl_cad+sbdb",
                license_text="JPL SSD API 使用政策",
                data_nature="jpl_cad+sbdb",
                is_synthetic=False,
            )
            event["search"]["cad_anchor"] = {
                "tdb_jd": 0.0,
                "utc": "2030-01-01T18:10:30+00:00",
                "distance_au": 0.1,
            }
            event["search"]["cad_search"] = {"first_days": 1, "max_days": 1}
            event["source_refs"] = {"cad_sha256": "boundary-cad", "sbdb_sha256": "boundary-sbdb"}
            with patch("beamplanner.live_event.coarse_windows", return_value=[coarse]), \
                    patch("beamplanner.live_event.refine_windows", return_value=[segment]):
                result = ingest_event(
                    connection, workspace_id=self.temp.workspace,
                    profile=profile, event=event, backfill=True,
                )
            connection.commit()
            proposal = next(
                item for item in list_proposals(
                    connection, self.temp.workspace, event_id=result["event_id"])
                if item["duration_s"] == 300
            )
            self.assertEqual(proposal["start_utc"], "2030-01-01T18:08:00+00:00")
            preview = preview_proposal(
                connection, workspace_id=self.temp.workspace, profile=profile,
                proposal=proposal, base_version=latest_schedule(connection, self.temp.workspace),
                actor=self.temp.user["id"],
            )
            self.assertEqual(preview["status"], READY)
            removed = {row["item"]["id"] for row in preview["diff"]["removed"]}
            self.assertEqual(removed, {"boundary-later-adjustable"})


if __name__ == "__main__":
    unittest.main()

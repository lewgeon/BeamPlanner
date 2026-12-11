from __future__ import annotations

import unittest
from datetime import date

from tests.support import TempV2

from beamplanner_status import FEASIBILITY_URGENCY, KNOWN, UTILITY
from beamplanner.catalog import CATALOG_WINDOW_EVIDENCE, build_catalog, build_day_proposals, diff_catalogs, rank_day_proposals
from beamplanner.demo import synthetic_target
from beamplanner.ephemeris import visibility
from beamplanner.storage import (
    get_proposal,
    insert_catalog,
    latest_catalog,
    latest_profile,
    list_catalogs,
    list_proposals,
    list_targets,
    session,
    upsert_target,
)
from beamplanner.utils import parse_iso


class DayProposalRankingTests(unittest.TestCase):
    def test_ranks_real_windows_by_highest_utility_across_available_durations(self):
        plans = [
            {"opportunity_id": key, "duration_s": duration, "evidence": [],
             "u_value": utility, "g_nats": gain, "g_status": KNOWN}
            for key, duration, utility, gain in (("a", 900, 0.3, 15), ("b", 300, 0.5, 21), ("b", 900, 0.4, 22))
        ]
        ranked = rank_day_proposals(plans, {"opportunities": [], "coverage": {"target_source": "real"}})
        self.assertEqual([(row["opportunity_id"], row["duration_s"]) for row in ranked],
                         [("b", 300), ("b", 900), ("a", 900)])
        self.assertEqual(ranked[0]["window_utility"], 0.5)

    def test_ranks_windows_by_reference_duration_then_geometry(self):
        sources = [{"opportunity_id": key, "min_range_au": distance, "max_elevation_deg": 40}
                   for key, distance in (("a", 0.4), ("b", 0.3), ("c", 0.2), ("d", 0.1))]
        trace = {"kind": CATALOG_WINDOW_EVIDENCE, "refined_window": None}
        plans = [{"opportunity_id": key, "duration_s": duration, "u_value": utility,
                  "g_nats": gain, "g_status": KNOWN, "evidence": [trace]}
                 for key, duration, utility, gain in (
                     ("a", 900, 0.3, 1.2), ("a", 1800, 0.9, 3), ("b", 900, 0.3, 1.3),
                     ("c", 900, None, 2), ("d", 300, 0.8, 3),
                 )]
        ranked = rank_day_proposals(plans, {"opportunities": sources})
        self.assertEqual([(p["opportunity_id"], p["duration_s"], p["reference_duration_s"]) for p in ranked], [
            ("b", 900, 900), ("a", 900, 900), ("a", 1800, 900), ("d", 300, None), ("c", 900, None),
        ])


class CatalogTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = TempV2(target_count=8)

    def tearDown(self) -> None:
        self.temp.cleanup()

    def test_seed_catalog_refines_windows_without_precomputed_proposals(self) -> None:
        with session(self.temp.settings.db_path) as connection:
            catalog = latest_catalog(connection, self.temp.workspace)
            self.assertIsNotNone(catalog)
            self.assertEqual(catalog["target_count"], 8)
            self.assertGreaterEqual(catalog["n_visible"], 1)
            self.assertGreater(catalog["opportunity_count"], 0)
            self.assertEqual({window["refined_step_s"] for window in catalog["opportunities"]}, {60})
            proposals = list_proposals(connection, self.temp.workspace, catalog["id"])
            self.assertEqual(proposals, [])
            self.assertIn("elapsed_ms", catalog["coverage"])

    def test_day_with_known_gain_but_missing_cost_uses_feasibility_track(self):
        with session(self.temp.settings.db_path) as db:
            catalog = latest_catalog(db, self.temp.workspace)
            profile = latest_profile(db, self.temp.workspace)
        target = synthetic_target(2)
        day = date(2027, 1, 1)
        now = parse_iso("2026-11-23T00:00:00Z")
        profile["policy"]["weights"] = {"w_g": 0.75, "w_e": 0.25, "w_u": 0, "w_t": 0, "w_c": 0}
        normal = build_day_proposals(catalog, profile, target, day, now=now)
        del profile["radar"]["site_power_kw"]
        missing = build_day_proposals(catalog, profile, target, day, now=now)
        original = next(p for p in normal if p["duration_s"] == 1800)
        result = next(p for p in missing if p["id"] == original["id"])
        self.assertEqual(original["ranking_mode"], UTILITY)
        self.assertIsNotNone(original["u_value"])
        self.assertEqual(result["g_status"], KNOWN)
        self.assertEqual(result["g_nats"], original["g_nats"])
        self.assertIsNone(result["u_value"])
        self.assertEqual(result["ranking_mode"], FEASIBILITY_URGENCY)

    def test_day_does_not_score_a_cross_midnight_source_without_fine_coverage_on_that_day(self):
        with session(self.temp.settings.db_path) as db:
            profile = latest_profile(db, self.temp.workspace)
        target = synthetic_target(16)
        catalog = build_catalog(
            workspace_id=self.temp.workspace, profile=profile, targets=[target],
            start=parse_iso("2027-01-01T00:30:00Z"), end=parse_iso("2027-03-01T00:00:00Z"),
            parent=None, change_reason="跨日边界验证", coarse_step_s=3600, refine_step_s=120,
        )
        source = next(w for w in catalog["opportunities"] if w["start_utc"].startswith("2027-01-11"))
        self.assertEqual(catalog["coverage"]["refine_step_s"], 60)
        self.assertEqual(source["start_utc"], "2027-01-11T18:40:00+00:00")
        self.assertEqual(source["end_utc"], "2027-01-11T23:57:00+00:00")
        for stamp, expected in (("18:39", False), ("18:40", True), ("23:57", True), ("23:58", False)):
            self.assertEqual(visibility(parse_iso(f"2027-01-11T{stamp}:00Z"), target, profile)["visible"], expected)
        now = parse_iso("2026-11-23T00:00:00Z")
        before = build_day_proposals(catalog, profile, target, date(2027, 1, 11), now=now)
        after = build_day_proposals(catalog, profile, target, date(2027, 1, 12), now=now)
        self.assertIn(source["opportunity_id"], {p["opportunity_id"] for p in before})
        self.assertNotIn(source["opportunity_id"], {p["opportunity_id"] for p in after})

        legacy_source = {**source, "start_utc": "2027-01-11T19:30:00+00:00",
                         "end_utc": "2027-01-12T00:30:00+00:00", "refined_step_s": None}
        legacy = {**catalog, "opportunities": [legacy_source]}
        self.assertTrue(build_day_proposals(legacy, profile, target, date(2027, 1, 11), now=now))
        self.assertEqual(build_day_proposals(legacy, profile, target, date(2027, 1, 12), now=now), [])

    def test_day_keeps_fractional_seconds_in_the_calculation_window_and_plan(self):
        with session(self.temp.settings.db_path) as db:
            profile = latest_profile(db, self.temp.workspace)
        target = synthetic_target(2)
        profile["constraints"]["setup_seconds"] = 0
        start = parse_iso("2027-01-01T03:00:00.200000Z")
        end = parse_iso("2027-01-01T03:20:00.200000Z")
        catalog = build_catalog(workspace_id=self.temp.workspace, profile=profile, targets=[target],
                                   start=start, end=end, parent=None, change_reason="小数秒验证",
                                   coarse_step_s=3600, refine_step_s=60)
        plan = build_day_proposals(catalog, profile, target, start.date(), now=start)[0]
        self.assertEqual(plan["evidence"][-1]["refined_window"]["start_utc"], start.isoformat())
        self.assertEqual(plan["start_utc"], start.isoformat())
        self.assertEqual(plan["end_utc"], "2027-01-01T03:05:00.200000+00:00")
        self.assertEqual(plan["expires_at"], end.isoformat())

    def test_annual_snapshot_keeps_all_discovered_windows_for_the_demo_target(self) -> None:
        with session(self.temp.settings.db_path) as connection:
            catalog = latest_catalog(connection, self.temp.workspace)
            self.assertTrue(catalog["coverage"]["full_windows"])
            windows = [window for window in catalog["opportunities"]
                       if window["target_id"] == synthetic_target(2)["id"]]
            self.assertEqual(len(windows), 366)
            self.assertEqual(windows[-1]["end_utc"], "2028-01-01T00:00:00+00:00")

    def test_catalog_keeps_the_exact_end_of_a_fractional_second_scan(self) -> None:
        with session(self.temp.settings.db_path) as db:
            profile = latest_profile(db, self.temp.workspace)
        start = "2027-01-01T03:00:00.200000+00:00"
        end = "2027-01-01T03:00:00.500000+00:00"
        catalog = build_catalog(
            workspace_id=self.temp.workspace, profile=profile, targets=[synthetic_target(2)],
            start=parse_iso(start), end=parse_iso(end), parent=None, change_reason="test",
            coarse_step_s=3600, refine_step_s=60,
        )
        self.assertEqual(catalog["coverage"]["range_start"], start)
        self.assertEqual(catalog["coverage"]["range_end"], end)
        self.assertEqual(catalog["opportunities"][0]["end_utc"], end)

    def test_refresh_creates_immutable_child_version(self) -> None:
        with session(self.temp.settings.db_path) as connection:
            workspace = self.temp.workspace
            parent = latest_catalog(connection, workspace)
            profile = latest_profile(connection, workspace)
            survey = profile["survey"]
            child = build_catalog(
                workspace_id=workspace,
                profile=profile,
                targets=list_targets(connection, 8),
                start=parse_iso(survey["annual_start"]),
                end=parse_iso(survey["annual_end"]),
                parent=parent,
                change_reason="test refresh",
                coarse_step_s=survey["coarse_step_s"],
                refine_step_s=survey["refine_step_s"],
            )
            # Concurrent versions may share the same timestamp.
            child["generated_at"] = parent["generated_at"]
            insert_catalog(connection, child)
            self.assertNotEqual(child["id"], parent["id"])
            self.assertEqual(child["parent_id"], parent["id"])
            self.assertEqual(len(list_catalogs(connection, workspace)), 2)
            self.assertEqual(latest_catalog(connection, workspace)["id"], child["id"])
            self.assertEqual(list_catalogs(connection, workspace)[0]["id"], child["id"])
            self.assertEqual(child["coverage"]["diff_counts"]["added"], 0)
            self.assertEqual(child["coverage"]["diff_counts"]["removed"], 0)

    def test_input_hash_distinguishes_sampling_steps(self):
        with session(self.temp.settings.db_path) as db:
            profile = latest_profile(db, self.temp.workspace)
        start = parse_iso("2027-01-01T00:00:00Z")
        params = dict(workspace_id=self.temp.workspace, profile=profile, targets=[], start=start,
                      end=parse_iso("2027-01-02T00:00:00Z"), parent=None, change_reason="test",
                      coarse_step_s=3600, refine_step_s=60)

        def digest(**overrides):
            return build_catalog(**(params | overrides))["input_hash"]

        self.assertEqual(digest(), digest())
        self.assertEqual(len({digest(), digest(refine_step_s=30), digest(coarse_step_s=1800)}), 3)

    def test_catalog_diff_detects_changed_window(self) -> None:
        previous = {"opportunities": [{"target_id": "t1", "method": "range_rate", "start_utc": "a", "end_utc": "b", "quality": {}}]}
        current = {"opportunities": [{"target_id": "t1", "method": "range_rate", "start_utc": "a", "end_utc": "c", "quality": {}}]}
        diff = diff_catalogs(previous, current)
        self.assertEqual(len(diff["changed"]), 1)

    def test_cross_tenant_catalog_access(self) -> None:
        with session(self.temp.settings.db_path) as connection:
            catalog = latest_catalog(connection, self.temp.workspace)
            self.assertIsNone(latest_catalog(connection, "ws-other"))
            self.assertIsNone(get_proposal(connection, "ws-other", "does-not-exist"))
            self.assertIsNotNone(catalog)


if __name__ == "__main__":
    unittest.main()

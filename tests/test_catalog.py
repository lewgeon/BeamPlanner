from __future__ import annotations

import unittest
from unittest.mock import patch

from tests.support import TempV2

from beamplanner_status import FEASIBILITY_URGENCY, UTILITY
from beamplanner.catalog import CATALOG_WINDOW_EVIDENCE, build_catalog, diff_catalogs
from beamplanner.demo import synthetic_target
from beamplanner.storage import (
    get_proposal,
    insert_catalog,
    insert_proposals,
    latest_catalog,
    latest_profile,
    list_catalogs,
    list_proposals,
    list_targets,
    session,
    upsert_target,
)
from beamplanner.utils import parse_iso


class CatalogTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = TempV2(target_count=8)

    def tearDown(self) -> None:
        self.temp.cleanup()

    def test_seed_catalog_has_version_and_proposals(self) -> None:
        with session(self.temp.settings.db_path) as connection:
            catalog = latest_catalog(connection, self.temp.workspace)
            self.assertIsNotNone(catalog)
            self.assertEqual(catalog["target_count"], 8)
            self.assertGreaterEqual(catalog["n_visible"], 1)
            self.assertGreater(catalog["opportunity_count"], 0)
            proposals = list_proposals(connection, self.temp.workspace, catalog["id"])
            self.assertGreater(len(proposals), 0)
            self.assertTrue(any(item["ranking_mode"] == UTILITY for item in proposals))
            self.assertTrue(any(item["ranking_mode"] == FEASIBILITY_URGENCY for item in proposals))
            self.assertIn("elapsed_ms", catalog["coverage"])

    def test_annual_snapshot_keeps_all_coarse_windows_for_the_demo_target(self) -> None:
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
        catalog, _ = build_catalog(
            workspace_id=self.temp.workspace, profile=profile, targets=[synthetic_target(2)],
            start=parse_iso(start), end=parse_iso(end), parent=None, change_reason="test",
            coarse_step_s=3600, refine_step_s=60, max_proposals=220,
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
            child, proposals = build_catalog(
                workspace_id=workspace,
                profile=profile,
                targets=list_targets(connection, 8),
                start=parse_iso(survey["annual_start"]),
                end=parse_iso(survey["annual_end"]),
                parent=parent,
                change_reason="test refresh",
                coarse_step_s=survey["coarse_step_s"],
                refine_step_s=survey["refine_step_s"],
                max_proposals=survey["max_proposals"],
            )
            # Concurrent versions may share the same timestamp.
            child["generated_at"] = parent["generated_at"]
            insert_catalog(connection, child)
            insert_proposals(connection, proposals)
            self.assertNotEqual(child["id"], parent["id"])
            self.assertEqual(child["parent_id"], parent["id"])
            self.assertEqual(len(list_catalogs(connection, workspace)), 2)
            self.assertEqual(latest_catalog(connection, workspace)["id"], child["id"])
            self.assertEqual(list_catalogs(connection, workspace)[0]["id"], child["id"])
            self.assertEqual(child["coverage"]["diff_counts"]["added"], 0)
            self.assertEqual(child["coverage"]["diff_counts"]["removed"], 0)

    def test_input_hash_distinguishes_refinement_and_proposal_budget(self):
        with session(self.temp.settings.db_path) as db:
            profile = latest_profile(db, self.temp.workspace)
        start = parse_iso("2027-01-01T00:00:00Z")
        params = dict(workspace_id=self.temp.workspace, profile=profile, targets=[], start=start,
                      end=parse_iso("2027-01-02T00:00:00Z"), parent=None, change_reason="test",
                      coarse_step_s=3600, refine_step_s=60, max_proposals=220)

        def digest(**overrides):
            return build_catalog(**(params | overrides))[0]["input_hash"]

        self.assertEqual(digest(), digest())
        self.assertEqual(len({digest(), digest(refine_step_s=30), digest(max_proposals=219)}), 3)

    def test_unrefined_proposals_reference_the_published_coarse_window(self):
        with session(self.temp.settings.db_path) as db:
            profile = latest_profile(db, self.temp.workspace)
        with patch("beamplanner.catalog.REFINE_WINDOW_LIMIT", 0):
            catalog, proposals = build_catalog(
                workspace_id=self.temp.workspace, profile=profile, targets=[synthetic_target(2)],
                start=parse_iso("2027-01-01T00:00:00Z"), end=parse_iso("2027-01-02T00:00:00Z"),
                parent=None, change_reason="test", coarse_step_s=3600, refine_step_s=60, max_proposals=3,
            )
        self.assertEqual(len(proposals), 3)
        coarse, = catalog["opportunities"]
        self.assertEqual(coarse["start_utc"], "2027-01-01T02:00:00+00:00")
        self.assertEqual(coarse["end_utc"], "2027-01-01T13:00:00+00:00")
        for proposal in proposals:
            trace = next(item for item in proposal["evidence"] if item["kind"] == CATALOG_WINDOW_EVIDENCE)
            self.assertIsNone(trace["refined_window"])
            self.assertEqual(proposal["opportunity_id"], coarse["opportunity_id"])
            self.assertEqual(proposal["expires_at"], coarse["end_utc"])

    def test_disjoint_refinement_keeps_its_source_window_and_proposal_quota(self):
        with session(self.temp.settings.db_path) as db:
            profile = latest_profile(db, self.temp.workspace)
            profile["station"].update(min_elevation_deg=0, max_range_au=1.5)
            target = synthetic_target(51)
            upsert_target(db, target)
            options = dict(
                workspace_id=self.temp.workspace, profile=profile, targets=[target],
                start=parse_iso("2027-01-01T00:00:00Z"), end=parse_iso("2027-01-25T00:00:00Z"),
                parent=None, change_reason="test", coarse_step_s=108000, refine_step_s=86400,
            )
            for budget, expected in ((6, 6), (220, 12)):
                with self.subTest(budget=budget):
                    catalog, proposals = build_catalog(**options, max_proposals=budget)
                    insert_catalog(db, catalog)
                    insert_proposals(db, proposals)
                    stored = list_proposals(db, self.temp.workspace, catalog["id"])
                    self.assertEqual(len(stored), expected)
                    self.assertEqual(catalog["coverage"]["proposal_count"], expected)
                    if budget == 220:
                        sources = {w["start_utc"]: w["opportunity_id"] for w in catalog["opportunities"]}
                        by_source = {p["opportunity_id"]: p for p in stored if p["duration_s"] == 300}
                        coarse = by_source[sources["2027-01-09T18:00:00+00:00"]]
                        refined = by_source[sources["2027-01-14T18:00:00+00:00"]]
                        coarse_trace, refined_trace = (p["evidence"][-1]["refined_window"] for p in (coarse, refined))
                        self.assertIsNone(coarse_trace)
                        self.assertEqual(coarse["start_utc"], "2027-01-09T18:00:00+00:00")
                        self.assertEqual(coarse["expires_at"], "2027-01-13T12:00:00+00:00")
                        self.assertEqual(refined_trace["start_utc"], "2027-01-14T12:00:00+00:00")
                        self.assertEqual(refined_trace["end_utc"], "2027-01-25T00:00:00+00:00")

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

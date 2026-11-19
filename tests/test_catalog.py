from __future__ import annotations

import unittest

from tests.support import TempV2

from beamplanner_status import FEASIBILITY_URGENCY, UTILITY
from beamplanner.catalog import build_catalog, diff_catalogs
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

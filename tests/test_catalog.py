from __future__ import annotations

import unittest

from tests.support import TempV2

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
    previous_catalog,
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
            catalog = latest_catalog(connection, self.temp.settings.default_workspace)
            self.assertIsNotNone(catalog)
            self.assertEqual(catalog["target_count"], 8)
            self.assertGreaterEqual(catalog["n_visible"], 1)
            self.assertGreater(catalog["opportunity_count"], 0)
            proposals = list_proposals(connection, self.temp.settings.default_workspace, catalog["id"])
            self.assertGreater(len(proposals), 0)
            self.assertTrue(any(item["ranking_mode"] == "utility" for item in proposals))
            self.assertTrue(any(item["ranking_mode"] == "feasibility_urgency" for item in proposals))
            self.assertIn("elapsed_ms", catalog["coverage"])

    def test_refresh_creates_immutable_child_version(self) -> None:
        with session(self.temp.settings.db_path) as connection:
            workspace = self.temp.settings.default_workspace
            parent = latest_catalog(connection, workspace)
            profile = latest_profile(connection, workspace)
            survey = profile["survey"]
            child, proposals, diff = build_catalog(
                workspace_id=workspace,
                profile=profile,
                targets=list_targets(connection, 8),
                start=parse_iso(survey["annual_start"]),
                end=parse_iso(survey["annual_end"]),
                parent=parent,
                policy_version=profile["policy"]["version"],
                change_reason="test refresh",
                max_targets=8,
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
            self.assertEqual(previous_catalog(connection, workspace, child)["id"], parent["id"])
            self.assertEqual(diff["added"], [])
            self.assertEqual(diff["removed"], [])

    def test_catalog_diff_detects_changed_window(self) -> None:
        previous = {"opportunities": [{"target_id": "t1", "method": "range_rate", "start_utc": "a", "end_utc": "b", "quality": {}}]}
        current = {"opportunities": [{"target_id": "t1", "method": "range_rate", "start_utc": "a", "end_utc": "c", "quality": {}}]}
        diff = diff_catalogs(previous, current)
        self.assertEqual(len(diff["changed"]), 1)

    def test_cross_tenant_catalog_access(self) -> None:
        with session(self.temp.settings.db_path) as connection:
            catalog = latest_catalog(connection, self.temp.settings.default_workspace)
            self.assertIsNone(latest_catalog(connection, "ws-other"))
            self.assertIsNone(get_proposal(connection, "ws-other", "does-not-exist"))
            self.assertIsNotNone(catalog)


if __name__ == "__main__":
    unittest.main()

from __future__ import annotations

import shutil
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

import tests.support  # noqa: F401

from beamplanner.config import EQUIPMENT_SCHEMA_VERSION
from tests.support import DEMO_CONFIG, fixture_settings
from beamplanner.demo import seed_workspace
from beamplanner.storage import (
    init_db,
    latest_catalog,
    latest_profile,
    latest_schedule,
    list_events,
    list_proposals,
    session,
)


class SeedWithoutEventFixtureTests(unittest.TestCase):
    workspace = "ws-demo"
    user_id = "user-a"

    def setUp(self) -> None:
        self.directory = Path(tempfile.mkdtemp(prefix="beamplanner-seed-"))
        base = fixture_settings()
        self.settings = replace(
            base,
            db_path=self.directory / "test.db",
            fixture_dir=self.directory / "missing-fixtures",

            llm_endpoint="",
            llm_api_key="",
            llm_model="",
        )
        init_db(self.settings.db_path)

    def tearDown(self) -> None:
        shutil.rmtree(self.directory, ignore_errors=True)

    def test_missing_event_fixture_does_not_block_seed(self) -> None:
        with session(self.settings.db_path) as connection:
            summary = seed_workspace(
                connection,
                profile=DEMO_CONFIG.equipment(),
                fixture_dir=self.settings.fixture_dir,
                workspace_id=self.workspace,
                user_id=self.user_id,
                target_count=4,
            )

        self.assertEqual(summary["event_fixture"], "missing")
        self.assertEqual(summary["backfill_events_added"], 0)
        self.assertIsNotNone(summary["catalog"])

        with session(self.settings.db_path) as connection:
            workspace = self.workspace
            self.assertEqual(list_events(connection, workspace), [])
            self.assertIsNotNone(latest_profile(connection, workspace))
            self.assertIsNotNone(latest_catalog(connection, workspace))
            self.assertIsNotNone(latest_schedule(connection, workspace))

    def test_zero_new_targets_keeps_fixture_targets_in_the_survey(self) -> None:
        settings = replace(self.settings, fixture_dir=fixture_settings().fixture_dir)
        with session(settings.db_path) as connection:
            summary = seed_workspace(connection, profile=DEMO_CONFIG.equipment(), fixture_dir=settings.fixture_dir, workspace_id=self.workspace,
                                     user_id=self.user_id, target_count=0)
            catalog = latest_catalog(connection, self.workspace)
        self.assertEqual(summary["backfill_events_added"], 2)
        self.assertEqual(summary["targets"], 2)
        self.assertEqual(catalog["target_count"], 2)

    def test_seed_rerun_reports_actual_counts_and_the_existing_catalog(self) -> None:
        settings = replace(self.settings, fixture_dir=fixture_settings().fixture_dir)
        with session(settings.db_path) as connection:
            args = dict(workspace_id=self.workspace, user_id=self.user_id)
            first = seed_workspace(connection, profile=DEMO_CONFIG.equipment(), fixture_dir=settings.fixture_dir, **args, target_count=8)
            self.assertGreater(first["opportunities"], 0)
            self.assertEqual(first["proposals"], 0)
            self.assertEqual(first["backfill_events_added"], 2)
            catalog = latest_catalog(connection, self.workspace)
            expected_catalog_proposals = list_proposals(connection, self.workspace, catalog["id"])
            self.assertEqual(expected_catalog_proposals, [])
            self.assertGreater(len(list_proposals(connection, self.workspace)), 0)
            for with_catalog in (True, False):
                with self.subTest(with_catalog=with_catalog):
                    result = seed_workspace(connection, profile=DEMO_CONFIG.equipment(), fixture_dir=settings.fixture_dir, **args, target_count=1, with_catalog=with_catalog)
                    self.assertEqual(result["targets"], connection.execute("SELECT count(*) FROM targets").fetchone()[0])
                    self.assertGreater(result["targets"], 1)
                    self.assertEqual(result["catalog"], catalog["id"])
                    self.assertEqual(result["opportunities"], catalog["opportunity_count"])
                    self.assertEqual(result["proposals"], len(expected_catalog_proposals))
                    self.assertEqual(result["backfill_events_added"], 0)

    def test_seeded_equipment_payload_is_profile_shaped(self) -> None:
        with session(self.settings.db_path) as connection:
            seed_workspace(
                connection,
                profile=DEMO_CONFIG.equipment(),
                fixture_dir=self.settings.fixture_dir,
                workspace_id=self.workspace,
                user_id=self.user_id,
                target_count=4,
            )
            profile = latest_profile(connection, self.workspace)
        self.assertEqual(profile["schema_version"], EQUIPMENT_SCHEMA_VERSION)
        self.assertIsInstance(profile["identity"], dict)
        self.assertIn("id", profile["identity"])
        self.assertIn("version", profile["identity"])
        for section in ("station", "radar", "constraints", "survey", "policy"):
            self.assertIn(section, profile)
        policy = profile["policy"]
        self.assertIn("refs", policy)
        self.assertGreater(policy["refs"]["g_ref_nats"], 0)
        for flat_key in ("g_ref_nats", "t_ref_seconds", "e_ref_kwh", "c_ref_money"):
            self.assertNotIn(flat_key, policy)


if __name__ == "__main__":
    unittest.main()
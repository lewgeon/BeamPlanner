from __future__ import annotations

import shutil
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

import tests.support  # noqa: F401

from beamplanner.config import load_settings
from beamplanner.demo import seed_workspace
from beamplanner.storage import (
    init_db,
    latest_catalog,
    latest_profile,
    latest_schedule,
    list_events,
    session,
)


class SeedWithoutEventFixtureTests(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = Path(tempfile.mkdtemp(prefix="beamplanner-seed-"))
        base = load_settings()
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
            summary = seed_workspace(connection, self.settings, target_count=4)

        self.assertEqual(summary["event_fixture"], "missing")
        self.assertEqual(summary["backfill_events"], 0)
        self.assertIsNotNone(summary["catalog"])

        with session(self.settings.db_path) as connection:
            workspace = self.settings.default_workspace
            self.assertEqual(list_events(connection, workspace), [])
            self.assertIsNotNone(latest_profile(connection, workspace))
            self.assertIsNotNone(latest_catalog(connection, workspace))
            self.assertIsNotNone(latest_schedule(connection, workspace))


if __name__ == "__main__":
    unittest.main()
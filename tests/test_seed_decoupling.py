from __future__ import annotations

import shutil
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

import tests.support  # noqa: F401

from beamplanner.config import load_settings
from beamplanner.storage import init_db, list_workspaces, session

ROOT = Path(__file__).resolve().parents[1]


class SeedDecouplingTests(unittest.TestCase):
    def test_runtime_settings_have_no_auto_seed(self) -> None:
        self.assertFalse(hasattr(load_settings(), "auto_seed"))

    def test_startup_modules_do_not_reference_demo_seed(self) -> None:
        for name in ("run.py", "app/server.py"):
            source = (ROOT / name).read_text(encoding="utf-8")
            self.assertNotIn("ensure_seeded", source, name)
            self.assertNotIn("beamplanner.demo", source, name)

    def test_prepare_database_leaves_new_database_empty(self) -> None:
        from app.server import prepare_database

        directory = Path(tempfile.mkdtemp(prefix="beamplanner-empty-"))
        self.addCleanup(shutil.rmtree, directory, ignore_errors=True)
        settings = replace(load_settings(), db_path=directory / "empty.db")

        prepare_database(settings)

        with session(settings.db_path) as connection:
            self.assertEqual(list_workspaces(connection, settings.demo_user), [])
            row = connection.execute("SELECT COUNT(*) AS n FROM workspaces").fetchone()
            self.assertEqual(row["n"], 0)

    def test_demo_loader_defaults_to_separate_database(self) -> None:
        source = (ROOT / "scripts" / "seed_demo.py").read_text(encoding="utf-8")
        self.assertIn('"--db", default="data/demo.db"', source)


if __name__ == "__main__":
    unittest.main()
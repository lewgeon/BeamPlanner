from __future__ import annotations

import os
import shutil
import subprocess
import sys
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

    def test_demo_loader_distinguishes_duplicate_from_invalid_username(self) -> None:
        directory = Path(tempfile.mkdtemp(prefix="beamplanner-seed-"))
        self.addCleanup(shutil.rmtree, directory, ignore_errors=True)
        db_path = directory / "seed.db"
        script = ROOT / "scripts" / "seed_demo.py"
        env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
        common = [sys.executable, str(script), "--db", str(db_path), "--targets", "0", "--no-catalog"]
        created = subprocess.run(common + ["--username", "demo-ops"], capture_output=True, encoding="utf-8", env=env)
        self.assertEqual(created.returncode, 0, created.stdout + created.stderr)
        duplicate = subprocess.run(common + ["--username", "demo-ops"], capture_output=True, encoding="utf-8", env=env)
        self.assertEqual(duplicate.returncode, 0, duplicate.stdout + duplicate.stderr)
        self.assertIn("已存在，未修改密码", duplicate.stdout)
        invalid = subprocess.run(common + ["--username", "观测组"], capture_output=True, encoding="utf-8", env=env)
        self.assertEqual(invalid.returncode, 1)
        self.assertIn("创建失败", invalid.stdout)
        self.assertIn("英文字母", invalid.stdout)
        self.assertNotIn("已存在", invalid.stdout)
        with session(db_path) as connection:
            names = [row[0] for row in connection.execute("SELECT username FROM users")]
        self.assertEqual(names, ["demo-ops"])


if __name__ == "__main__":
    unittest.main()
from __future__ import annotations

from ast import literal_eval
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

import tests.support  # noqa: F401

from beamplanner.config import load_settings, project_path
from beamplanner.demo import DEMO_DB_PATH, DEMO_WORKSPACE_ID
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
            self.assertEqual(list_workspaces(connection, "user-a"), [])
            row = connection.execute("SELECT COUNT(*) AS n FROM workspaces").fetchone()
            self.assertEqual(row["n"], 0)

    def test_demo_loader_defaults_to_separate_database(self) -> None:
        self.assertEqual(project_path(DEMO_DB_PATH), ROOT / "data" / "demo.db")
        self.assertEqual(DEMO_WORKSPACE_ID, "ws-station")
        for name in ("seed_demo.py", "prepare_demo_workspace.py", "demo_inject_target.py"):
            source = (ROOT / "scripts" / name).read_text(encoding="utf8")
            self.assertIn('"--db", default=DEMO_DB_PATH', source)
            self.assertIn('"--workspace", default=DEMO_WORKSPACE_ID', source)

    def test_source_dry_run_reports_request_without_creating_database(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "unopened.db"
            env = {**os.environ, "BEAM_DB_PATH": str(path), "PYTHONIOENCODING": "utf-8"}
            args = [sys.executable, "-B", str(ROOT / "scripts/fetch_source.py"), "--workspace", "test-station",
                    "--start", "2027-02-01", "--end", "2027-02-05"]
            dry_run = subprocess.run(args + ["--dry-run"], capture_output=True, encoding="utf-8", env=env)
            self.assertEqual(dry_run.returncode, 0, dry_run.stderr)
            result = literal_eval(dry_run.stdout)
            self.assertEqual((result["workspace"], result["method"]), ("test-station", "GET"))
            self.assertIn("date-min=2027-02-01&date-max=2027-02-05", result["url"])
            self.assertFalse(path.exists())
            actual = subprocess.run(args, capture_output=True, encoding="utf-8", env=env)
            self.assertEqual(actual.returncode, 2)
            self.assertIn("工作区 'test-station' 不存在", actual.stderr)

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
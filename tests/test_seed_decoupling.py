from __future__ import annotations

from ast import literal_eval
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from tests.support import TempV2, fixture_settings, write_config, EQUIPMENT_FIXTURE

from beamplanner.config import DEMO_DB_DIR, DEMO_ENV_FILE, StartupConfig
from beamplanner.demo import DEMO_WORKSPACE_ID
from beamplanner.storage import get_workspace, init_db, latest_catalog, list_workspaces, session

ROOT = Path(__file__).resolve().parents[1]


class SeedDecouplingTests(unittest.TestCase):
    def test_runtime_settings_have_no_auto_seed(self) -> None:
        self.assertFalse(hasattr(fixture_settings(), "auto_seed"))

    def test_startup_modules_do_not_reference_demo_seed(self) -> None:
        for name in ("run.py", "app/server.py"):
            source = (ROOT / name).read_text(encoding="utf-8")
            self.assertNotIn("ensure_seeded", source, name)
            self.assertNotIn("beamplanner.demo", source, name)

    def test_prepare_database_leaves_new_database_empty(self) -> None:
        from app.server import prepare_database

        directory = Path(tempfile.mkdtemp(prefix="beamplanner-empty-"))
        self.addCleanup(shutil.rmtree, directory, ignore_errors=True)
        settings = replace(fixture_settings(), db_path=directory / "empty.db")

        prepare_database(settings)

        with session(settings.db_path) as connection:
            self.assertEqual(list_workspaces(connection, "user-a"), [])
            row = connection.execute("SELECT COUNT(*) AS n FROM workspaces").fetchone()
            self.assertEqual(row["n"], 0)

    def test_demo_loader_defaults_to_separate_database(self) -> None:
        config = StartupConfig(DEMO_ENV_FILE)
        self.assertEqual(config.database(purpose="demo"), ROOT / "data" / "demo.db")
        self.assertEqual(DEMO_WORKSPACE_ID, "ws-station")

    def test_source_dry_run_reports_request_without_creating_database(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "unopened.db"
            config = write_config(path.with_suffix(".env"), BEAM_DB_PATH=path)
            env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
            args = [sys.executable, "-B", str(ROOT / "scripts/fetch_source.py"), "--workspace", "test-station",
                    "--start", "2027-02-01", "--end", "2027-02-05", "--env-file", str(config)]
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
        DEMO_DB_DIR.mkdir(parents=True, exist_ok=True)
        directory = Path(tempfile.mkdtemp(prefix="beamplanner-seed-", dir=DEMO_DB_DIR))
        self.addCleanup(shutil.rmtree, directory, ignore_errors=True)
        db_path = directory / "seed.db"
        config = write_config(directory / "demo.env", BEAM_TARGET_SOURCE="demo", BEAM_DB_PATH=db_path,
                              BEAM_EQUIPMENT_CONFIG=EQUIPMENT_FIXTURE)
        script = ROOT / "scripts" / "demo_scenario.py"
        env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
        common = [sys.executable, str(script), "empty", "--env-file", str(config)]
        injection = [sys.executable, str(script), "inject", "--env-file", str(config), "--username", "demo-ops"]
        unprepared = subprocess.run(injection, capture_output=True, encoding="utf-8", env=env)
        self.assertEqual(unprepared.returncode, 1)
        self.assertIn("先用 empty 或 full", unprepared.stdout)
        self.assertFalse(db_path.exists())
        created = subprocess.run(common + ["--username", "demo-ops"], capture_output=True, encoding="utf-8", env=env)
        self.assertEqual(created.returncode, 0, created.stdout + created.stderr)
        injected = subprocess.run(injection, capture_output=True, encoding="utf-8", env=env)
        self.assertEqual(injected.returncode, 0, injected.stdout + injected.stderr)
        self.assertIn("proposals=3", injected.stdout)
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

    def test_state_commands_report_legacy_catalog_without_traceback(self):
        DEMO_DB_DIR.mkdir(parents=True, exist_ok=True)
        temp = TempV2(directory=DEMO_DB_DIR)
        self.addCleanup(temp.cleanup)
        db_path = temp.settings.db_path
        config = write_config(temp.directory / "demo.env", BEAM_TARGET_SOURCE="demo", BEAM_DB_PATH=db_path)
        commands = (["scripts/demo_scenario.py", "status"], ["scripts/inspect_state.py"])
        with session(db_path) as connection:
            catalog = latest_catalog(connection, temp.workspace)
            coverage = catalog["coverage"]
            del coverage["target_revisions"]
            connection.execute("UPDATE catalog_versions SET coverage=? WHERE id=?", (json.dumps(coverage), catalog["id"]))
        for command in commands:
            with self.subTest(command=command[0]):
                env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
                result = subprocess.run([sys.executable, "-B", *command, "--workspace", temp.workspace, "--env-file", str(config)],
                                        cwd=ROOT, capture_output=True, encoding="utf-8", env=env)
                self.assertEqual(result.returncode, 1)
                output = result.stdout + result.stderr
                self.assertIn(catalog["id"], output)
                self.assertIn("该目录为旧格式，请重新生成年度目录", output)
                self.assertNotIn("Traceback", output)

    def test_demo_reset_preserves_other_workspaces_and_shared_targets(self):
        DEMO_DB_DIR.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=DEMO_DB_DIR) as directory:
            path = Path(directory) / "demo.db"
            config = write_config(path.with_suffix(".env"), BEAM_TARGET_SOURCE="demo", BEAM_DB_PATH=path,
                                  BEAM_EQUIPMENT_CONFIG=EQUIPMENT_FIXTURE)

            def scenario(command, workspace, *args):
                return subprocess.run([sys.executable, "-X", "utf8", str(ROOT / "scripts/demo_scenario.py"),
                                       command, "--workspace", workspace, "--env-file", str(config), *args],
                                      capture_output=True, encoding="utf-8", timeout=15)

            full = scenario("full", "ws-first", "--targets", "8")
            self.assertEqual(full.returncode, 0, full.stdout + full.stderr)
            with session(path) as db:
                original = latest_catalog(db, "ws-first")["id"]
                target_count = db.execute("SELECT count(*) FROM targets").fetchone()[0]
            reset = scenario("empty", "ws-second")
            self.assertEqual(reset.returncode, 1)
            self.assertIn("工作区 ws-first 仍在使用共享目标", reset.stdout)
            with session(path) as db:
                self.assertEqual(db.execute("SELECT count(*) FROM targets").fetchone()[0], target_count)
                self.assertEqual(latest_catalog(db, "ws-first")["id"], original)
                self.assertIsNone(get_workspace(db, "ws-second"))
            same_workspace = scenario("empty", "ws-first")
            self.assertEqual(same_workspace.returncode, 0, same_workspace.stdout + same_workspace.stderr)
            with session(path) as db:
                self.assertEqual(db.execute("SELECT count(*) FROM targets").fetchone()[0], 0)


if __name__ == "__main__":
    unittest.main()

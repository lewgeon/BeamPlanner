from __future__ import annotations

import os
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from tests.support import EQUIPMENT_FIXTURE, FIXTURE_DIR, ROOT, TempV2, write_config, write_service_config

from beamplanner.config import DEMO_DB_DIR, SMOKE_DB_DIR, ConfigError, EquipmentProfileError, StartupConfig, load_equipment
from beamplanner.storage import get_proposal, init_db, session


class StartupConfigTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(TemporaryDirectory()))

    def run_script(self, script, *args, env=None):
        return subprocess.run([sys.executable, "-X", "utf8", script, *map(str, args)], cwd=ROOT,
                              capture_output=True, encoding="utf-8", env=env, timeout=10)

    def test_startup_migrates_legacy_proposal_preparation_columns(self):
        fixture = TempV2(directory=self.directory)
        self.addCleanup(fixture.cleanup)
        proposal = fixture.plan_demo_day()[0]
        with session(fixture.settings.db_path) as db:
            db.execute("ALTER TABLE proposals DROP COLUMN setup_seconds")
            db.execute("ALTER TABLE proposals DROP COLUMN setup_scope")

        init_db(fixture.settings.db_path)
        init_db(fixture.settings.db_path)
        with session(fixture.settings.db_path) as db:
            migrated = get_proposal(db, fixture.workspace, proposal["id"])
        self.assertEqual((migrated["setup_seconds"], migrated["setup_scope"]), (0, "window"))
        self.assertEqual(migrated["start_utc"], proposal["start_utc"])
        self.assertEqual(migrated["duration_s"], proposal["duration_s"])
        self.assertEqual(fixture.plan_demo_day()[0]["setup_seconds"], proposal["setup_seconds"])

    def test_run_uses_selected_file_without_environment_overrides(self):
        from run import main

        product = write_service_config(self.directory / "product.env", BEAM_TARGET_SOURCE="real", BEAM_PORT=8123)
        demo = write_service_config(self.directory / "demo.env", BEAM_DB_PATH="data/demo.db", BEAM_PORT=8234)
        for file, source, port, database in (
            (product, "real", 8123, self.directory / "product.db"),
            (demo, "demo", 8234, ROOT / "data/demo.db"),
        ):
            conflicting = {"BEAM_TARGET_SOURCE": "demo" if source == "real" else "real",
                           "BEAM_PORT": "8142", "BEAM_DB_PATH": "contrary.db"}
            with self.subTest(source=source), patch.dict(os.environ, conflicting), \
                 patch.object(sys, "argv", ["run.py", "--env-file", str(file)]), \
                 patch("app.server.serve") as serve:
                main()
                settings = serve.call_args.kwargs["settings"]
                self.assertEqual((settings.target_source, settings.port, settings.db_path), (source, port, database))
                self.assertEqual({key: os.environ[key] for key in conflicting}, conflicting)

        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(StartupConfig(product).settings().release_id, "test-release")
            self.assertEqual(StartupConfig(demo).settings().port, 8234)
            self.assertEqual(dict(os.environ), {})

    def test_run_rejects_command_line_configuration_overrides(self):
        database = self.directory / "unused.db"
        config = write_service_config(self.directory / "startup.env", BEAM_DB_PATH=database)
        for flag, value in (("--host", "127.0.0.1"), ("--port", "8123")):
            with self.subTest(flag=flag):
                result = self.run_script("run.py", "--env-file", config, flag, value)
                self.assertEqual(result.returncode, 2)
                self.assertIn(f"unrecognized arguments: {flag}", result.stderr)
                self.assertFalse(database.exists())

    def test_invalid_input_is_reported_before_database_creation(self):
        database = self.directory / "unused.db"
        file = self.directory / "invalid.env"
        missing = self.run_script("run.py", "--env-file", file)
        self.assertNotEqual(missing.returncode, 0)
        self.assertIn(str(file), missing.stderr)
        for fields, expected in (({"BEAM_DB_PATH": database}, "BEAM_TARGET_SOURCE"),
                                 ({"BEAM_PORT": "bad"}, "BEAM_PORT"),
                                 ({"BEAM_HOST": "http://127.0.0.1"}, "BEAM_HOST"),
                                 ({"BEAM_RELEASE_ID": ""}, "BEAM_RELEASE_ID"),
                                 ({"BEAM_DB_PATH": " "}, "BEAM_DB_PATH")):
            with self.subTest(expected=expected):
                if expected == "BEAM_TARGET_SOURCE":
                    write_config(file, **fields)
                else:
                    write_service_config(file, **{"BEAM_DB_PATH": database, **fields})
                result = self.run_script("run.py", "--env-file", file)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(str(file), result.stderr)
                self.assertIn(expected, result.stderr)
                self.assertFalse(database.exists())

    def test_reserved_database_paths_are_rejected_by_real_and_smoke_entry_points(self):
        for database in ("data/demo.db", "tmp/demo/reserved.db", "tmp/smoke/reserved.db"):
            file = write_config(self.directory / "real.env", BEAM_TARGET_SOURCE="real", BEAM_DB_PATH=database)
            result = self.run_script("scripts/init_targets.py", "--env-file", file, "--dry-run")
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("BEAM_DB_PATH", result.stderr)
        file = write_service_config(self.directory / "smoke.env", BEAM_DB_PATH="data/beamplanner.db")
        result = self.run_script("scripts/smoke_flow.py", "--env-file", file)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("tmp/smoke/", result.stderr)

    def test_smoke_accepts_only_its_fields_and_an_unused_database(self):
        SMOKE_DB_DIR.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=SMOKE_DB_DIR) as directory:
            database = Path(directory) / "unused.db"
            config = write_config(self.directory / "smoke.env", BEAM_TARGET_SOURCE="demo", BEAM_DB_PATH=database,
                                  BEAM_FIXTURE_DIR=FIXTURE_DIR, BEAM_EQUIPMENT_CONFIG=EQUIPMENT_FIXTURE)
            command = ("scripts/smoke_flow.py", "--env-file", config, "--replay-at", "2026-12-01T00:00:00Z")
            result = self.run_script(*command)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn("smoke passed", result.stdout)
            rerun = self.run_script(*command)
            self.assertNotEqual(rerun.returncode, 0)
            self.assertIn("尚未创建", rerun.stderr)

    def test_invalid_demo_equipment_is_reported_before_creating_a_database(self):
        DEMO_DB_DIR.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=DEMO_DB_DIR) as directory:
            database = Path(directory) / "unused.db"
            equipment = self.directory / "broken.toml"
            config = write_config(self.directory / "demo.env", BEAM_TARGET_SOURCE="demo", BEAM_DB_PATH=database,
                                  BEAM_EQUIPMENT_CONFIG=equipment)
            valid = EQUIPMENT_FIXTURE.read_text(encoding="utf-8")
            for content, error in (("bad =", "BEAM_EQUIPMENT_CONFIG"),
                                   (valid.replace('setup_scope = "pre"', 'setup_scope = "PRE"'), "setup_scope")):
                with self.subTest(error=error):
                    equipment.write_text(content, encoding="utf-8")
                    result = self.run_script("scripts/demo_scenario.py", "empty", "--env-file", config)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn(error, result.stdout)
                    self.assertIn(str(config), result.stdout)
                    self.assertFalse(database.exists())
            equipment.write_text(valid.replace('setup_scope = "pre"', ''), encoding="utf-8")
            result = self.run_script("scripts/demo_scenario.py", "empty", "--env-file", config)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertTrue(database.is_file())

    def test_equipment_methods_allow_absence_and_reject_invalid_toml_entries(self):
        path = self.directory / "equipment.toml"
        valid = EQUIPMENT_FIXTURE.read_text(encoding="utf-8")
        default = 'supported_methods = ["range_rate"]'
        for entry in ('supported_methods = 42', 'supported_methods = "range_rate"', 'supported_methods = []',
                      'supported_methods = [42]', 'supported_methods = ["spectroscopy"]'):
            with self.subTest(entry=entry), self.assertRaisesRegex(EquipmentProfileError, "supported_methods"):
                path.write_text(valid.replace(default, entry, 1), encoding="utf-8")
                load_equipment(path)
        for entry, expected in (("", None), (default, ["range_rate"]),
                                ('supported_methods = ["imaging"]', ["imaging"])):
            with self.subTest(entry=entry):
                path.write_text(valid.replace(default, entry, 1), encoding="utf-8")
                self.assertEqual(load_equipment(path)["constraints"].get("supported_methods"), expected)

    def test_duplicate_configuration_key_is_rejected(self):
        file = self.directory / "duplicate.env"
        file.write_text("BEAM_PORT=8122\nBEAM_PORT=8123\n", encoding="utf-8")
        with self.assertRaisesRegex(ConfigError, "重复设置 BEAM_PORT"):
            StartupConfig(file)

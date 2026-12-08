from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import threading
import unittest
from contextlib import closing, redirect_stdout
from dataclasses import replace
from datetime import date
from http.server import ThreadingHTTPServer
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.parse import parse_qs, urlencode, urlsplit

from tests.http_forms import FormClient
from tests.support import PLANNING_FIXTURE_TIME, ROOT, TempV2
from tests.test_real_acceptance import _load
from app.server import BeamHandler
from beamplanner.catalog import build_catalog, catalog_target_coverage, catalog_window_trace
from beamplanner.config import load_settings
from beamplanner.demo import synthetic_target
from beamplanner.events import ingest_event
from beamplanner.live_event import build_event_from_target
from beamplanner.sources import parse_sbdb_target
from beamplanner.storage import (
    get_target, init_db, latest_catalog, latest_profile, latest_schedule, list_proposals, save_profile, session,
)
from beamplanner.target_library import ImportRequest, get_library_target, import_library, library_details, prepare_batch
from beamplanner.utils import parse_iso
from scripts.demo_scripts.common import open_demo
from scripts.init_targets import main as init_targets


START = date(2027, 1, 1)


def request(*, resume=False, refresh=False, distance=None, start=None):
    return ImportRequest(start, None, distance, None, resume, refresh)


def offline_response(url: str):
    if "cad.api" in url:
        payload = _load("cad_2027.json")
        payload["count"] = len(payload["data"])
    else:
        designation = parse_qs(urlsplit(url).query)["sstr"][0]
        payload = _load(f"sbdb_{designation.lower().replace(' ', '_')}.json")
    return payload, json.dumps(payload), 200


class ImportTests(unittest.TestCase):
    def setUp(self):
        temp_root = ROOT / "tmp"
        temp_root.mkdir(exist_ok=True)
        directory = self.enterContext(TemporaryDirectory(dir=temp_root, prefix="target-import-"))
        self.path = os.path.join(directory, "real.db")
        init_db(self.path)
        self.db = self.enterContext(session(self.path))

    def test_initialization_resume_and_range_refresh(self):
        plan, skipped = prepare_batch(self.db, request(start=START), today=START)
        self.assertFalse(skipped)
        self.assertEqual((plan["dist_max_au"], plan["threshold_source"]), (0.2, "default"))

        def fail_one(url):
            if "sstr=462238" in url:
                raise ValueError("HTTP 503")
            return offline_response(url)

        with patch("beamplanner.sources.fetch_json", side_effect=fail_one) as fetch:
            partial = import_library(self.db, plan)
        self.assertEqual(fetch.call_count, 11)
        self.assertEqual(partial["status"], "partial")
        self.assertEqual(partial["cad_event_count"], 12)
        self.assertEqual(partial["unique_target_count"], 11)
        self.assertEqual(partial["sbdb_ready_count"], 9)
        self.assertEqual(partial["failed_designations"], {"462238": "HTTP 503"})
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM workspaces").fetchone()[0], 0)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM events").fetchone()[0], 0)
        with self.assertRaisesRegex(ValueError, "--resume"):
            prepare_batch(self.db, request(start=START), today=START)

        plan, _ = prepare_batch(self.db, request(resume=True), today=date(2027, 2, 10))
        with patch("beamplanner.sources.fetch_json", side_effect=offline_response) as fetch:
            complete = import_library(self.db, plan)
        self.assertEqual(fetch.call_count, 1)
        self.assertIn("sstr=462238", fetch.call_args.args[0])
        self.assertEqual(complete["sbdb_ready_count"], 10)
        self.assertTrue(prepare_batch(self.db, request(start=START), today=START)[1])
        ready = {item["designation"]: item["sbdb_snapshot_id"] for item in library_details(self.db).values()}

        def expanded_cad(url):
            payload, _, status = offline_response(url)
            sample = list(payload["data"][0])
            sample[payload["fields"].index("des")] = "2027 NEW"
            for previous in payload["data"]:
                if previous[payload["fields"].index("des")] == "2020 LV":
                    previous[payload["fields"].index("diameter")] = "0.123"
            payload["data"].append(sample)
            payload["count"] = len(payload["data"])
            return payload, json.dumps(payload), status

        plan, _ = prepare_batch(self.db, request(refresh=True, distance=0.6), today=START)
        with patch("beamplanner.sources.fetch_json", side_effect=expanded_cad) as fetch:
            expanded = import_library(self.db, plan)
        self.assertEqual(fetch.call_count, 1)
        self.assertIn("dist-max=0.6", fetch.call_args.args[0])
        self.assertEqual((expanded["threshold_source"], expanded["unique_target_count"]), ("cli", 12))
        self.assertEqual(expanded["selected_target_count"], 0)
        for detail in library_details(self.db).values():
            self.assertEqual(detail["sbdb_snapshot_id"], ready.get(detail["designation"]))
            if detail["designation"] == "2020 LV":
                self.assertEqual(get_target(self.db, detail["target_id"])["physical"]["diameter_km"], 0.123)
        with self.assertRaisesRegex(ValueError, "独立的演示库"):
            with open_demo(replace(load_settings(), db_path=ROOT / self.path)):
                self.fail("真实库不应进入演示脚本的写入口")
        self.assertEqual(len(library_details(self.db)), 12)

    def test_cad_failure_resumes_from_query_and_empty_query_is_complete(self):
        plan, _ = prepare_batch(self.db, request(), today=START)
        with patch("beamplanner.sources.fetch_json", side_effect=ValueError("HTTP 503")):
            self.assertEqual(import_library(self.db, plan)["status"], "failed")
        plan, _ = prepare_batch(self.db, request(resume=True), today=date(2027, 3, 1))
        payload = {"count": 0}
        with patch("beamplanner.sources.fetch_json", return_value=(payload, json.dumps(payload), 200)) as fetch:
            final = import_library(self.db, plan)
        self.assertIn("date-min=2027-01-01", fetch.call_args.args[0])
        self.assertEqual(final["status"], "complete")
        self.assertTrue(final["cad_query_empty"])
        self.assertEqual(final["zero_result_designations"], [])
        self.db.execute("INSERT INTO workspaces(id, name, created_at) VALUES('ws-larger', 'Wide', '2026-01-01')")
        save_profile(self.db, "ws-larger", _load("profile_demo1.json"))
        with self.assertRaisesRegex(ValueError, "--refresh-range"):
            prepare_batch(self.db, request(), today=START)
        self.assertEqual(prepare_batch(self.db, request(refresh=True), today=START)[0]["dist_max_au"], 0.6)

    def test_malformed_cad_response_can_resume_without_partial_archives(self):
        plan, _ = prepare_batch(self.db, request(), today=START)
        payload, _, status = offline_response("cad.api")
        for malformed, message in (({"count": 12}, "fields 或 data"),
                                   ({**payload, "data": [payload["data"][0][:-1], *payload["data"][1:]]}, "第 1 行")):
            with self.subTest(message=message):
                with patch("beamplanner.sources.fetch_json", return_value=(malformed, json.dumps(malformed), status)):
                    failed = import_library(self.db, plan)
                self.assertEqual(failed["status"], "failed")
                self.assertIn(message, failed["cad_error"])
                self.assertIsNone(failed["cad_snapshot_sha256"])
                self.assertEqual(library_details(self.db), {})
                plan, _ = prepare_batch(self.db, request(resume=True), today=START)
        with patch("beamplanner.sources.fetch_json", side_effect=offline_response):
            self.assertEqual(import_library(self.db, plan)["status"], "complete")

    def test_cad_keeps_last_day_and_excludes_midnight_before_deduplication(self):
        def provider(url):
            payload, raw, status = offline_response(url)
            if "cad.api" in url:
                self.assertEqual(parse_qs(urlsplit(url).query)["date-max"], ["2028-01-01"])
                row = dict(zip(payload["fields"], payload["data"][0]))
                for designation, jd, distance in (("FINE", 2461771.25, "0.15"),
                                                  ("FINE", 2461771.5, "0.05"), ("NEXT", 2461771.5, "0.01")):
                    added = {**row, "des": designation, "jd": jd, "dist": distance, "diameter": None}
                    payload["data"].append([added[name] for name in payload["fields"]])
                payload["count"] = len(payload["data"])
                raw = json.dumps(payload)
            return payload, raw, status

        plan, _ = prepare_batch(self.db, request(), today=START)
        with patch("beamplanner.sources.fetch_json", side_effect=provider):
            final = import_library(self.db, plan)
        details = {row["designation"]: row for row in library_details(self.db).values()}
        self.assertEqual(final["cad_event_count"], 15)
        self.assertNotIn("NEXT", details)
        self.assertEqual(details["FINE"]["approach"]["tdb_jd"], 2461771.25)

    def test_malformed_sbdb_responses_are_recorded_per_target(self):
        def provider(url):
            payload, _, status = offline_response(url)
            if "sstr=462238" in url:
                payload["orbit"] = [payload["orbit"]]
            elif "sstr=7341" in url:
                del payload["orbit"]["elements"]
            return payload, json.dumps(payload), status

        plan, _ = prepare_batch(self.db, request(), today=START)
        with patch("beamplanner.sources.fetch_json", side_effect=provider):
            partial = import_library(self.db, plan)
        self.assertEqual(partial["status"], "partial")
        self.assertEqual(partial["sbdb_ready_count"], 8)
        self.assertIn("orbit 需要轨道对象", partial["failed_designations"]["462238"])
        self.assertIn("orbit.elements", partial["failed_designations"]["7341"])
        details = {row["designation"]: row for row in library_details(self.db).values()}
        for designation in ("462238", "7341", "2020 LV"):
            self.assertIsNone(details[designation]["sbdb_snapshot_id"])
            self.assertIsNone(details[designation]["sbdb_target"])
        plan, _ = prepare_batch(self.db, request(resume=True), today=START)
        with patch("beamplanner.sources.fetch_json", side_effect=offline_response) as fetch:
            completed = import_library(self.db, plan)
        self.assertEqual(fetch.call_count, 2)
        self.assertEqual(completed["status"], "complete")
        self.assertEqual(completed["failed_designations"], {})
        details = {row["designation"]: row for row in library_details(self.db).values()}
        for designation in ("462238", "7341"):
            self.assertIsNotNone(details[designation]["sbdb_snapshot_id"])
            self.assertTrue(details[designation]["sbdb_target"]["elements"])

    def test_source_configuration_is_validated(self):
        for invalid in ("", "REAL", "fixture"):
            with self.subTest(invalid=invalid), patch.dict(os.environ, BEAM_TARGET_SOURCE=invalid):
                with self.assertRaisesRegex(ValueError, "BEAM_TARGET_SOURCE"):
                    load_settings()

    def test_demo_inject_refuses_old_real_database_before_migrating_it(self):
        old_db = Path(self.path).with_name("legacy.db")
        with closing(sqlite3.connect(old_db)) as db, db:
            db.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
            db.execute("CREATE TABLE targets (id TEXT PRIMARY KEY, is_synthetic INTEGER NOT NULL)")
            db.execute("INSERT INTO meta(key, value) VALUES('schema_version', '10')")
            db.execute("INSERT INTO targets(id, is_synthetic) VALUES('old-jpl', 0)")
        with patch.dict(os.environ, BEAM_DB_PATH="data/beamplanner.db"):
            command = subprocess.run([sys.executable, str(ROOT / "scripts/demo_scenario.py"), "inject", "--db", str(old_db)],
                                     capture_output=True, encoding="utf-8", env={**os.environ, "PYTHONUTF8": "1"})
        self.assertEqual(command.returncode, 1, command.stderr)
        self.assertIn("此数据库含真实目标", command.stdout)
        with closing(sqlite3.connect(old_db)) as db:
            self.assertEqual(db.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0], "10")
            self.assertIsNone(db.execute("SELECT name FROM sqlite_master WHERE name='global_source_snapshots'").fetchone())

    def test_cli_records_sbdb_no_match_without_retry(self):
        def provider(url):
            if "sstr=462238" in url:
                payload = {"message": "specified object was not found"}
                return payload, json.dumps(payload), 200
            return offline_response(url)

        args = ["init_targets.py", "--source", "real", "--db", self.path, "--start", "2027-01-01"]
        stdout = StringIO()
        with patch.object(sys, "argv", args), patch("beamplanner.sources.fetch_json", side_effect=provider) as fetch:
            with redirect_stdout(stdout):
                self.assertEqual(init_targets(), 0)
                self.assertEqual(init_targets(), 0)
        first, second = map(json.loads, stdout.getvalue().splitlines())
        self.assertEqual(first["zero_result_designations"], ["462238"])
        self.assertEqual(first["failed_designations"], {})
        self.assertEqual(first["sbdb_ready_count"], 9)
        self.assertTrue(second["skipped"])
        self.assertEqual(fetch.call_count, 11)

    def test_event_first_does_not_supply_the_library_diameter(self):
        self.db.execute("INSERT INTO workspaces(id, name, created_at) VALUES('ws-event', 'Event', '2026-01-01')")
        profile = _load("profile_demo1.json")
        save_profile(self.db, "ws-event", profile)
        target = parse_sbdb_target(_load("sbdb_7341.json"), designation="7341", snapshot_id=None, source_url="fixture")
        target["physical"]["diameter_km"] = 0.501
        event = build_event_from_target(target, "2027-01-20T00:00:00Z", "2027-01-30T00:00:00Z",
                                        coarse_step_s=3600, refine_step_s=60, source="jpl_cad+sbdb",
                                        data_nature="jpl_cad+sbdb", is_synthetic=False)
        ingest_event(self.db, workspace_id="ws-event", profile=profile, backfill=True, event=event)

        def without_sbdb_diameter(url):
            payload, body, status = offline_response(url)
            if "sstr=7341" in url:
                payload["phys_par"] = [item for item in payload["phys_par"] if item["name"] != "diameter"]
                body = json.dumps(payload)
            return payload, body, status

        with patch("beamplanner.sources.fetch_json", side_effect=without_sbdb_diameter):
            import_library(self.db, prepare_batch(self.db, request(start=START), today=START)[0])
        self.assertEqual(get_target(self.db, target["id"])["physical"]["diameter_km"], 0.501)
        self.assertEqual(get_library_target(self.db, target["id"])["physical"]["diameter_km"], 0.982)


class AssessmentTests(unittest.TestCase):
    def test_geometry_and_quality_require_distinct_inputs(self):
        for case, expected_status, expected_reason in (
            ("qualified", "qualified", ""),
            ("no_geometry", "no_geometry", "no_window"),
            ("missing_physical", "geometry_only", "missing_physical"),
            ("window_too_short", "geometry_only", "window_too_short"),
        ):
            with self.subTest(case=case):
                profile = _load("profile_demo1.json")
                target = parse_sbdb_target(_load("sbdb_7341.json"), designation="7341", snapshot_id=None, source_url="fixture")
                if case == "no_geometry":
                    profile["station"]["max_range_au"] = 0.01
                elif case == "missing_physical":
                    target["physical"]["albedo"] = None
                elif case == "window_too_short":
                    profile["constraints"]["max_continuous_seconds"] = 120
                catalog = build_catalog(
                    workspace_id="probe", profile=profile, targets=[target],
                    start=parse_iso("2027-01-22T00:00:00Z"), end=parse_iso("2027-01-23T00:00:00Z"),
                    parent=None, change_reason="reference assessment", coarse_step_s=3600, refine_step_s=60,
                    target_source="real", target_sources={target["id"]: {"cad": 1, "sbdb": 2}},
                )
                expected_days = {"2027-01-22": [300, 900, 1800]} if case == "qualified" else {}
                self.assertEqual(catalog["coverage"]["target_assessments"][target["id"]],
                                 {"status": expected_status, "reason": expected_reason, "days": expected_days})


class TargetLibraryHTTPTests(FormClient, unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("app.server.utcnow", return_value=PLANNING_FIXTURE_TIME))
        self.temp = TempV2(target_count=8)
        self.addCleanup(self.temp.cleanup)
        self.workspace = self.temp.workspace

        class Handler(BeamHandler):
            def log_message(self, *args):
                pass

        Handler.settings = replace(self.temp.settings, target_source="real")
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.assertEqual(self.sign_in(self.temp.user["username"], self.temp.password)[0], 303)

    def _submit(self, action, **fields):
        status, location, _ = self.request(f"/actions/{action}", {**fields, "workspace": self.workspace,
                                                                "csrf": self.csrf_at("/")})
        self.assertEqual(status, 303)
        return location, self.request(location)[2]

    def test_demo_mode_regenerates_catalog_and_plans_synthetic_target(self):
        handler = self.server.RequestHandlerClass
        handler.settings = replace(handler.settings, target_source="demo")
        target_id = synthetic_target(2)["id"]
        with session(self.temp.settings.db_path) as db:
            original_id = latest_catalog(db, self.workspace)["id"]
            self.assertEqual(library_details(db), {})
        self._submit("survey")
        with session(self.temp.settings.db_path) as db:
            demo = latest_catalog(db, self.workspace)
            self.assertNotEqual(demo["id"], original_id)
            self.assertEqual(demo["coverage"]["target_source"], "demo")
            self.assertIn(target_id, catalog_target_coverage(demo))
            self.assertTrue(all(row["is_synthetic"] for row in demo["opportunities"]))
        self._submit("generate_day_proposals", catalog=demo["id"], target=target_id, day="2027-01-01", mode="target")
        with session(self.temp.settings.db_path) as db:
            self.assertTrue(list_proposals(db, self.workspace, demo["id"], target_id=target_id))

    def test_real_library_day_plan_and_cross_source_rejection(self):
        self.assertIn("真实目标库未初始化", self.request("/?library=1")[2])
        with session(self.temp.settings.db_path) as db:
            other = _load("profile_demo1.json")
            other["station"]["max_range_au"] = 0.2
            db.execute("INSERT INTO workspaces(id, name, created_at) VALUES('ws-short', 'Short', '2026-01-01')")
            save_profile(db, "ws-short", other)
            plan, _ = prepare_batch(db, request(start=START), today=START)
            self.assertEqual((plan["dist_max_au"], plan["threshold_source"]), (0.6, "equipment"))
            with patch("beamplanner.sources.fetch_json", side_effect=offline_response):
                import_library(db, plan)
            ids = {item["designation"]: key for key, item in library_details(db).items()}
            original = get_target(db, ids["7341"])
            updated = {**original, "orbit_version": "jpl-event-update",
                       "elements": {**original["elements"], "mean_anomaly_deg": 0.0}}
            event = build_event_from_target(updated, "2027-01-20T00:00:00Z", "2027-01-30T00:00:00Z",
                                            coarse_step_s=3600, refine_step_s=60, source="jpl_cad+sbdb",
                                            data_nature="jpl_cad+sbdb", is_synthetic=False)
            ingest_event(db, workspace_id=self.workspace, profile=latest_profile(db, self.workspace),
                         backfill=True, event=event)
            self.assertEqual(get_target(db, ids["7341"])["orbit_version"], "jpl-event-update")
        blocked = lambda designation: "/?" + urlencode({"library": 1, "library_target": ids[designation]})
        self.assertIn("未评估", self.request(blocked("7341"))[2])
        self._submit("survey")
        with session(self.temp.settings.db_path) as db:
            catalog = latest_catalog(db, self.workspace)
            assessments = catalog["coverage"]["target_assessments"]
            self.assertEqual(assessments[ids["462238"]]["status"], "quality_failed")
            self.assertNotIn(ids["2020 LV"], assessments)
            self.assertEqual(catalog["coverage"]["target_revisions"][ids["7341"]][0], original["orbit_version"])
            qualified = assessments[ids["7341"]]["days"]
            day = next(day for day, durations in qualified.items() if len(durations) == 1)
            other_day = next(str(item) for item in sorted(catalog_target_coverage(catalog)[ids["7341"]]["dates"])
                             if str(item) not in qualified)
        full_detail = self.request(blocked("462238"))[2]
        self.assertIn("几何可见，质量未达标", full_detail)
        self.assertNotIn("/actions/generate_day_proposals", full_detail)
        self.assertIn("/actions/generate_day_proposals", self.request(blocked("7341"))[2])
        expected = dict(target=ids["7341"], catalog=catalog["id"], mode="target")
        self.assertIn("没有达到质量门限", self._submit("generate_day_proposals", day=other_day, **expected)[1])
        self._submit("generate_day_proposals", day=day, **expected)
        with session(self.temp.settings.db_path) as db:
            candidates = list_proposals(db, self.workspace, catalog["id"])
            self.assertEqual({p["duration_s"] for p in candidates}, set(qualified[day]))
            proposal = candidates[0]
            trace = catalog_window_trace(proposal)
            self.assertIsNotNone(proposal["target_input_hash"])
            self.assertEqual(proposal["target_orbit_version"], original["orbit_version"])
            self.assertIsNone(proposal["target_snapshot_id"])
            self.assertEqual(set(trace["source_refs"]), {"cad", "sbdb"})
            original_schedule = latest_schedule(db, self.workspace)["id"]
        snapshot_path = "/api/target-snapshot?" + urlencode({"id": trace["source_refs"]["sbdb"], "workspace": self.workspace})
        status, _, payload = self.request(snapshot_path)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(payload), _load("sbdb_7341.json"))
        preview_url, _ = self._submit("preview", proposal_id=proposal["id"])
        preview_id = parse_qs(urlsplit(preview_url).query)["preview"][0]
        handler = self.server.RequestHandlerClass
        handler.settings = replace(handler.settings, target_source="demo")
        self.assertEqual(self.request("/?" + urlencode({"catalog": catalog["id"]}))[0], 200)
        for action, fields in (
            ("generate_day_proposals", {**expected, "day": day}),
            ("preview", {"proposal_id": proposal["id"]}),
            ("confirm", {"preview_id": preview_id, "idempotency_key": "switched"}),
        ):
            with self.subTest(action=action):
                self.assertIn("数据来源与当前模式不匹配", self._submit(action, **fields)[1])
        with session(self.temp.settings.db_path) as db:
            self.assertEqual(latest_schedule(db, self.workspace)["id"], original_schedule)
            self.assertEqual([item["id"] for item in list_proposals(db, self.workspace, catalog["id"])],
                             [item["id"] for item in candidates])
        handler.settings = replace(handler.settings, target_source="real")
        self._submit("confirm", preview_id=preview_id, idempotency_key="real-publish")
        with session(self.temp.settings.db_path) as db:
            self.assertNotEqual(latest_schedule(db, self.workspace)["id"], original_schedule)

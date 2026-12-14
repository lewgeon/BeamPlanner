from __future__ import annotations

import shutil
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlencode, urlsplit

from tests.support import PLANNING_FIXTURE_TIME

from app.onboarding import create_profile, create_station
from tests.http_forms import FormClient
from tests.test_ui_workbench import _Doc
from app.server import BeamHandler
from beamplanner.auth import create_user
from beamplanner_status import CONFIRMED, PUBLISHED, READY
from beamplanner.storage import (
    add_workspace_member,
    create_workspace,
    get_preview,
    init_db,
    latest_profile,
    latest_schedule,
    list_schedule_history,
    list_workspaces,
    session,
)

FORM = {
    "workspace_name": "测试观测站",
    "latitude_deg": "40",
    "longitude_deg": "116",
    "altitude_m": "100",
    "min_elevation_deg": "15",
    "max_range_au": "0.6",
    "frequency_ghz": "8.56",
    "tx_power_kw": "1000",
    "tx_gain_db": "78",
    "rx_gain_db": "78",
    "system_temperature_k": "150",
    "loss_db": "3",
    "bandwidth_mhz": "1000",
    "min_snr_db": "10",
    "setup_seconds": "480",
    "max_continuous_seconds": "1800",
}


class OnboardingServiceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = Path(tempfile.mkdtemp(prefix="beamplanner-onb-"))
        self.db_path = self.directory / "onb.db"
        init_db(self.db_path)
        with session(self.db_path) as connection:
            self.user = create_user(connection, "newuser", "secret123")

    def tearDown(self) -> None:
        shutil.rmtree(self.directory, ignore_errors=True)

    def test_create_station_builds_workspace_and_profile(self) -> None:
        with session(self.db_path) as connection:
            result = create_station(connection, self.user["id"], FORM["workspace_name"], FORM)

        workspace_id = result["workspace"]["id"]
        self.assertTrue(workspace_id.startswith("ws-"))
        with session(self.db_path) as connection:
            workspaces = list_workspaces(connection, self.user["id"])
            self.assertEqual(len(workspaces), 1)
            self.assertEqual(workspaces[0]["role"], "owner")
            profile = latest_profile(connection, workspace_id)
            self.assertIsNotNone(profile)
            self.assertEqual(profile["identity"]["version"], "1")
            self.assertEqual(profile["station"]["latitude_deg"], 40.0)
            self.assertEqual(profile["radar"]["frequency_hz"], 8.56e9)

    def test_invalid_field_rolls_back_workspace(self) -> None:
        bad = {**FORM, "latitude_deg": "200"}
        with session(self.db_path) as connection:
            with self.assertRaises(ValueError):
                create_station(connection, self.user["id"], FORM["workspace_name"], bad)
        with session(self.db_path) as connection:
            self.assertEqual(list_workspaces(connection, self.user["id"]), [])

    def test_empty_workspace_name_is_rejected(self) -> None:
        with session(self.db_path) as connection:
            with self.assertRaises(ValueError):
                create_station(connection, self.user["id"], "   ", FORM)

    def test_create_profile_only_once(self) -> None:
        with session(self.db_path) as connection:
            create_workspace(
                connection,
                "ws-empty",
                "空工作区",
                simulation=True,
            )
            add_workspace_member(connection, "ws-empty", self.user["id"], role="owner")

        with session(self.db_path) as connection:
            result = create_profile(connection, "ws-empty", self.user["id"], FORM)
            self.assertEqual(result["profile"]["identity"]["version"], "1")

        with session(self.db_path) as connection:
            with self.assertRaises(ValueError):
                create_profile(connection, "ws-empty", self.user["id"], FORM)


class OnboardingHTTPTests(FormClient, unittest.TestCase):
    def setUp(self) -> None:
        self.directory = Path(tempfile.mkdtemp(prefix="beamplanner-onb-http-"))
        self.addCleanup(shutil.rmtree, self.directory, ignore_errors=True)
        self.settings = None
        from dataclasses import replace

        from tests.support import fixture_settings

        self.settings = replace(fixture_settings(), db_path=self.directory / "onb.db")
        init_db(self.settings.db_path)
        with session(self.settings.db_path) as connection:
            self.user = create_user(connection, "newuser", "secret123")

        class Handler(BeamHandler):
            def log_message(self, *args):
                pass

        Handler.settings = self.settings
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.cookie = ""

    def login(self):
        return self.sign_in("newuser", "secret123")

    def test_login_without_workspace_redirects_to_onboarding(self) -> None:
        status, location, _ = self.login()
        self.assertEqual(status, 303)
        self.assertEqual(location, "/onboarding")

    def test_onboarding_page_and_submission_create_workspace(self) -> None:
        self.login()
        status, _, body = self.request("/onboarding")
        self.assertEqual(status, 200)
        self.assertIn("建立观测站", body)
        self.assertIn('name="workspace_name"', body)

        with patch("app.onboarding.add_workspace_member", side_effect=ValueError("成员写入失败")):
            status, _, body = self.request("/actions/onboarding", {**FORM, "csrf": self.csrf_at("/onboarding")})
        self.assertEqual(status, 422)
        self.assertIn("成员写入失败", body)
        with session(self.settings.db_path) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM workspaces").fetchone()[0], 0)

        status, location, _ = self.request(
            "/actions/onboarding", {**FORM, "csrf": self.csrf_at("/onboarding")}
        )
        self.assertEqual(status, 303)
        self.assertIn("workspace=", location)

        status, _, body = self.request(location)
        self.assertEqual(status, 200)
        self.assertIn("设备能力", body)

        status, location, _ = self.request("/onboarding")
        self.assertEqual(status, 303)
        self.assertEqual(location, "/")

    def test_invalid_onboarding_returns_form_with_error(self) -> None:
        self.login()
        status, _, body = self.request(
            "/actions/onboarding", {**FORM, "latitude_deg": "200", "csrf": self.csrf_at("/onboarding")}
        )
        self.assertEqual(status, 422)
        self.assertIn("纬度", body)
        self.assertIn("测试观测站", body)

    def test_first_publication_from_web_onboarding_and_concurrent_empty_previews(self) -> None:
        self.enterContext(patch("app.server.utcnow", return_value=PLANNING_FIXTURE_TIME))
        self.assertEqual(self.login()[1], "/onboarding")
        status, location, _ = self.request("/actions/onboarding", {**FORM, "csrf": self.csrf_at("/onboarding")})
        self.assertEqual(status, 303)
        workspace = parse_qs(urlsplit(location).query)["workspace"][0]
        schedule_url = "/?" + urlencode({"workspace": workspace, "tab": "schedule"})
        self.assertIn("尚无已发布日程", self.request(schedule_url)[2])
        csrf = self.csrf_at(location)
        fields = {"workspace": workspace, "csrf": csrf}
        with session(self.settings.db_path) as db:
            self.assertIsNone(latest_schedule(db, workspace))
        status, event_location, _ = self.request("/actions/inject_event", {**fields, "event_key": "evt-2027-tc3-live"})
        self.assertEqual(status, 303)
        event = _Doc(self.request(event_location)[2])
        choices = [n.attrs["href"] for n in event.by_class("op-option")]
        self.assertGreaterEqual(len(choices), 2)
        confirmations = []
        for href in choices[:2]:
            proposal = _Doc(self.request(href)[2])
            decision = proposal.by_class("op-decision")[0]
            self.assertIn("当前日程为空", decision.deep_text())
            self.assertNotIn("disabled", next(n for n in decision.walk() if n.tag == "button").attrs)
            proposal_id = parse_qs(urlsplit(href).query)["proposal"][0]
            status, preview_url, _ = self.request("/actions/preview", {**fields, "proposal_id": proposal_id})
            self.assertEqual(status, 303)
            view = _Doc(self.request(preview_url)[2])
            self.assertIn("确认后发布首版日程", view.by_id("sec-preview")[0].deep_text())
            self.assertIn("基准版本空日程", view.by_id("sec-preview")[0].deep_text())
            self.assertNotIn("disabled", view.by_class("op-confirm")[0].walk()[-1].attrs)
            preview_id = parse_qs(urlsplit(preview_url).query)["preview"][0]
            with session(self.settings.db_path) as db:
                preview = get_preview(db, workspace, preview_id)
                self.assertIsNone(preview["base_version_id"])
                self.assertEqual(preview["diff"]["kept"], [])
                self.assertEqual(preview["diff"]["removed"], [])
                self.assertEqual([item["proposal_id"] for item in preview["diff"]["added"]], [proposal_id])
            confirmations.append({**fields, "preview_id": preview_id, "idempotency_key": "confirm-" + preview_id})
        with session(self.settings.db_path) as db:
            self.assertEqual(list_schedule_history(db, workspace), [])
            self.assertEqual(db.execute("SELECT COUNT(*) FROM decisions WHERE workspace_id=?", (workspace,)).fetchone()[0], 0)

        barrier = threading.Barrier(2)

        def confirm(form):
            barrier.wait(timeout=5)
            return self.request("/actions/confirm", form)

        with ThreadPoolExecutor(max_workers=2) as pool:
            responses = list(pool.map(confirm, confirmations))
        self.assertTrue(all(status == 303 for status, _, _ in responses))
        results = [parse_qs(urlsplit(location).query) for _, location, _ in responses]
        winner = next(i for i, result in enumerate(results) if "version" in result)
        loser = 1 - winner
        version_id = results[winner]["version"][0]
        self.assertIn("基准日程版本已变化", results[loser]["msg"][0])
        loser_page = _Doc(self.request(responses[loser][1])[2])
        self.assertIn("基准日程已变化", loser_page.by_id("sec-preview")[0].deep_text())
        self.assertIn("disabled", loser_page.by_class("op-confirm")[0].walk()[-1].attrs)
        status, retry, _ = self.request("/actions/confirm", confirmations[winner])
        self.assertEqual(status, 303)
        self.assertEqual(parse_qs(urlsplit(retry).query)["version"], [version_id])
        self.assertIn("已打开原版本", self.request(retry)[2])
        losing_proposal = parse_qs(urlsplit(choices[loser]).query)["proposal"][0]
        status, fresh, _ = self.request("/actions/preview", {**fields, "proposal_id": losing_proposal})
        self.assertEqual(status, 303)
        fresh_id = parse_qs(urlsplit(fresh).query)["preview"][0]
        with session(self.settings.db_path) as db:
            current = latest_schedule(db, workspace)
            self.assertEqual(current["id"], version_id)
            self.assertIsNone(current["base_version_id"])
            self.assertEqual(current["status"], PUBLISHED)
            preview = get_preview(db, workspace, confirmations[winner]["preview_id"])
            self.assertEqual(preview["status"], CONFIRMED)
            self.assertEqual(len(current["items"]), 1)
            self.assertEqual(current["items"][0]["proposal_id"], preview["proposal_id"])
            self.assertEqual(get_preview(db, workspace, confirmations[loser]["preview_id"])["status"], READY)
            self.assertEqual(get_preview(db, workspace, fresh_id)["base_version_id"], version_id)
            self.assertEqual(len(list_schedule_history(db, workspace)), 1)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM decisions WHERE workspace_id=?", (workspace,)).fetchone()[0], 1)
        self.assertIn(f'data-version="{version_id}"', self.request(schedule_url)[2])

    def test_station_and_equipment_creation_report_all_invalid_fields_and_preserve_input(self):
        self.login()
        bad = {**FORM, "workspace_name": "", "longitude_deg": "-181", "setup_seconds": "1.5",
               "frequency_ghz": "8.56e", "tx_power_kw": "1.25e3"}
        for action, csrf_path, expected in (
            ("onboarding", "/onboarding", ["workspace_name", "longitude_deg", "frequency_ghz", "setup_seconds"]),
            ("equipment_create", "/", ["longitude_deg", "frequency_ghz", "setup_seconds"]),
        ):
            with self.subTest(action=action):
                if action == "equipment_create":
                    with session(self.settings.db_path) as db:
                        create_workspace(db, "west", "西站", simulation=True)
                        add_workspace_member(db, "west", self.user["id"], role="owner")
                status, _, body = self.request("/actions/" + action, {**bad, "workspace": "west", "csrf": self.csrf_at(csrf_path)})
                self.assertEqual(status, 422)
                page = _Doc(body)
                inputs = [node.attrs for node in page.tags("input")]
                invalid = [attrs for attrs in inputs if attrs.get("aria-invalid") == "true"]
                self.assertEqual([attrs["name"] for attrs in invalid], expected)
                self.assertEqual([attrs["name"] for attrs in inputs if "autofocus" in attrs], expected[:1])
                messages = {node.attrs["id"]: node.deep_text() for node in page.by_class("eq-field-error")}
                for attrs in invalid:
                    error_id = attrs["id"] + "-error"
                    self.assertTrue(messages[error_id])
                    self.assertIn(error_id, attrs["aria-describedby"].split())
                    self.assertEqual(attrs["value"], bad[attrs["name"]])
                self.assertIn("整数秒", messages["eq-setup_seconds-error"])
                self.assertIn("-180 至 180", messages["eq-longitude_deg-error"])
                self.assertIn("有限数值", messages["eq-frequency_ghz-error"])
                self.assertEqual(next(attrs["value"] for attrs in inputs if attrs["name"] == "tx_power_kw"), "1.25e3")
                with session(self.settings.db_path) as db:
                    self.assertIsNone(latest_profile(db, "west"))
                    expected_count = 1 if action == "equipment_create" else 0
                    self.assertEqual(len(list_workspaces(db, self.user["id"])), expected_count)


if __name__ == "__main__":
    unittest.main()

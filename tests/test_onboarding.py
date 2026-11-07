from __future__ import annotations

import shutil
import tempfile
import threading
import unittest
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlencode

import tests.support  # noqa: F401

from app.onboarding import create_profile, create_station
from app.server import CSRF_TOKEN, BeamHandler
from beamplanner.auth import create_user
from beamplanner.storage import (
    create_workspace,
    init_db,
    latest_profile,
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
            self.assertEqual(profile["version"], "1")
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
                user_id=self.user["id"],
                role="owner",
            )

        with session(self.db_path) as connection:
            result = create_profile(connection, "ws-empty", self.user["id"], FORM)
            self.assertEqual(result["profile"]["version"], "1")

        with session(self.db_path) as connection:
            with self.assertRaises(ValueError):
                create_profile(connection, "ws-empty", self.user["id"], FORM)


class OnboardingHTTPTests(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = Path(tempfile.mkdtemp(prefix="beamplanner-onb-http-"))
        self.addCleanup(shutil.rmtree, self.directory, ignore_errors=True)
        self.settings = None
        from dataclasses import replace

        from beamplanner.config import load_settings

        self.settings = replace(load_settings(), db_path=self.directory / "onb.db")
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

    def request(self, path: str, fields: dict[str, str] | None = None):
        connection = HTTPConnection(*self.server.server_address, timeout=20)
        try:
            headers = {}
            if self.cookie:
                headers["Cookie"] = self.cookie
            body = None
            if fields is not None:
                body = urlencode(fields)
                headers["Content-Type"] = "application/x-www-form-urlencoded"
            connection.request("GET" if fields is None else "POST", path, body=body, headers=headers)
            response = connection.getresponse()
            set_cookie = response.getheader("Set-Cookie")
            if set_cookie:
                self.cookie = set_cookie.split(";", 1)[0]
            return response.status, response.getheader("Location"), response.read().decode()
        finally:
            connection.close()

    def login(self):
        return self.request(
            "/actions/login",
            {"csrf": CSRF_TOKEN, "username": "newuser", "password": "secret123"},
        )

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

        status, location, _ = self.request(
            "/actions/onboarding", {**FORM, "csrf": CSRF_TOKEN}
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
            "/actions/onboarding", {**FORM, "latitude_deg": "200", "csrf": CSRF_TOKEN}
        )
        self.assertEqual(status, 422)
        self.assertIn("纬度", body)
        self.assertIn("测试观测站", body)


if __name__ == "__main__":
    unittest.main()
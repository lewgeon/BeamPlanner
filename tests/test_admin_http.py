from __future__ import annotations

import shutil
import tempfile
import threading
import unittest
from dataclasses import replace
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlencode

import tests.support  # noqa: F401

from app.server import CSRF_TOKEN, BeamHandler
from beamplanner.auth import create_user
from beamplanner.config import load_settings
from beamplanner.storage import init_db, session


class AdminHTTPTests(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = Path(tempfile.mkdtemp(prefix="beamplanner-admin-http-"))
        self.addCleanup(shutil.rmtree, self.directory, ignore_errors=True)
        settings = replace(load_settings(), db_path=self.directory / "admin.db")
        init_db(settings.db_path)
        with session(settings.db_path) as connection:
            self.admin = create_user(connection, "admin", "admin123", role="admin")
            self.member = create_user(connection, "member", "member123", role="member")

        class Handler(BeamHandler):
            def log_message(self, *args):
                pass

        Handler.settings = settings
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

    def login(self, username: str, password: str):
        return self.request(
            "/actions/login",
            {"csrf": CSRF_TOKEN, "username": username, "password": password},
        )

    def test_admin_login_goes_to_admin_page(self) -> None:
        status, location, _ = self.login("admin", "admin123")
        self.assertEqual(status, 303)
        self.assertEqual(location, "/admin")

        status, _, body = self.request("/admin")
        self.assertEqual(status, 200)
        self.assertIn("平台管理", body)
        self.assertIn("创建用户", body)

    def test_member_cannot_open_admin_page(self) -> None:
        status, location, _ = self.login("member", "member123")
        self.assertEqual(status, 303)
        self.assertEqual(location, "/onboarding")

        status, _, _ = self.request("/admin")
        self.assertEqual(status, 403)

    def test_admin_creates_user_and_workspace(self) -> None:
        self.login("admin", "admin123")

        status, location, _ = self.request(
            "/actions/admin_create_user",
            {
                "csrf": CSRF_TOKEN,
                "username": "observer",
                "display_name": "观察员",
                "password": "observer123",
                "role": "member",
            },
        )
        self.assertEqual(status, 303)
        self.assertIn("/admin", location)

        status, location, _ = self.request(
            "/actions/admin_create_workspace",
            {"csrf": CSRF_TOKEN, "name": "测试观测站", "owner": "member"},
        )
        self.assertEqual(status, 303)
        self.assertIn("/admin", location)

        status, _, body = self.request("/admin")
        self.assertEqual(status, 200)
        self.assertIn("observer", body)
        self.assertIn("测试观测站", body)

    def test_admin_disables_member(self) -> None:
        self.login("admin", "admin123")
        status, _, _ = self.request(
            "/actions/admin_user_status",
            {"csrf": CSRF_TOKEN, "user_id": self.member["id"], "status": "disabled"},
        )
        self.assertEqual(status, 303)

        self.cookie = ""
        status, _, _ = self.login("member", "member123")
        self.assertEqual(status, 422)


if __name__ == "__main__":
    unittest.main()
from __future__ import annotations

import threading
import unittest
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch
from http.server import ThreadingHTTPServer

import tests.support  # noqa: F401

from tests.http_forms import FormClient
from app.server import BeamHandler
from app.accounts import login_source
from tests.support import TempV2
from beamplanner.storage import session


class LoginHTTPTests(FormClient, unittest.TestCase):
    def setUp(self) -> None:
        self.temp = TempV2(target_count=4)
        self.addCleanup(self.temp.cleanup)

        class Handler(BeamHandler):
            def log_message(self, *args):
                pass

        Handler.settings = self.temp.settings
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.cookie = ""
        self.last_cookie_header = ""

    def login(self, password: str | None = None):
        return self.sign_in(self.temp.user["username"], password or self.temp.password)

    def test_login_page_is_public(self) -> None:
        status, _, body = self.request("/login")
        self.assertEqual(status, 200)
        self.assertIn("登录", body)
        self.assertIn('action="/actions/login"', body)

    def test_unauthenticated_home_redirects_to_login(self) -> None:
        status, location, _ = self.request("/")
        self.assertEqual(status, 303)
        self.assertEqual(location, "/login")

    def test_api_requires_login(self) -> None:
        status, _, body = self.request("/api/notifications?workspace=ws-demo")
        self.assertEqual(status, 401)
        self.assertIn("unauthorized", body)

    def test_successful_login_sets_hardened_cookie(self) -> None:
        status, location, _ = self.login()
        self.assertEqual(status, 303)
        self.assertEqual(location, "/")
        self.assertIn("HttpOnly", self.last_cookie_header)
        self.assertIn("SameSite=Lax", self.last_cookie_header)
        self.assertIn("beam_session=", self.cookie)

        status, _, body = self.request("/?workspace=ws-demo&tab=catalog")
        self.assertEqual(status, 200)
        self.assertIn("年度机会目录", body)

    def test_wrong_password_returns_login_with_error(self) -> None:
        status, _, body = self.login("wrong-password")
        self.assertEqual(status, 422)
        self.assertIn("用户名或密码不正确", body)
        self.assertIn(self.temp.user["username"], body)

    def test_logout_revokes_session(self) -> None:
        self.login()
        status, location, _ = self.request(
            "/actions/logout", {"csrf": self.csrf_at("/")}
        )
        self.assertEqual(status, 303)
        self.assertEqual(location, "/login")
        self.assertEqual(self.request("/")[:2], (303, "/login"))

    def test_public_and_authenticated_forms_are_bound_to_the_browser(self) -> None:
        anonymous = self.csrf_at("/login")
        self.cookie = ""
        other = self.csrf_at("/login")
        self.assertNotEqual(anonymous, other)
        fields = {"username": self.temp.user["username"], "password": self.temp.password}
        self.assertEqual(self.request("/actions/login", {**fields, "csrf": anonymous})[0], 403)
        self.assertEqual(self.request("/actions/login", {**fields, "csrf": other})[0], 303)
        signed_in = self.csrf_at("/account")
        self.assertNotEqual(other, signed_in)
        self.assertEqual(self.request("/actions/logout", {"csrf": other})[0], 403)
        self.assertEqual(self.request("/actions/logout", {"csrf": "中文"})[0], 403)
        self.assertEqual(self.request("/account")[0], 200)

    def test_change_own_name_and_password_then_recover_from_host(self) -> None:
        self.login()
        old_browser = self.cookie
        self.cookie = ""
        self.login()
        own = self.csrf_at("/account")
        self.assertEqual(self.request("/actions/account_name", {"csrf": own, "display_name": " 台站值班员 "})[0], 303)
        self.assertIn("台站值班员", self.request("/")[2])
        fields = {"csrf": own, "new_password": "my-new-password", "confirm_password": "my-new-password"}
        wrong = self.request("/actions/account_password", {**fields, "current_password": "wrong-secret"})
        self.assertEqual(wrong[0], 422)
        self.assertNotIn("wrong-secret", wrong[2])
        self.assertNotIn("my-new-password", wrong[2])
        self.assertEqual(self.request("/actions/account_password", {**fields, "current_password": self.temp.password})[:2],
                         (303, "/account?updated=password"))
        rotated = self.cookie
        self.cookie = old_browser
        self.assertEqual(self.request("/account")[:2], (303, "/login"))
        self.cookie = rotated
        self.assertEqual(self.request("/account")[0], 200)
        result = subprocess.run([sys.executable, str(Path(__file__).resolve().parents[1] / "scripts/reset_password.py"),
                                 "--db", str(self.temp.settings.db_path), "--username", self.temp.user["username"]],
                                capture_output=True, encoding="utf-8", check=True, env={**os.environ, "PYTHONIOENCODING": "utf-8"})
        temporary = result.stdout.split("临时密码：")[1].strip()
        self.assertEqual(self.request("/account")[:2], (303, "/login"))
        self.assertEqual(self.login("my-new-password")[0], 422)
        self.assertEqual(self.login(temporary)[:2], (303, "/account"))
        with session(self.temp.settings.db_path) as db:
            audit = [tuple(row) for row in db.execute("SELECT action, actor, note FROM audit_log WHERE workspace_id IS NULL")]
            self.assertIn(("password_reset", "cli", self.temp.user["username"]), audit)
            self.assertNotIn(temporary, repr(audit))

    def test_login_throttle_expires_and_allows_other_accounts(self) -> None:
        name = self.temp.user["username"]
        with patch("app.accounts.time.time", return_value=1000):
            for _ in range(10):
                self.assertEqual(self.sign_in(name, "incorrect")[0], 422)
            self.assertEqual(self.login()[0], 429)
            self.assertEqual(self.sign_in("其他账号", "incorrect")[0], 422)
        with patch("app.accounts.time.time", return_value=1300):
            self.assertEqual(self.login()[0], 303)

    def test_legacy_and_compatibility_spellings_share_failure_limit(self) -> None:
        with session(self.temp.settings.db_path) as db:
            db.execute("UPDATE users SET username=? WHERE id=?", ("ϲ", self.temp.user["id"]))
        with patch("app.accounts.time.time", return_value=1000):
            for name in ["Ϲ", "ς"] * 5:
                self.assertEqual(self.sign_in(name, "incorrect")[0], 422)
            self.assertEqual(self.sign_in("σ", self.temp.password)[0], 429)
        with patch("app.accounts.time.time", return_value=1300):
            self.assertEqual(self.sign_in("Ϲ", self.temp.password)[0], 303)

    def test_ip_failure_limit_is_shared_across_attempted_names(self) -> None:
        with patch("app.accounts.time.time", return_value=1000):
            for i in range(50):
                self.assertEqual(self.sign_in(f"user-{i}", "incorrect")[0], 422)
            self.assertEqual(self.login()[0], 429)
        with patch("app.accounts.time.time", return_value=1301):
            self.assertEqual(self.login()[0], 303)

    def test_forwarded_address_must_come_from_the_configured_proxy(self) -> None:
        self.assertEqual(login_source("127.0.0.1", "", "192.0.2.8"), "127.0.0.1")
        self.assertEqual(login_source("192.0.2.3", "127.0.0.1", "192.0.2.8"), "192.0.2.3")
        self.assertEqual(login_source("127.0.0.1", "127.0.0.1", "192.0.2.8"), "192.0.2.8")
        self.assertEqual(login_source("127.0.0.1", "127.0.0.1", "untrusted, 192.0.2.8"), "127.0.0.1")


if __name__ == "__main__":
    unittest.main()

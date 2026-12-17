from __future__ import annotations

import json
import threading
import unittest
import os
import re
import subprocess
import sys
from collections import OrderedDict
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch
from http.server import ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlsplit

import tests.support  # noqa: F401

from tests.http_forms import FormClient
from app.server import BeamHandler
from app.accounts import login_source
from app.feedback import remember_feedback, take_feedback
from tests.support import TempV2, write_config, write_service_config
from beamplanner.auth import create_user
from beamplanner.config import StartupConfig
from beamplanner.storage import session


class FeedbackTests(unittest.TestCase):
    def test_pending_tickets_are_bound_to_browser_and_page_and_expire(self):
        with patch("app.feedback._pending", OrderedDict()), patch("app.feedback.time.monotonic") as clock:
            clock.return_value = 1.0
            ticket = remember_feedback("first", "/admin", message="done")
            for _ in range(512):
                remember_feedback("second", "/login", username="observer")
            self.assertIsNone(take_feedback("second", "/admin", ticket))
            self.assertIsNone(take_feedback("first", "/account", ticket))
            self.assertEqual(take_feedback("first", "/admin", ticket).fields, {"message": "done"})
            self.assertIsNone(take_feedback("first", "/admin", ticket))
            ticket = remember_feedback("first", "/account", message="saved")
            clock.return_value = 62.0
            self.assertIsNone(take_feedback("first", "/account", ticket))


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
        self.assertIn("<title>登录 · BeamPlanner</title>", body)
        status, _, manifest = self.request("/static/desktop.webmanifest")
        self.assertEqual(status, 200)
        app = json.loads(manifest)
        self.assertEqual(app["name"], "BeamPlanner：地基行星雷达观测智能规划平台")
        self.assertEqual(app["short_name"], "BeamPlanner")
        self.assertIn('action="/actions/login"', body)

    def test_help_provides_only_its_configured_contact_on_clean_and_failed_login(self) -> None:
        for admin, ops in [("", ""), ("planning+desk@example.test", ""),
                           ("", "radar-ops@example.test"), ("a&b@example.test", "radar-ops@example.test")]:
            with self.subTest(admin=admin, ops=ops):
                path = write_service_config(self.temp.directory / "contact.env",
                                            BEAM_ACCOUNT_CONTACT=admin, BEAM_RECOVERY_CONTACT=ops)
                settings = StartupConfig(path).settings()
                self.server.RequestHandlerClass.settings = replace(
                    self.temp.settings, account_contact=settings.account_contact, recovery_contact=settings.recovery_contact,
                )
                for expected_status, response in [(200, self.request("/login")), (422, self.sign_in("sample", ""))]:
                    status, _, body = response
                    self.assertEqual(status, expected_status)
                    for panel, expected, subject in [("open-account", admin, "BeamPlanner 账号开通"),
                                                     ("recover-account", ops, "BeamPlanner 密码恢复")]:
                        content = body.split(f'id="{panel}" tabindex', 1)[1].split("</section>", 1)[0]
                        links = re.findall(r'href="(mailto:[^"]+)"', content)
                        self.assertEqual(len(links), int(bool(expected)))
                        if expected:
                            url = urlsplit(links[0])
                            self.assertEqual(unquote(url.path), expected)
                            self.assertEqual(parse_qs(url.query), {"subject": [subject]})
                    if "&" in admin:
                        self.assertIn("a&amp;b@example.test</a>", body)

    def test_invalid_contact_configuration_is_rejected_before_startup(self) -> None:
        for field in ("BEAM_ACCOUNT_CONTACT", "BEAM_RECOVERY_CONTACT"):
            for bad in ("ops@example.test\r\nBcc: hostile@example.test", "ops%0aCc@example.test",
                        "ops@example.test?body=secret", "one@example.test,two@example.test",
                        "Ops <ops@example.test>", "mailto:ops@example.test", "ops@-demo.test"):
                with self.subTest(field=field, bad=bad):
                    path = write_service_config(self.temp.directory / "contact.env", **{field: f'"{bad}"'})
                    with self.assertRaisesRegex(ValueError, field):
                        StartupConfig(path).settings()

    def test_unauthenticated_home_redirects_to_login(self) -> None:
        status, location, _ = self.request("/")
        self.assertEqual(status, 303)
        self.assertEqual(location, "/login")

    def test_api_requires_login(self) -> None:
        for path in ("/api/notifications", "/api/notifications?workspace=ws-demo"):
            status, _, body = self.request(path)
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
        self.assertNotIn("wrong-password", body)

    def test_login_error_is_private_to_the_browser_tab_attempt_and_consumed_by_get(self) -> None:
        token = self.csrf_at("/login")
        first_browser = self.cookie
        def fail(username):
            status, url, body = self.request("/actions/login", {
                "username": username, "password": "private-password", "csrf": token,
            })
            self.assertEqual(status, 303)
            self.assertRegex(url, r"^/login\?attempt=[\w-]+$")
            self.assertNotIn(username, url)
            self.assertNotIn("private-password", body + url)
            return url

        first, second = fail("station-one"), fail("station-two")
        self.assertNotEqual(first, second)
        self.cookie = ""
        self.assertEqual(self.request(first)[0], 200)
        self.cookie = first_browser
        for url, name in [(second, "station-two"), (first, "station-one")]:
            status, _, body = self.request(url)
            self.assertEqual(status, 422)
            self.assertIn(f'value="{name}"', body)
            self.assertIn("用户名或密码不正确", body)
            self.assertNotIn("private-password", body)
            status, _, clean = self.request(url)
            self.assertEqual(status, 200)
            self.assertNotIn("用户名或密码不正确", clean)
            self.assertNotIn(name, clean)
        with session(self.temp.settings.db_path) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM login_failures").fetchone()[0], 2)

    def test_blank_fields_report_at_each_missing_input_without_a_login_attempt(self) -> None:
        for username, password, missing in [
            ("  ", "", ("login-user", "login-password")),
            (self.temp.user["username"], "", ("login-password",)),
            ("", "private-password", ("login-user",)),
        ]:
            with self.subTest(missing=missing):
                status, _, body = self.sign_in(username, password)
                self.assertEqual(status, 422)
                self.assertIn(" novalidate", body)
                self.assertNotIn("private-password", body)
                for field in ("login-user", "login-password"):
                    if field in missing:
                        self.assertRegex(body, rf'<input id="{field}"[^>]*aria-invalid="true"')
                        self.assertRegex(body, rf'id="{field}-error">请输入')
                    else:
                        self.assertNotRegex(body, rf'<input id="{field}"[^>]*aria-invalid="true"')
        with session(self.temp.settings.db_path) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM login_failures").fetchone()[0], 0)

    def test_login_rejects_illegal_characters_before_any_attempt(self) -> None:
        for name in ("观测员", "ａｂ", " admin ", "ad min", "bad!", "a" * 33):
            with self.subTest(name=name):
                status, _, body = self.sign_in(name, "private-password")
                self.assertEqual(status, 422)
                self.assertIn("用户名只允许英文字母、数字、下划线、连字符", body)
                self.assertIn(f'value="{name}"', body)
                self.assertRegex(body, r'<input id="login-user"[^>]*aria-invalid="true"')
                self.assertNotIn("private-password", body)
        with session(self.temp.settings.db_path) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM login_failures").fetchone()[0], 0)

    def test_login_accepts_32_character_username(self) -> None:
        name = "b" * 32
        with session(self.temp.settings.db_path) as db:
            create_user(db, name, "secret123")
        self.assertEqual(self.sign_in(name, "secret123")[:2], (303, "/onboarding"))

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
        status, location, _ = self.request("/actions/account_password", {**fields, "current_password": self.temp.password})
        self.assertEqual(status, 303)
        self.assertIn("密码已更新", self.request(location)[2])
        self.assertNotIn("密码已更新", self.request(location)[2])
        self.assertNotIn("密码已更新", self.request("/account?updated=password")[2])
        rotated = self.cookie
        self.cookie = old_browser
        self.assertEqual(self.request("/account")[:2], (303, "/login"))
        self.cookie = rotated
        self.assertEqual(self.request("/account")[0], 200)
        result = subprocess.run([sys.executable, str(Path(__file__).resolve().parents[1] / "scripts/reset_password.py"),
                                 "--env-file", str(write_config(self.temp.directory / "maintenance.env",
                                                                BEAM_DB_PATH=self.temp.settings.db_path)), "--username", self.temp.user["username"]],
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
            self.assertEqual(self.sign_in("other-account", "incorrect")[0], 422)
        with patch("app.accounts.time.time", return_value=1300):
            self.assertEqual(self.login()[0], 303)

    def test_case_variants_share_failure_limit(self) -> None:
        name = self.temp.user["username"]
        with patch("app.accounts.time.time", return_value=1000):
            for variant in [name.upper(), name.lower()] * 5:
                self.assertEqual(self.sign_in(variant, "incorrect")[0], 422)
            self.assertEqual(self.sign_in(name.upper(), self.temp.password)[0], 429)
        with patch("app.accounts.time.time", return_value=1300):
            self.assertEqual(self.sign_in(name.upper(), self.temp.password)[0], 303)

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

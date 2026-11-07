from __future__ import annotations

import threading
import unittest
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from urllib.parse import urlencode

import tests.support  # noqa: F401

from app.server import CSRF_TOKEN, BeamHandler
from tests.support import TempV2


class LoginHTTPTests(unittest.TestCase):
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
                self.last_cookie_header = set_cookie
            return response.status, response.getheader("Location"), response.read().decode()
        finally:
            connection.close()

    def login(self, password: str | None = None):
        return self.request(
            "/actions/login",
            {
                "csrf": CSRF_TOKEN,
                "username": self.temp.user["username"],
                "password": password or self.temp.password,
            },
        )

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
            "/actions/logout", {"csrf": CSRF_TOKEN}
        )
        self.assertEqual(status, 303)
        self.assertEqual(location, "/login")

        status, location, _ = self.request("/")
        self.assertEqual(status, 303)
        self.assertEqual(location, "/login")


if __name__ == "__main__":
    unittest.main()
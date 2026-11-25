"""HTTP form client that reads the same per-browser tokens as a real login."""
import re
from http.client import HTTPConnection
from urllib.parse import urlencode


class FormClient:
    cookie = ""
    last_cookie_header = ""

    def request(self, path: str, fields: dict[str, str] | None = None, *, headers: dict[str, str] | None = None):
        connection = HTTPConnection(*self.server.server_address, timeout=20)
        try:
            headers = dict(headers or {})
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

    def csrf_at(self, path):
        status, _, body = self.request(path)
        self.assertEqual(status, 200, path)
        token = re.search(r'name="csrf" value="([^"]+)"', body)
        self.assertIsNotNone(token, path)
        return token.group(1)

    def sign_in(self, username, password):
        result = self.request("/actions/login", {
            "csrf": self.csrf_at("/login"), "username": username, "password": password,
        })
        if result[0] == 303 and result[1].startswith("/login?attempt="):
            return self.request(result[1])
        return result

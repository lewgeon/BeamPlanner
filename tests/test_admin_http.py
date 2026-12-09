from __future__ import annotations

import shutil
import tempfile
import threading
import unittest
from dataclasses import replace
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

import tests.support  # noqa: F401

from tests.http_forms import FormClient
from app.server import BeamHandler
from beamplanner_status import ACTIVE, DISABLED
from beamplanner.auth import create_user
from tests.support import fixture_settings
from beamplanner.storage import add_workspace_member, create_workspace, init_db, list_workspaces, session
from tests.test_onboarding import FORM
from tests.test_ui_workbench import _Doc


class AdminHTTPTests(FormClient, unittest.TestCase):
    def setUp(self) -> None:
        self.directory = Path(tempfile.mkdtemp(prefix="beamplanner-admin-http-"))
        self.addCleanup(shutil.rmtree, self.directory, ignore_errors=True)
        settings = replace(fixture_settings(), db_path=self.directory / "admin.db")
        self.db_path = settings.db_path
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

    def login(self, username: str, password: str):
        return self.sign_in(username, password)

    def test_admin_login_goes_to_admin_page(self) -> None:
        status, location, _ = self.login("admin", "admin123")
        self.assertEqual(status, 303)
        self.assertEqual(location, "/admin")

        status, _, body = self.request("/admin")
        self.assertEqual(status, 200)
        self.assertIn("平台管理", body)
        self.assertIn("创建业务账号", body)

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
                "csrf": self.csrf_at("/admin"),
                "username": "observer",
                "display_name": "观察员",
                "password": "observer123",
                "role": "member",
            },
        )
        self.assertEqual(status, 303)
        self.assertIn("/admin", location)
        self.assertIn("用户 observer 已创建。", self.request(location)[2])
        self.assertNotIn("用户 observer 已创建。", self.request(location)[2])
        self.assertNotIn("untrusted-notice", self.request("/admin?msg=untrusted-notice")[2])

        workspace_form = {"csrf": self.csrf_at("/admin"), "owner": "member"}
        with patch("app.admin.add_workspace_member", side_effect=ValueError("成员写入失败")):
            status, _, body = self.request("/actions/admin_create_workspace", {
                **workspace_form, "name": "失败时回滚的观测站",
            })
        self.assertEqual(status, 422)
        self.assertIn("成员写入失败", body)
        with session(self.db_path) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM workspaces").fetchone()[0], 0)

        status, location, _ = self.request(
            "/actions/admin_create_workspace",
            {"csrf": self.csrf_at("/admin"), "name": "测试观测站", "owner": "member"},
        )
        self.assertEqual(status, 303)
        self.assertIn("/admin", location)

        status, _, body = self.request("/admin")
        self.assertEqual(status, 200)
        self.assertIn("observer", body)
        self.assertIn("测试观测站", self.request("/admin?view=workspaces")[2])

    def test_admin_disables_member(self) -> None:
        self.login("admin", "admin123")
        _, fields = self.disable_confirmation(self.request("/admin")[2])
        stale = {key: value for key, value in fields.items() if key != "owner_impact"}
        self.assertEqual(self.request("/actions/admin_user_status", stale)[0], 422)
        status, _, _ = self.request("/actions/admin_user_status", fields)
        self.assertEqual(status, 303)

        self.cookie = ""
        status, _, _ = self.login("member", "member123")
        self.assertEqual(status, 422)

    def disable_confirmation(self, html):
        panel, = _Doc(html).by_id("confirm-disable-" + self.member["id"])
        fields = {node.attrs["name"]: node.attrs["value"] for node in panel.walk() if node.tag == "input"}
        return panel.deep_text(), fields

    def test_disable_rechecks_handoff_after_another_tab_changes_owners(self):
        station = "联合观测站"
        with session(self.db_path) as db:
            co_owner = create_user(db, "standby", "member123")
            create_workspace(db, "station", station, simulation=True)
            add_workspace_member(db, "station", self.member["id"], role="owner")
            add_workspace_member(db, "station", co_owner["id"], role="owner")
        self.login("member", "member123")
        member_cookie, self.cookie = self.cookie, ""
        self.login("admin", "admin123")
        admin_cookie = self.cookie
        original, fields = self.disable_confirmation(self.request("/admin")[2])
        self.assertNotIn(station, original)
        change = {"csrf": self.csrf_at("/admin?view=workspaces"), "workspace": "station",
                  "username": "standby", "role": "member"}
        self.assertEqual(self.request("/actions/admin_change_member", change)[0], 303)
        status, _, response = self.request("/actions/admin_user_status", fields)
        self.assertEqual(status, 422)
        self.assertIn("重新打开该账号的禁用确认", response)
        revised, new_fields = self.disable_confirmation(response)
        self.assertIn(station, revised)
        self.assertNotEqual(fields["owner_impact"], new_fields["owner_impact"])
        self.cookie = member_cookie
        self.assertEqual(self.request("/account")[0], 200)
        with session(self.db_path) as db:
            self.assertEqual(db.execute("SELECT status FROM users WHERE id=?", (self.member["id"],)).fetchone()[0], ACTIVE)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM audit_log WHERE action='user_disabled'").fetchone()[0], 0)
        self.cookie = admin_cookie
        self.assertEqual(self.request("/actions/admin_user_status", new_fields)[0], 303)
        self.cookie = member_cookie
        self.assertEqual(self.request("/account")[:2], (303, "/login"))
        with session(self.db_path) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM audit_log WHERE action='user_disabled'").fetchone()[0], 1)

    def test_admin_and_business_boundaries_with_legacy_membership(self) -> None:
        with session(self.db_path) as db:
            peer = create_user(db, "peer", "secret123", role="admin")
            create_workspace(db, "legacy", "科研站", simulation=True)
            add_workspace_member(db, "legacy", self.admin["id"], role="owner")
        self.login("admin", "admin123")
        csrf = self.csrf_at("/admin")
        for path in ("/", "/login", "/onboarding", "/?workspace=legacy&tab=equipment"):
            self.assertEqual(self.request(path)[:2], (303, "/admin"), path)
        for path in ("/api/notifications?workspace=legacy", "/api/catalog/results?workspace=legacy&catalog=x",
                     "/api/operations/events?workspace=legacy", "/api/operations/schedule?workspace=legacy"):
            self.assertEqual(self.request(path)[0], 403, path)
        for action in ("onboarding", "equipment_create", "survey"):
            self.assertEqual(self.request("/actions/" + action, {**FORM, "workspace": "legacy", "csrf": csrf})[0], 403)
        for target in (peer, self.admin):
            result = self.request("/actions/admin_user_status", {"csrf": csrf, "user_id": target["id"], "status": DISABLED})
            self.assertEqual(result[0], 422)
        bad = self.request("/actions/admin_create_user", {"csrf": csrf, "username": "injected", "password": "do-not-echo", "role": "admin"})
        self.assertEqual(bad[0], 422)
        self.assertIn('value="injected"', bad[2])
        self.assertNotIn("do-not-echo", bad[2])
        self.cookie = ""
        self.login("member", "member123")
        self.assertEqual(self.request("/actions/admin_create_workspace", {"csrf": self.csrf_at("/onboarding"), "name": "站", "owner": "member"})[0], 403)

    def test_create_user_rejects_non_ascii_username_with_actionable_message(self) -> None:
        self.login("admin", "admin123")
        status, _, body = self.request(
            "/actions/admin_create_user",
            {"csrf": self.csrf_at("/admin"), "username": "观测一组", "password": "initial-pass"},
        )
        self.assertEqual(status, 422)
        self.assertIn("用户名只允许英文字母、数字、下划线、连字符", body)
        self.assertIn('value="观测一组"', body)
        self.assertNotIn("initial-pass", body)

    def test_first_password_restricts_all_entry_points_and_rotates_session(self) -> None:
        self.login("admin", "admin123")
        csrf = self.csrf_at("/admin")
        created = self.request("/actions/admin_create_user", {"csrf": csrf, "username": "observer-01", "password": "initial-pass"})
        self.assertEqual(created[0], 303)
        allocated = self.request("/actions/admin_create_workspace", {"csrf": csrf, "name": "一号站", "owner": "observer-01"})
        self.assertEqual(allocated[0], 303)
        self.cookie = ""
        self.assertEqual(self.login("observer-01", "initial-pass")[:2], (303, "/account"))
        with session(self.db_path) as db:
            workspace = db.execute("SELECT id FROM workspaces WHERE name='一号站'").fetchone()[0]
        restricted_cookie = self.cookie
        csrf = self.csrf_at("/account")
        for path in ("/", "/login", "/admin", "/onboarding"):
            self.assertEqual(self.request(path)[:2], (303, "/account"), path)
        self.assertEqual(self.request("/api/notifications?workspace=" + workspace)[0], 403)
        self.assertEqual(self.request("/actions/survey", {"csrf": csrf, "workspace": workspace})[:2], (303, "/account"))
        for first, second in (("initial-pass", "initial-pass"), ("mismatch-sensitive-value", "different-value")):
            result = self.request("/actions/account_password", {"csrf": csrf, "new_password": first, "confirm_password": second})
            self.assertEqual(result[0], 422)
            self.assertNotIn(first, result[2])
        saved = self.request("/actions/account_password", {"csrf": csrf, "new_password": "updated-pass", "confirm_password": "updated-pass"})
        self.assertEqual(saved[:2], (303, "/"))
        self.assertNotEqual(restricted_cookie, self.cookie)
        self.assertEqual(self.request("/api/notifications?workspace=" + workspace)[0], 200)
        for path in ("/api/notifications", "/api/notifications?workspace=%20"):
            self.assertEqual(self.request(path)[0], 400)
        self.cookie = restricted_cookie
        self.assertEqual(self.request("/account")[:2], (303, "/login"))

    def test_membership_handoff_removal_and_reassignment(self) -> None:
        with session(self.db_path) as db:
            create_user(db, "next", "secret123")
            create_workspace(db, "ws1", "一号站", simulation=True)
            add_workspace_member(db, "ws1", self.member["id"], role="owner")
        self.login("admin", "admin123")
        admin_cookie = self.cookie
        csrf = self.csrf_at("/admin")
        def change(action, name, role="member"):
            return self.request("/actions/admin_" + action, {"workspace": "ws1", "username": name, "role": role, "csrf": csrf})[0]
        self.assertEqual(change("remove_member", "member"), 422)
        self.assertEqual(change("add_member", "next"), 303)
        self.assertEqual(change("change_member", "next", "owner"), 303)
        self.assertEqual(change("remove_member", "member"), 303)
        self.cookie = ""
        self.assertEqual(self.login("member", "member123")[1], "/onboarding")
        body = self.request("/onboarding")[2]
        self.assertIn("等待分配工作区", body)
        self.assertNotIn('name="workspace_name"', body)
        self.assertEqual(self.request("/api/notifications?workspace=ws1")[0], 403)
        self.request("/actions/onboarding", {**FORM, "csrf": self.csrf_at("/onboarding")})
        with session(self.db_path) as db:
            self.assertEqual(list_workspaces(db, self.member["id"]), [])
        member_cookie, self.cookie = self.cookie, admin_cookie
        self.assertEqual(change("add_member", "member"), 303)
        self.cookie = member_cookie
        self.assertEqual(self.request("/onboarding")[:2], (303, "/"))
        self.assertEqual(self.request("/api/notifications?workspace=ws1")[0], 200)


if __name__ == "__main__":
    unittest.main()

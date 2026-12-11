"""Revoke access between a real form's initial login check and its write transaction."""
import json
import unittest
from http.server import ThreadingHTTPServer
from threading import Thread
from unittest.mock import patch

from tests.support import TempV2
from tests.http_forms import FormClient
from tests.test_onboarding import FORM
from app.admin import remove_member_as_admin
from app.server import BeamHandler
from beamplanner.catalog import build_catalog
from beamplanner.auth import create_user, get_user_by_username, revoke_session
from beamplanner.storage import (
    add_workspace_member, create_workspace, insert_notification, latest_profile,
    list_catalogs, list_notifications, list_workspaces, session, unread_notifications,
)


class WriteAuthorizationTests(FormClient, unittest.TestCase):
    def setUp(self):
        self.temp = TempV2(target_count=5)
        self.addCleanup(self.temp.cleanup)
        self.db_path = self.temp.settings.db_path
        self.workspace = self.temp.workspace
        with session(self.db_path) as db:
            self.admin = create_user(db, "operator", self.temp.password, role="admin")
            self.observer = create_user(db, "observer", self.temp.password)
            add_workspace_member(db, self.workspace, self.observer["id"], role="member")
            self.new = create_user(db, "new_station", self.temp.password)
            self.empty = create_user(db, "radar", self.temp.password)
            create_workspace(db, "empty", "空站", simulation=True)
            add_workspace_member(db, "empty", self.empty["id"], role="owner")
        test = self
        class Handler(BeamHandler):
            def _current_user(self, db):
                user = super()._current_user(db)
                if self.command == "POST" and test.revoke_after_read:
                    test.revoke_after_read = False
                    with session(test.db_path) as writer:
                        revoke_session(writer, self._session_token())
                return user

            def log_message(self, *args):
                pass

        self.revoke_after_read = False
        Handler.settings = self.temp.settings
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def test_revoked_cookie_cannot_write_even_while_user_remains_active(self):
        cases = [
            (self.admin, "/admin", "admin_create_user", {"username": "unexpected", "password": "valid1234"}),
            (self.new, "/onboarding", "onboarding", FORM),
            (self.empty, "/", "equipment_create", {**FORM, "workspace": "empty"}),
            (self.observer, "/", "read_notifications", {"workspace": self.workspace, "until_id": "999999"}),
        ]
        with session(self.db_path) as db:
            insert_notification(db, workspace_id=self.workspace, event_id=None, proposal_id=None,
                                type="test", dedupe_key="authorization", title="待处理通知", body="")
            unread = unread_notifications(db, self.workspace)
            self.assertGreater(unread, 0)
        for actor, page, action, fields in cases:
            with self.subTest(action=action):
                self.cookie = ""
                self.assertEqual(self.sign_in(actor["username"], self.temp.password)[0], 303)
                form = {**fields, "csrf": self.csrf_at(page)}
                self.revoke_after_read = True
                self.assertEqual(self.request("/actions/" + action, form)[0], 403)
                self.assertFalse(self.revoke_after_read)
        with session(self.db_path) as db:
            self.assertIsNone(get_user_by_username(db, "unexpected"))
            self.assertFalse(list_workspaces(db, self.new["id"]))
            self.assertIsNone(latest_profile(db, "empty"))
            self.assertEqual(unread_notifications(db, self.workspace), unread)

    def test_survey_rechecks_membership_after_computing_outside_the_write_lock(self):
        self.sign_in(self.observer["username"], self.temp.password)
        data = {"workspace": self.workspace, "csrf": self.csrf_at("/")}
        with session(self.db_path) as db:
            before = [item["id"] for item in list_catalogs(db, self.workspace)]

        def remove_after_computation(**kwargs):
            result = build_catalog(**kwargs)
            with session(self.db_path) as writer:
                remove_member_as_admin(writer, self.admin["id"], self.workspace, self.observer["username"])
            return result

        with patch("beamplanner.survey_cache.build_catalog", side_effect=remove_after_computation) as compute:
            self.assertEqual(self.request("/actions/survey", data)[0], 403)
            compute.assert_called_once()
        with session(self.db_path) as db:
            self.assertFalse(list_workspaces(db, self.observer["id"]))
            self.assertEqual([item["id"] for item in list_catalogs(db, self.workspace)], before)

    def test_notification_read_uses_the_snapshot_that_granted_access(self):
        self.sign_in(self.observer["username"], self.temp.password)
        with session(self.db_path) as db:
            cursor = db.execute("SELECT COALESCE(MAX(id), 0) FROM notifications").fetchone()[0]
        token = self.cookie.split("=", 1)[1]

        def revoke_and_publish(reader, *args):
            with session(self.db_path) as writer:
                revoke_session(writer, token)
                insert_notification(writer, workspace_id=self.workspace, event_id=None, proposal_id=None,
                                    type="test", dedupe_key="after-revocation", title="撤销后产生", body="")
            return list_notifications(reader, *args)

        path = f"/api/notifications?workspace={self.workspace}&since={cursor}"
        with patch("app.server.list_notifications", side_effect=revoke_and_publish) as read:
            status, _, body = self.request(path)
            self.assertEqual(status, 200)
            self.assertEqual(json.loads(body)["items"], [])
            read.assert_called_once()
        self.assertEqual(self.request(path)[0], 401)
        self.cookie = ""
        self.sign_in(self.observer["username"], self.temp.password)
        self.assertEqual(json.loads(self.request(path)[2])["items"][0]["title"], "撤销后产生")

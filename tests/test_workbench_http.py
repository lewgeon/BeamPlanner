"""Exercise the equipment → catalogue → proposal transition through actual HTTP forms."""
from __future__ import annotations

import threading
import unittest
from http.server import ThreadingHTTPServer
from urllib.parse import urlsplit, parse_qs, urlencode

from tests.support import TempV2
from tests.test_ui_workbench import _Doc
from tests.http_forms import FormClient
from app.server import BeamHandler
from beamplanner.storage import latest_catalog, latest_schedule, list_proposals, session


class WorkbenchHTTPTests(FormClient, unittest.TestCase):
    def setUp(self):
        self.temp = TempV2(target_count=8)
        self.addCleanup(self.temp.cleanup)
        class Handler(BeamHandler):
            def log_message(self, *args):
                pass
        Handler.settings = self.temp.settings
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        worker = threading.Thread(target=self.server.serve_forever, daemon=True)
        worker.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.workspace = self.temp.settings.default_workspace
        self.assertEqual(self.sign_in(self.temp.user["username"], self.temp.password)[0], 303)

    def test_account_return_links_are_local_and_scoped_to_current_membership(self):
        origin = "/?" + urlencode({"workspace": self.workspace, "tab": "equipment"})
        for request_origin, expected in (
            (origin + "&msg=untrusted", origin),
            (origin + "&edit=1&q=unused", origin + "&edit=1"),
            ("/?workspace=" + self.workspace + "&tab=catalog&month=09&q=Ryugu",
             "/?workspace=" + self.workspace + "&tab=catalog&month=09&q=Ryugu"),
            ("/?workspace=other&tab=equipment", "/"),
            ("/admin?view=audit", "/"),
            ("//external.invalid/", "/"),
        ):
            with self.subTest(origin=request_origin):
                status, _, page = self.request("/account?" + urlencode({"return_to": request_origin}))
                self.assertEqual(status, 200)
                link = next(link for link in _Doc(page).tags("a") if "返回工作台" in link.deep_text())
                self.assertEqual(link.attrs["href"], expected)
        fields = {"csrf": self.csrf_at("/account"), "return_to": origin, "display_name": "值班调度员"}
        status, redirect, _ = self.request("/actions/account_name", fields)
        self.assertEqual(status, 303)
        self.assertEqual(parse_qs(urlsplit(redirect).query)["return_to"], [origin])

    def test_edit_uses_form_units_invalidates_open_preview_and_builds_new_catalogue(self):
        ok, _, home = self.request("/")
        self.assertEqual(ok, 200)
        self.assertEqual(_Doc(home).tags("h1")[0].deep_text(), "年度机会目录")
        with session(self.temp.settings.db_path) as db:
            original = latest_catalog(db, self.workspace)
            baseline = latest_schedule(db, self.workspace)
            proposals = list_proposals(db, self.workspace, original["id"])
            self.assertTrue(any(p["duration_s"] > 300 for p in proposals))
            selected = next(p for p in proposals if p["ranking_mode"] == "utility")

        fields = {"workspace": self.workspace, "csrf": self.csrf_at("/")}
        status, location, _ = self.request("/actions/preview", {**fields, "proposal_id": selected["id"]})
        self.assertEqual(status, 303)
        preview_id = parse_qs(urlsplit(location).query)["preview"][0]
        self.assertNotIn("disabled", _Doc(self.request(location)[2]).by_class("op-confirm")[0].walk()[-1].attrs)

        status, _, body = self.request("/?tab=equipment&edit=1")
        self.assertEqual(status, 200)
        editor = next(f for f in _Doc(body).tags("form") if f.attrs.get("action") == "/actions/update_equipment")
        values = {n.attrs["name"]: n.attrs.get("value", "") for n in editor.walk() if n.tag == "input"}
        self.assertEqual(float(values["frequency_ghz"]), 8.56)
        update = "/actions/update_equipment"
        self.assertEqual(self.request(update, {**values, "csrf": "invalid"})[0], 403)
        status, _, invalid = self.request(update, {**values, "frequency_ghz": "", "loss_db": "-2", "min_elevation_deg": "25"})
        self.assertEqual(status, 422)
        draft = {n.attrs.get("name"): n.attrs.get("value") for n in _Doc(invalid).tags("input")}
        self.assertEqual(draft["frequency_ghz"], "")
        self.assertEqual(draft["min_elevation_deg"], "25")
        errors = [node.attrs["name"] for node in _Doc(invalid).tags("input") if node.attrs.get("aria-invalid") == "true"]
        self.assertEqual(errors, ["frequency_ghz", "loss_db"])
        self.assertIn('id="eq-frequency_ghz-error"', invalid)

        saved, _, _ = self.request(update, {**values, "max_continuous_seconds": "300"})
        self.assertEqual(saved, 303)
        stale, _, stale_page = self.request(update, {**values, "tx_power_kw": "900"})
        self.assertEqual(stale, 422)
        self.assertIn("重新载入", stale_page)

        preview_url = "/?tab=schedule&preview=" + preview_id
        self.assertIn("历史配置", self.request(preview_url)[2])
        status, retry_link, _ = self.request("/actions/confirm", {**fields, "preview_id": preview_id,
                                                               "idempotency_key": "confirm-" + preview_id})
        self.assertEqual(status, 303)
        self.assertIn("preview=" + preview_id, retry_link)
        self.assertIn("设备参数", self.request(retry_link)[2])
        self.assertEqual(self.request("/actions/survey", fields)[0], 303)
        with session(self.temp.settings.db_path) as db:
            revised = latest_catalog(db, self.workspace)
            self.assertNotEqual(revised["profile_version"], original["profile_version"])
            self.assertEqual(revised["parent_id"], original["id"])
            durations = {p["duration_s"] for p in list_proposals(db, self.workspace, revised["id"])}
            self.assertEqual(durations, {300})
            self.assertEqual(baseline["id"], latest_schedule(db, self.workspace)["id"])
            locked = [i for i in baseline["items"] if i.get("locked")]
            candidate = next(p for p in list_proposals(db, self.workspace, revised["id"])
                             if all(p["end_utc"] <= i["start_utc"] or p["start_utc"] >= i["end_utc"] for i in locked))
        _, review, _ = self.request("/actions/preview", {**fields, "proposal_id": candidate["id"]})
        review_id = parse_qs(urlsplit(review).query)["preview"][0]
        self.assertIn("超过当前设备连续观测上限 300 秒", self.request(review)[2])
        with session(self.temp.settings.db_path) as db:
            self.assertEqual(latest_schedule(db, self.workspace)["items"], baseline["items"])
        self.request("/actions/confirm", {**fields, "preview_id": review_id, "idempotency_key": "confirm-" + review_id})
        with session(self.temp.settings.db_path) as db:
            published = latest_schedule(db, self.workspace)
            self.assertEqual(published["base_version_id"], baseline["id"])
            self.assertEqual([i["id"] for i in published["items"] if i.get("locked")],
                             [i["id"] for i in baseline["items"] if i.get("locked")])
            self.assertTrue(any(i.get("proposal_id") == candidate["id"] for i in published["items"]))

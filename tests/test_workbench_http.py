"""Exercise the equipment → catalogue → proposal transition through actual HTTP forms."""
from __future__ import annotations

import json
import threading
import unittest
from http.server import ThreadingHTTPServer
from urllib.parse import urlsplit, parse_qs, urlencode

from tests.support import TempV2
from tests.test_ui_workbench import _Doc
from tests.http_forms import FormClient
from app.server import BeamHandler
from beamplanner_status import UTILITY
from beamplanner.catalog import CATALOG_WINDOW_EVIDENCE
from beamplanner.demo import synthetic_target
from beamplanner.events import ingest_event, load_fixture_events
from beamplanner.storage import latest_catalog, latest_profile, latest_schedule, list_proposals, session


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
        self.workspace = self.temp.workspace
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

    def test_catalog_proposal_displays_its_source_and_shifted_calculation_window(self):
        status, _, _ = self.request("/actions/survey", {
            "workspace": self.workspace, "csrf": self.csrf_at("/"),
        })
        self.assertEqual(status, 303)
        with session(self.temp.settings.db_path) as db:
            catalog = latest_catalog(db, self.workspace)
            windows = {item["opportunity_id"]: item for item in catalog["opportunities"]}
            target_id = synthetic_target(2)["id"]
            proposal = next(item for item in list_proposals(db, self.workspace, catalog["id"])
                            if item["target_id"] == target_id and item["duration_s"] == 300
                            and item["start_utc"] == "2027-01-01T01:16:00+00:00")
            trace = next(item for item in proposal["evidence"] if item["kind"] == CATALOG_WINDOW_EVIDENCE)
            source = windows[proposal["opportunity_id"]]
            refined = trace["refined_window"]
            self.assertEqual((source["start_utc"], source["end_utc"]),
                             ("2027-01-01T02:00:00+00:00", "2027-01-01T13:00:00+00:00"))
            self.assertEqual((refined["start_utc"], refined["end_utc"]),
                             ("2027-01-01T01:16:00+00:00", "2027-01-01T12:47:00+00:00"))
        path = "/?" + urlencode({"workspace": self.workspace, "tab": "proposal", "proposal": proposal["id"]})
        status, _, page = self.request(path)
        self.assertEqual(status, 200)
        fields = {row.children[0].deep_text(): row.children[1].deep_text()
                  for row in _Doc(page).by_class("fields__row")}
        for label, window in (("目录粗筛窗口（UTC）", source), ("方案计算窗口（UTC）", refined)):
            expected = " – ".join(window[key][:19].replace("T", " ") for key in ("start_utc", "end_utc"))
            self.assertEqual(fields[label], expected)

        with session(self.temp.settings.db_path) as db:
            legacy_evidence = [item for item in proposal["evidence"] if item != trace]
            db.execute("UPDATE proposals SET evidence=? WHERE id=?", (json.dumps(legacy_evidence), proposal["id"]))
        status, _, page = self.request(path)
        self.assertEqual(status, 200)
        self.assertIn("该目录方案未保存计算窗口证据", page)
        self.assertNotIn("方案计算窗口（UTC）", page)

    def test_legacy_profile_can_be_repaired_by_entering_explicit_zero_altitude(self):
        with session(self.temp.settings.db_path) as db:
            profile = latest_profile(db, self.workspace)
            del profile["station"]["altitude_m"]
            profile["constraints"]["setup_seconds"] = float(profile["constraints"]["setup_seconds"])
            db.execute("UPDATE equipment_profiles SET payload=? WHERE workspace_id=?",
                       (json.dumps(profile), self.workspace))

        status, _, page = self.request("/")
        self.assertEqual(status, 422)
        self.assertIn("海拔", page)
        edit_url = next(a.attrs["href"] for a in _Doc(page).tags("a") if a.deep_text() == "打开设备配置")
        status, _, page = self.request(edit_url)
        self.assertEqual(status, 200)
        editor = next(f for f in _Doc(page).tags("form") if f.attrs.get("action") == "/actions/update_equipment")
        values = {n.attrs["name"]: n.attrs.get("value", "") for n in editor.walk() if n.tag == "input"}
        self.assertEqual(values["altitude_m"], "")
        self.assertEqual(self.request("/actions/update_equipment", values)[0], 422)
        self.assertEqual(self.request("/actions/update_equipment", {**values, "altitude_m": "0"})[0], 303)
        with session(self.temp.settings.db_path) as db:
            saved = latest_profile(db, self.workspace)
            self.assertEqual(saved["station"]["altitude_m"], 0)
            self.assertIs(type(saved["constraints"]["setup_seconds"]), int)

    def test_unnamed_target_flows_through_event_and_schedule_fragments(self):
        event = load_fixture_events(self.temp.settings.fixture_dir / "events.json")[0]
        target_id = "tgt-unnamed-test"
        event["key"] = "unnamed-test"
        event["target"]["id"] = target_id
        event["target"]["canonical_id"] = None
        del event["target"]["name"]
        with session(self.temp.settings.db_path) as db:
            result = ingest_event(db, workspace_id=self.workspace, profile=latest_profile(db, self.workspace),
                                  event=event)
            event_id = result["event_id"]
            candidate = list_proposals(db, self.workspace, event_id=event_id)[0]
        query = urlencode({"workspace": self.workspace, "event": event_id})
        for path in ("/?tab=events&" + query, "/api/operations/events?region=inspector&" + query):
            status, _, html = self.request(path)
            self.assertEqual(status, 200)
            self.assertIn("未命名目标", html)
            self.assertNotIn(target_id, html)
            self.assertIn(candidate["id"], html)
        notice = self.request("/api/notifications?" + urlencode({"workspace": self.workspace}))[2]
        self.assertIn("未命名目标", notice)
        self.assertNotIn(target_id, notice)

        fields = {"workspace": self.workspace, "csrf": self.csrf_at("/")}
        status, preview_url, _ = self.request("/actions/preview", {**fields, "proposal_id": candidate["id"]})
        self.assertEqual(status, 303)
        preview_id = parse_qs(urlsplit(preview_url).query)["preview"][0]
        status, _, html = self.request(preview_url)
        self.assertEqual(status, 200)
        self.assertIn("未命名任务", html)
        self.assertNotIn(target_id, html)
        self.assertIn(f'name="csrf" value="{fields["csrf"]}"', html)
        fragment_url = "/api/operations/schedule?" + urlencode({"workspace": self.workspace, "preview": preview_id})
        status, _, fragment = self.request(fragment_url)
        self.assertEqual(status, 200)
        self.assertIn(f"preview={preview_id}", fragment)
        self.assertNotIn("disabled", _Doc(html).by_class("op-confirm")[0].walk()[-1].attrs)
        with session(self.temp.settings.db_path) as db:
            original_diff = db.execute("SELECT diff FROM previews WHERE id=?", (preview_id,)).fetchone()[0]
        complete = json.loads(original_diff)
        missing_unschedulable = {key: value for key, value in complete.items() if key != "unschedulable"}
        bad_added = {**complete, "added": [{"kind": "task"}]}
        bad_kind = {**complete, "added": [{**complete["added"][0], "kind": "locked"}]}
        for invalid, field in (({}, "diff.added"), ({**complete, "unschedulable": ["旧文本"]}, "diff.unschedulable"),
                               (missing_unschedulable, "diff.unschedulable"), (bad_added, "第 1 项的 id"),
                               (bad_kind, "第 1 项的 kind")):
            with self.subTest(invalid=invalid):
                with session(self.temp.settings.db_path) as db:
                    db.execute("UPDATE previews SET diff=? WHERE id=?", (json.dumps(invalid), preview_id))
                invalid_page = self.request(preview_url)[2]
                self.assertIn("变更明细无法读取", invalid_page)
                self.assertIn(field, invalid_page)
                self.assertIn("disabled", _Doc(invalid_page).by_class("op-confirm")[0].walk()[-1].attrs)
        with session(self.temp.settings.db_path) as db:
            db.execute("UPDATE previews SET diff=? WHERE id=?", (original_diff, preview_id))
        status, _, _ = self.request("/actions/confirm", {**fields, "preview_id": preview_id,
                                                        "idempotency_key": "unnamed-test"})
        self.assertEqual(status, 303)
        with session(self.temp.settings.db_path) as db:
            version = latest_schedule(db, self.workspace)
            item = next(item for item in version["items"] if item.get("proposal_id") == candidate["id"])
            self.assertEqual((item["label"], item["setup_seconds"], item["setup_scope"]),
                             ("未命名任务", candidate["setup_seconds"], candidate["setup_scope"]))
        for path in ("/?tab=schedule", "/api/operations/schedule?workspace=" + self.workspace):
            status, _, html = self.request(path)
            self.assertEqual(status, 200)
            self.assertIn("未命名任务", html)
            self.assertIn("<small>已采纳方案</small>", html)
            self.assertNotIn(target_id, html)

        with session(self.temp.settings.db_path) as db:
            del item["setup_scope"]
            db.execute("UPDATE schedule_versions SET items=? WHERE id=?", (json.dumps(version["items"]), version["id"]))
        for path in ("/?tab=schedule", "/api/operations/schedule?workspace=" + self.workspace):
            status, _, body = self.request(path)
            self.assertEqual(status, 422)
            self.assertIn(version["id"], body)
            self.assertIn("setup_scope", body)

    def test_catalog_summary_failure_can_be_rebuilt_from_the_error_page(self):
        fields = {"workspace": self.workspace, "csrf": self.csrf_at("/")}
        self.assertEqual(self.request("/actions/survey", fields)[0], 303)
        with session(self.temp.settings.db_path) as db:
            revision = latest_catalog(db, self.workspace)
            coverage = revision["coverage"]
            del coverage["diff_counts"]
            db.execute("UPDATE catalog_versions SET coverage=? WHERE id=?", (json.dumps(coverage), revision["id"]))
        query = urlencode({"workspace": self.workspace, "catalog": revision["id"]})
        status, _, page = self.request("/?tab=catalog&" + query)
        self.assertEqual(status, 422)
        self.assertIn(revision["id"], page)
        self.assertIn("coverage.diff_counts", page)
        self.assertEqual(self.request("/api/catalog/results?" + query)[0], 422)
        rebuild = next(node for node in _Doc(page).tags("form") if node.attrs["action"] == "/actions/survey")
        payload = {node.attrs["name"]: node.attrs["value"] for node in rebuild.walk() if node.tag == "input"}
        self.assertEqual(payload, fields)
        self.assertEqual(self.request(rebuild.attrs["action"], payload)[0], 303)
        with session(self.temp.settings.db_path) as db:
            newest = latest_catalog(db, self.workspace)
            self.assertEqual(newest["parent_id"], revision["id"])
            self.assertEqual(newest["coverage"]["diff_counts"], {"added": 0, "changed": 0, "removed": 0})

    def test_edit_uses_form_units_invalidates_open_preview_and_builds_new_catalogue(self):
        ok, _, home = self.request("/")
        self.assertEqual(ok, 200)
        self.assertEqual(_Doc(home).tags("h1")[0].deep_text(), "年度机会目录")
        with session(self.temp.settings.db_path) as db:
            original = latest_catalog(db, self.workspace)
            baseline = latest_schedule(db, self.workspace)
            proposals = list_proposals(db, self.workspace, original["id"])
            self.assertTrue(any(p["duration_s"] > 300 for p in proposals))
            selected = next(p for p in proposals if p["ranking_mode"] == UTILITY)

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

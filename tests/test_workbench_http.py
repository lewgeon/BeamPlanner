"""Exercise the equipment → catalogue → proposal transition through actual HTTP forms."""
from __future__ import annotations

import json
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import date, timedelta
from http.server import ThreadingHTTPServer
from unittest.mock import patch
from urllib.parse import urlsplit, parse_qs, urlencode

from tests.support import PLANNING_FIXTURE_TIME, TempV2
from tests.test_ui_workbench import _Doc
from tests.http_forms import FormClient
from app.server import BeamHandler
from beamplanner_status import (
    BLOCKED, CONFIRMED, FEASIBILITY_URGENCY, KNOWN, NOMINAL, QUALIFIED, READY, REJECTED, UTILITY,
)
from beamplanner.catalog import CATALOG_WINDOW_EVIDENCE, catalog_target_coverage, catalog_window_trace
from beamplanner.demo import synthetic_target
from beamplanner.ephemeris import visibility
from beamplanner.events import ingest_event, load_fixture_events
from beamplanner.live_event import build_event_from_target
from beamplanner.models import Window
from beamplanner.schedule import validate_items
from beamplanner.storage import (
    add_workspace_member, create_workspace, get_preview, get_target, insert_preview, insert_schedule_version,
    latest_catalog, latest_profile, latest_schedule, list_catalogs, list_events, list_notifications, list_proposals,
    list_schedule_history, save_profile, session, upsert_target,
)
from beamplanner.utils import parse_iso


class WorkbenchHTTPTests(FormClient, unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("app.server.utcnow", return_value=PLANNING_FIXTURE_TIME))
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

    def _ingest_schedule_case(self, db, profile, event, start, end):
        search = {**event["search"], "start_utc": start, "end_utc": end}
        window = Window(parse_iso(start), parse_iso(end), 45.0, 0.1, search["coarse_step_s"],
                        min_range_at=parse_iso(start))
        with patch("beamplanner.events.select_event_window", return_value=(window, "")):
            return ingest_event(db, workspace_id=self.workspace, profile=profile, backfill=True,
                                event={**event, "search": search})

    def _event_candidate(self, target_id, duration_s=300):
        with session(self.temp.settings.db_path) as db:
            event = next(e for e in list_events(db, self.workspace) if e["target_id"] == target_id)
            return next(p for p in list_proposals(db, self.workspace, event_id=event["id"]) if p["duration_s"] == duration_s)

    def test_workspace_writes_require_an_explicit_workspace(self):
        other = "ws-z-second"
        with session(self.temp.settings.db_path) as db:
            create_workspace(db, other, "另一工作区", simulation=True)
            add_workspace_member(db, other, self.temp.user["id"], role="owner")
            original = list_catalogs(db, self.workspace)
        csrf = self.csrf_at(f"/?workspace={other}")
        for action in ("survey", "equipment_create", "explain_proposal"):
            for workspace_fields in ({}, {"workspace": " "}):
                with self.subTest(action=action, workspace_fields=workspace_fields):
                    status, _, body = self.request(f"/actions/{action}", {"csrf": csrf, **workspace_fields})
                    self.assertEqual(status, 422)
                    self.assertIn("提交缺少工作区", body)
        with session(self.temp.settings.db_path) as db:
            self.assertEqual(list_catalogs(db, self.workspace), original)
            self.assertEqual(list_catalogs(db, other), [])

    def test_recommendations_compare_quality_margin_and_open_the_shortest_plan(self):
        with session(self.temp.settings.db_path) as db:
            catalog = latest_catalog(db, self.workspace)
        ryugu = next(key for key, entry in catalog_target_coverage(catalog).items() if entry["name"] == "Ryugu")
        fields = {
            "workspace": self.workspace, "tab": "catalog", "catalog": catalog["id"],
            "recommend": "target", "recommend_target": ryugu,
            "recommend_start": "2027-01-01", "recommend_end": "2027-01-01", "search_recommendations": "1",
        }
        path = "/?" + urlencode(fields)
        status, _, page = self.request(path)
        self.assertEqual(status, 200)
        self.assertIn("积分 29 分钟 · 占机 37 分钟", page)
        self.assertIn("积分 23 分钟 · 占机 31 分钟", page)
        self.assertIn("余量 +0.10 dB", page)
        self.assertIn("10.10 dB", page)
        self.assertIn("多占机 6 分钟，预测信噪比高 1.01 dB", page)
        self.assertIn("最省机时方案则会低于门限", page)
        self.assertIn("打开推荐方案", page)
        self.assertIn("打开最省机时方案", page)
        with session(self.temp.settings.db_path) as db:
            self.assertEqual(list_proposals(db, self.workspace, catalog["id"]), [])
        forms = [node for node in _Doc(page).tags("form") if node.attrs.get("action") == "/actions/open_recommendation"]
        shortest = next(node for node in forms if "最省机时" in node.deep_text())
        payload = {node.attrs["name"]: node.attrs.get("value", "") for node in shortest.walk() if node.tag == "input"}
        status, location, _ = self.request("/actions/open_recommendation", payload)
        self.assertEqual(status, 303)
        status, _, detail = self.request(location)
        self.assertEqual(status, 200)
        self.assertIn("返回观测推荐", detail)
        self.assertIn("积分 23 分钟，加上准备共占机 31 分钟", detail)
        self.assertIn("比本站 10 dB 门限高 0.10 dB", detail)
        self.assertIn("生成日程变更预览", detail)
        with session(self.temp.settings.db_path) as db:
            [saved] = list_proposals(db, self.workspace, catalog["id"])
            self.assertEqual(saved["duration_s"], 1380)
            self.assertTrue(catalog_window_trace(saved)["recommendation"])

        budget_status, _, constrained = self.request(path + "&recommend_minutes=30")
        self.assertEqual(budget_status, 200)
        self.assertIn("当天预计达标至少需占机 31 分钟", constrained)
        self.assertNotIn("打开推荐方案", constrained)
        date_fields = {**fields, "recommend": "day", "recommend_target": ""}
        date_status, _, by_date = self.request("/?" + urlencode(date_fields))
        self.assertEqual(date_status, 200)
        self.assertIn("Ryugu", by_date)
        self.assertIn("Eros", by_date)
        self.assertIn("预测未达标", by_date)
        eros = next(key for key, entry in catalog_target_coverage(catalog).items() if entry["name"] == "Eros")
        days = {**fields, "recommend_target": eros, "recommend_end": "2027-01-03"}
        days_status, _, by_target = self.request("/?" + urlencode(days))
        self.assertEqual(days_status, 200)
        self.assertIn("已评估 3 个目录可见日", by_target)
        self.assertIn("当前查询条件下没有预计达标方案", by_target)

    def test_ai_request_runs_the_same_recommendation_query(self):
        handler = self.server.RequestHandlerClass
        handler.settings = replace(self.temp.settings, llm_endpoint="https://model.example/chat/completions",
                                   llm_api_key="test-key", llm_model="test-model")
        with session(self.temp.settings.db_path) as db:
            catalog = latest_catalog(db, self.workspace)
        result = {
            "recommend": "day", "recommend_target": "", "recommend_start": "2027-01-01",
            "recommend_end": "", "recommend_minutes": "40", "recommend_margin": "1",
            "recommend_priority": "least_time", "method": "range_rate", "clarification": "",
        }
        fields = {"workspace": self.workspace, "catalog": catalog["id"], "csrf": self.csrf_at("/"),
                  "planning_request": "2027-01-01有40分钟机时，推荐一个定轨目标"}
        model_reply = {"choices": [{"message": {"content": json.dumps(result)}}]}
        with patch("beamplanner.ai._post", return_value=model_reply) as model:
            status, location, _ = self.request("/actions/interpret_planning_request", fields)
        self.assertEqual(status, 303)
        model.assert_called_once()
        query = parse_qs(urlsplit(location).query)
        self.assertEqual(query["recommend"], ["day"])
        self.assertEqual(query["recommend_minutes"], ["40"])
        self.assertEqual(query["recommend_priority"], ["least_time"])
        status, _, page = self.request(location)
        self.assertEqual(status, 200)
        self.assertIn("打开推荐方案", page)
        self.assertIn("Ryugu", page)

    def test_search_event_http_shows_station_window_and_frozen_proposal_evidence(self):
        target = {**synthetic_target(2), "id": "event-computed", "canonical_id": "SIM-COMPUTED",
                  "orbit_version": "recorded-orbit"}
        event = build_event_from_target(target, "2027-01-29T00:00:00Z", "2027-01-31T00:00:00Z",
                                        coarse_step_s=3600, refine_step_s=60)
        fixture_dir = self.temp.settings.db_path.parent
        (fixture_dir / "events.json").write_text(json.dumps({"events": [event]}), encoding="utf-8")
        self.server.RequestHandlerClass.settings = replace(self.temp.settings, fixture_dir=fixture_dir)
        fields = {"workspace": self.workspace, "csrf": self.csrf_at("/"), "event_key": event["key"]}
        status, location, _ = self.request("/actions/inject_event", fields)
        self.assertEqual(status, 303)
        page = _Doc(self.request(location)[2])
        detail = page.by_id("sec-selected")[0].deep_text()
        self.assertIn("本站窗口（UTC）", detail)
        self.assertIn("2027-01-29 21:10:00", detail)
        self.assertNotIn("来源名义窗口", detail)
        link = next(node.attrs["href"] for node in page.by_class("op-option") if node.deep_text().startswith("300 s"))
        with session(self.temp.settings.db_path) as con:
            con.execute("UPDATE targets SET orbit_version='newer' WHERE id=?", (target["id"],))
        status, _, body = self.request(link)
        self.assertEqual(status, 200)
        self.assertIn("计算所用轨道版本", body)
        self.assertIn("recorded-orbit", body)
        self.assertIn("0.214860", body)
        self.assertNotIn('>event_window<', body)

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

    def test_event_details_recompute_station_window_after_site_edit(self):
        with session(self.temp.settings.db_path) as db:
            event_id = next(e["id"] for e in list_events(db, self.workspace) if e["target_id"] == "tgt-2027-xa1")
        query = urlencode({"workspace": self.workspace, "tab": "events", "event": event_id})

        def detail():
            status, _, page = self.request("/?" + query)
            self.assertEqual(status, 200)
            status, _, fragment = self.request("/api/operations/events?region=inspector&" + query)
            self.assertEqual(status, 200)
            self.assertIn(fragment, page)
            return _Doc(fragment).by_id("sec-selected")[0].deep_text()

        original = detail()
        self.assertIn("本站窗口（UTC）2027-03-12 18:00:00–22:00:00", original)
        self.assertIn("最大仰角58.4°", original)
        self.assertIn("设备配置 2026.11-demo", original)
        page = _Doc(self.request("/?tab=equipment&edit=1")[2])
        editor = next(form for form in page.tags("form") if form.attrs.get("action") == "/actions/update_equipment")
        fields = {node.attrs["name"]: node.attrs.get("value", "") for node in editor.walk() if node.tag == "input"}
        self.assertEqual(self.request("/actions/update_equipment", {**fields, "altitude_m": "101"})[0], 303)
        revised = detail()
        self.assertIn("设备配置 edit-0001", revised)
        self.assertIn("已生成候选方案", revised)
        self.assertIn("历史方案 · 3", revised)
        self.assertIn("2027-03-12 18:00:00–22:00:00", revised)

    def test_event_with_gain_but_missing_cost_stays_available_and_notifies(self):
        with session(self.temp.settings.db_path) as db:
            profile = latest_profile(db, self.workspace)
            profile["identity"]["version"] = "cost-policy"
            profile["policy"]["weights"].update(w_t=0.2, w_c=0.1)
            del profile["radar"]["electricity_price_per_kwh"]
            save_profile(db, self.workspace, profile)
        fields = {"workspace": self.workspace, "csrf": self.csrf_at("/"), "event_key": "evt-2027-tc3-live"}
        status, location, _ = self.request("/actions/inject_event", fields)
        self.assertEqual(status, 303)
        result = parse_qs(urlsplit(location).query)
        self.assertEqual(result["msg_level"], ["info"], result["msg"])
        event_id = result["event"][0]
        with session(self.temp.settings.db_path) as db:
            event = next(item for item in list_events(db, self.workspace) if item["id"] == event_id)
            self.assertEqual(event["ranking_mode"], FEASIBILITY_URGENCY)
            plans = list_proposals(db, self.workspace, event_id=event_id)
            qualified = [plan for plan in plans if plan["feasibility_status"] == QUALIFIED]
            self.assertTrue(qualified)
            for plan in qualified:
                self.assertEqual(plan["g_status"], KNOWN)
                self.assertIsNotNone(plan["g_nats"])
                self.assertIsNone(plan["u_value"])
                self.assertEqual(plan["ranking_mode"], FEASIBILITY_URGENCY)
            notice, = list_notifications(db, self.workspace)
            self.assertEqual(notice["event_id"], event_id)
            self.assertIn("U 不可用", notice["body"])
        page = _Doc(self.request(location)[2])
        selected = page.by_id("sec-selected")[0]
        self.assertIn("可行性—紧迫性轨", selected.deep_text())
        self.assertIn("U 不可用", selected.deep_text())
        self.assertIn("U 不可用", page.by_id("notification-list")[0].deep_text())
        detail = page.by_class("op-option")[0].attrs["href"]
        self.assertIn("U 不可用", self.request(detail)[2])

    def test_event_details_distinguish_missing_inputs(self):
        original = load_fixture_events(self.temp.settings.fixture_dir / "events.json")[0]
        cases = (
            ("missing-target", {"target": None}, "缺少目标资料"),
            ("missing-orbit", {"target": {**original["target"], "elements": {}}}, "缺少轨道根数"),
            ("missing-physical", {"target": {**original["target"], "physical": {}}}, "缺少有效的直径或反照率"),
        )
        with session(self.temp.settings.db_path) as db:
            profile = latest_profile(db, self.workspace)
            records = [(key, reason, ingest_event(db, workspace_id=self.workspace, profile=profile, backfill=True,
                                                   event={**original, "key": key, "event_version": version, **overrides}))
                       for version, (key, overrides, reason) in enumerate(cases, start=2)]
        for key, reason, record in records:
            with self.subTest(key=key):
                page = self.request("/?" + urlencode({"tab": "events", "event": record["event_id"]}))[2]
                self.assertIn(reason, page)
                self.assertIn("暂无可执行方案", page)
                self.assertEqual("本站窗口（UTC）" in page, key == "missing-physical")

    def test_event_details_distinguish_historical_assessment_from_late_unassessed_event(self):
        fixtures = {e["key"]: e for e in load_fixture_events(self.temp.settings.fixture_dir / "events.json")}
        with session(self.temp.settings.db_path) as db:
            profile = latest_profile(db, self.workspace)
            historical = next(e["id"] for e in list_events(db, self.workspace) if e["target_id"] == "tgt-2027-qb2")
            ingest_event(db, workspace_id=self.workspace, profile=profile, backfill=True,
                         event=fixtures["evt-2027-qb2-update"])
            late = ingest_event(db, workspace_id=self.workspace, profile=profile, backfill=True,
                                event={**fixtures["evt-2027-qb2-short-arc"], "key": "qb2-late-discovery"})["event_id"]
        for event_id, expected in ((historical, "历史评估"), (late, "未评估")):
            status, _, page = self.request("/?" + urlencode({"tab": "events", "event": event_id}))
            self.assertEqual(status, 200)
            assessment = next(n for n in _Doc(page).tags("section") if n.attrs.get("aria-labelledby") == "event-assessment")
            self.assertEqual(next(n.deep_text() for n in assessment.walk() if n.tag == "strong"), expected)
            self.assertEqual(any(n.tag == "span" and "badge" in n.classes for n in assessment.walk()), event_id == historical)
            if event_id == late:
                self.assertIn("已有更新的目标轨道", assessment.deep_text())

    def test_catalog_proposal_displays_its_source_and_calculation_window(self):
        status, _, _ = self.request("/actions/survey", {
            "workspace": self.workspace, "csrf": self.csrf_at("/"),
        })
        self.assertEqual(status, 303)
        target_id = synthetic_target(2)["id"]
        with session(self.temp.settings.db_path) as db:
            catalog = latest_catalog(db, self.workspace)
            self.assertEqual(list_proposals(db, self.workspace, catalog["id"]), [])
        status, location, _ = self.request("/actions/generate_day_proposals", {
            "workspace": self.workspace, "csrf": self.csrf_at("/"), "catalog": catalog["id"],
            "target": target_id, "day": "2027-01-01",
        })
        self.assertEqual(status, 303)
        results = _Doc(self.request(location)[2])
        self.assertIn("共 3 条", results.by_id("catalog-results")[0].deep_text())
        self.assertFalse(results.by_class("cat-tracks"))
        legacy = self.request(location.split("#", 1)[0] + "&track=information_needed")[2]
        self.assertEqual(results.by_id("catalog-results")[0].deep_text(),
                         _Doc(legacy).by_id("catalog-results")[0].deep_text())
        with session(self.temp.settings.db_path) as db:
            windows = {item["opportunity_id"]: item for item in catalog["opportunities"]}
            proposal = next(item for item in list_proposals(db, self.workspace, catalog["id"])
                            if item["target_id"] == target_id and item["duration_s"] == 300
                            and item["start_utc"] == "2027-01-01T01:16:00+00:00")
            trace = next(item for item in proposal["evidence"] if item["kind"] == CATALOG_WINDOW_EVIDENCE)
            source = windows[proposal["opportunity_id"]]
            refined = trace["refined_window"]
            self.assertEqual((source["start_utc"], source["end_utc"]),
                             ("2027-01-01T01:16:00+00:00", "2027-01-01T12:46:00+00:00"))
            self.assertEqual((refined["start_utc"], refined["end_utc"]),
                             ("2027-01-01T01:16:00+00:00", "2027-01-01T12:46:00+00:00"))
        path = "/?" + urlencode({"workspace": self.workspace, "tab": "proposal", "proposal": proposal["id"]})
        status, _, page = self.request(path)
        self.assertEqual(status, 200)
        fields = {row.children[0].deep_text(): row.children[1].deep_text()
                  for row in _Doc(page).by_class("fields__row")}
        for label, window in (("目录来源窗口（UTC）", source), ("方案计算窗口（UTC）", refined)):
            expected = window["start_utc"][:19].replace("T", " ") + "–" + window["end_utc"][11:19]
            self.assertEqual(fields[label], expected)
        self.assertEqual(fields["设备准备（UTC）"], "2027-01-01 01:08:00–01:16:00 · 480 s · 计算窗口前")
        self.assertEqual(fields["积分观测（UTC）"], "2027-01-01 01:16:00–01:21:00 · 300 s")
        self.assertEqual(fields["所需设备占用（UTC）"], "2027-01-01 01:08:00–01:21:00")

        fields = {"workspace": self.workspace, "csrf": self.csrf_at("/")}
        status, preview_url, _ = self.request("/actions/preview", {**fields, "proposal_id": proposal["id"]})
        self.assertEqual(status, 303)
        preview_id = parse_qs(urlsplit(preview_url).query)["preview"][0]
        status, _, _ = self.request("/actions/confirm", {
            **fields, "preview_id": preview_id, "idempotency_key": "publish-historical-catalog",
        })
        self.assertEqual(status, 303)
        with session(self.temp.settings.db_path) as db:
            published = latest_schedule(db, self.workspace)
            self.assertTrue(any(item.get("proposal_id") == proposal["id"] for item in published["items"]))
            historical_evidence = [{key: value for key, value in item.items() if key != "day"}
                                   if item == trace else item for item in proposal["evidence"]]
            db.execute("UPDATE proposals SET evidence=? WHERE id=?", (json.dumps(historical_evidence), proposal["id"]))
        day_results = _Doc(self.request(location)[2]).by_id("catalog-results")[0]
        day_links = [link.attrs.get("href", "") for link in day_results.walk() if link.tag == "a"]
        self.assertEqual(sum("proposal=" in href for href in day_links), 2)
        self.assertTrue(all("proposal=" + proposal["id"] not in href for href in day_links))
        self.assertEqual(self.request(path)[0], 200)
        with session(self.temp.settings.db_path) as db:
            legacy_coverage = {**catalog["coverage"], "full_windows": False}
            db.execute("UPDATE catalog_versions SET coverage=? WHERE id=?", (json.dumps(legacy_coverage), catalog["id"]))
        status, _, page = self.request(path)
        self.assertEqual(status, 200)
        fields = {row.children[0].deep_text(): row.children[1].deep_text()
                  for row in _Doc(page).by_class("fields__row")}
        self.assertEqual(fields["目录来源窗口（UTC）"], "未记录")
        self.assertEqual(fields["方案计算窗口（UTC）"], "2027-01-01 01:16:00–12:46:00")
        self.assertEqual(fields["计算窗口最近距离 / AU"], f'{refined["min_range_au"]:.6f}')
        agenda = "/?" + urlencode({"tab": "schedule", "version": published["id"], "agenda_day": "2027-01-01"})
        self.assertIn("proposal=" + proposal["id"], self.request(agenda)[2])
        with session(self.temp.settings.db_path) as db:
            self.assertEqual(latest_schedule(db, self.workspace), published)
            legacy_evidence = [item for item in proposal["evidence"] if item != trace]
            db.execute("UPDATE proposals SET evidence=? WHERE id=?", (json.dumps(legacy_evidence), proposal["id"]))
        status, _, page = self.request(path)
        self.assertEqual(status, 200)
        self.assertIn("该目录方案未保存计算窗口证据", page)
        self.assertIn('<dt class="fields__term">目录来源窗口（UTC）</dt><dd class="fields__value">未记录</dd>', page)
        self.assertNotIn("方案计算窗口（UTC）", page)
        self.assertIn('<dt class="fields__term">计算窗口最近距离 / AU</dt><dd class="fields__value">—</dd>', page)

    def test_event_proposal_details_show_station_window_and_preparation_on_either_side(self):
        with session(self.temp.settings.db_path) as db:
            ids = {e["target_id"]: e["id"] for e in list_events(db, self.workspace)}
        examples = (
            ("tgt-2027-xa1", "2027-03-12", "18:00:00", "22:00:00", "17:52:00", "18:00:00", "18:05:00", "计算窗口前", "0.088920"),
            ("tgt-2027-qb2", "2027-04-02", "20:00:00", "23:30:00", "20:00:00", "20:08:00", "20:13:00", "计算窗口内", "0.118277"),
        )
        for target, day, start, end, preparation, integration, finish, scope, distance in examples:
            with self.subTest(target=target):
                route = "/?" + urlencode({"tab": "events", "event": ids[target]})
                source = _Doc(self.request(route)[2])
                link = next(node.attrs["href"] for node in source.by_class("op-option") if node.deep_text().startswith("300 s"))
                status, _, page = self.request(link)
                self.assertEqual(status, 200)
                fields = {row.children[0].deep_text(): row.children[1].deep_text() for row in _Doc(page).by_class("fields__row")}
                self.assertEqual(fields["方案计算窗口（UTC）"], f"{day} {start}–{end}")
                self.assertEqual(fields["设备准备（UTC）"], f"{day} {preparation}–{integration} · 480 s · {scope}")
                self.assertEqual(fields["积分观测（UTC）"], f"{day} {integration}–{finish} · 300 s")
                self.assertEqual(fields["所需设备占用（UTC）"], f"{day} {preparation}–{finish}")
                self.assertEqual(fields["计算窗口最近距离 / AU"], distance)

    def test_proposal_quality_uses_midpoint_distance_near_nearest_sample(self):
        target = synthetic_target(2)
        with session(self.temp.settings.db_path) as db:
            catalog = latest_catalog(db, self.workspace)
            profile = latest_profile(db, self.workspace)
        query = {"workspace": self.workspace, "catalog": catalog["id"], "target": target["id"], "day": "2027-08-15"}
        status, _, _ = self.request("/actions/generate_day_proposals", {**query, "csrf": self.csrf_at("/")})
        self.assertEqual(status, 303)
        with session(self.temp.settings.db_path) as db:
            candidate = next(p for p in list_proposals(db, self.workspace, catalog["id"], target_id=target["id"],
                                                       observing_day=date(2027, 8, 15))
                             if p["duration_s"] == 300 and p["start_utc"] == "2027-08-15T03:42:00+00:00")
        window = catalog_window_trace(candidate)["refined_window"]
        nearest = parse_iso(window["min_range_at_utc"])
        self.assertEqual(nearest.isoformat(), "2027-08-15T03:47:00+00:00")
        self.assertGreaterEqual(nearest, parse_iso(candidate["start_utc"]))
        self.assertLessEqual(nearest, parse_iso(candidate["end_utc"]))
        self.assertAlmostEqual(visibility(nearest, target, profile)["range_au"], window["min_range_au"], places=6)
        start_at, end_at = parse_iso(candidate["start_utc"]), parse_iso(candidate["end_utc"])
        midpoint = start_at + (end_at - start_at) / 2
        self.assertAlmostEqual(candidate["quality"]["snr_range_au"],
                               visibility(midpoint, target, profile)["range_au"], places=6)
        status, _, page = self.request("/?" + urlencode({"tab": "proposal", "proposal": candidate["id"]}))
        self.assertEqual(status, 200)
        fields = {row.children[0].deep_text(): row.children[1].deep_text() for row in _Doc(page).by_class("fields__row")}
        self.assertEqual(fields["积分观测（UTC）"], "2027-08-15 03:42:00–03:47:00 · 300 s")
        self.assertEqual(fields["所需设备占用（UTC）"], "2027-08-15 03:34:00–03:47:00")
        self.assertEqual(fields["计算窗口最近距离 / AU"], "0.504559")
        self.assertEqual(fields["积分中点站心距离 / AU"], "0.504559")
        self.assertIn("预测信噪比按积分中点站心距离和方案积分时长估算", page)

    def test_event_proposal_preserves_fractional_times_when_setup_is_zero(self):
        editor = next(form for form in _Doc(self.request("/?tab=equipment&edit=1")[2]).tags("form")
                      if form.attrs.get("action") == "/actions/update_equipment")
        values = {node.attrs["name"]: node.attrs.get("value", "") for node in editor.walk() if node.tag == "input"}
        self.assertEqual(self.request("/actions/update_equipment", {**values, "setup_seconds": "0"})[0], 303)
        template = load_fixture_events(self.temp.settings.fixture_dir / "events.json")[0]
        event = {**template, "key": "fractional-window", "event_type": "orbit_update", "event_version": 2,
                 "search": {**template["search"], "start_utc": "2027-03-13T02:00:00.200000+08:00"}}
        with session(self.temp.settings.db_path) as db:
            profile = latest_profile(db, self.workspace)
            record = ingest_event(db, workspace_id=self.workspace, profile=profile, event=event, backfill=True)
            candidate = next(p for p in list_proposals(db, self.workspace, event_id=record["event_id"])
                             if p["duration_s"] == 300)
        status, _, page = self.request("/?" + urlencode({"tab": "proposal", "proposal": candidate["id"]}))
        self.assertEqual(status, 200)
        fields = {row.children[0].deep_text(): row.children[1].deep_text() for row in _Doc(page).by_class("fields__row")}
        period = "2027-03-12 18:00:00.200000–18:05:00.200000"
        self.assertEqual(fields["设备准备（UTC）"], "无需设备准备")
        self.assertEqual(fields["积分观测（UTC）"], f"{period} · 300 s")
        self.assertEqual(fields["所需设备占用（UTC）"], period)
        self.assertEqual(fields["方案计算窗口（UTC）"], "2027-03-12 18:00:00.200000–22:00:00")

    def test_generates_selected_day_and_previews_cross_midnight_source(self):
        target_id = synthetic_target(2)["id"]
        day = "2027-01-16"
        with session(self.temp.settings.db_path) as db:
            catalog = latest_catalog(db, self.workspace)
            baseline = latest_schedule(db, self.workspace)
            original = list_proposals(db, self.workspace, catalog["id"])
            self.assertEqual(original, [])
            source = next(w for w in catalog["opportunities"] if w["target_id"] == target_id
                          and w["start_utc"] == "2027-01-15T22:55:00+00:00")
        action = "/actions/generate_day_proposals"
        initial = self.request("/")[2]
        self.assertIn('data-focus-key="mode-target"', initial)
        self.assertNotIn("tab=proposal", initial)
        filters = {"workspace": self.workspace, "tab": "catalog", "catalog": catalog["id"],
                   "target": target_id, "day": day, "mode": "day", "view": "proposals"}
        _, _, selected = self.request("/?" + urlencode(filters))
        self.assertNotIn("tab=proposal", selected)
        fragment_headers = {"X-Beam-Planning": "1"}
        status, _, fragment = self.request("/?" + urlencode(filters), headers=fragment_headers)
        self.assertEqual(status, 200)
        self.assertIn(fragment, selected)
        self.assertFalse(_Doc(fragment).by_id("catalog-browser"))
        self.assertEqual(self.request("/?tab=schedule", headers=fragment_headers)[0], 204)
        self.assertEqual(self.request("/?" + urlencode({**filters, "workspace": "other"}), headers=fragment_headers)[0], 403)
        date_url = "/?" + urlencode({"tab": "catalog", "mode": "day", "day": day})
        directory = _Doc(self.request(date_url)[2])
        generate = directory.by_id("catalog-day-plan")[0]
        self.assertEqual(generate.attrs["action"], action)
        fields = {n.attrs["name"]: n.attrs["value"] for n in generate.walk() if n.tag == "input"}
        selecting = next(n for n in directory.tags("button") if n.attrs.get("value") == f"{day}:{target_id}")
        fields[selecting.attrs["name"]] = selecting.attrs["value"]
        with session(self.temp.settings.db_path) as db:
            self.assertEqual(list_proposals(db, self.workspace, catalog["id"]), original)
        status, redirect, _ = self.request(action, fields)
        self.assertEqual(status, 303)
        self.assertIn("view=proposals", redirect)
        _, _, results = self.request(redirect)
        pane = _Doc(results).tags("dialog")[0]
        links = [a.attrs["href"] for a in pane.walk() if a.tag == "a" and "tab=proposal" in a.attrs["href"]]
        self.assertEqual(len(links), 6)
        legacy_results = _Doc(self.request("/?" + urlencode({**filters, "mode": "", "track": "utility"}))[2])
        legacy_table = legacy_results.by_id("catalog-results")[0]
        self.assertEqual([n.deep_text() for n in legacy_table.walk() if n.tag == "th"],
                         [n.deep_text() for n in pane.walk() if n.tag == "th"])
        self.assertEqual(len([n for n in legacy_table.walk() if n.tag == "a" and "tab=proposal" in n.attrs["href"]]), 6)
        self.assertNotIn("生成当天候选方案", pane.deep_text())
        self.assertFalse(any(n.attrs.get("class") == "cat-tracks" for n in pane.walk()))
        detail = links[0]
        proposal_id = parse_qs(urlsplit(detail).query)["proposal"][0]
        with session(self.temp.settings.db_path) as db:
            saved = list_proposals(db, self.workspace, catalog["id"], target_id=target_id,
                                   observing_day=date.fromisoformat(day))
            self.assertEqual(len(saved), 6)
            self.assertTrue(all(day <= p["start_utc"] < p["end_utc"] <= "2027-01-17T00:00:00+00:00" for p in saved))
            displayed = next(p for p in saved if p["id"] == proposal_id)
            self.assertEqual(displayed["opportunity_id"], source["opportunity_id"])
            trace = catalog_window_trace(displayed)
            self.assertEqual(trace["refined_window"]["start_utc"], "2027-01-16T00:00:00+00:00")
            self.assertTrue(trace["refined_window"]["window_id"].startswith("ref-"))
        status, _, page = self.request(detail)
        self.assertEqual(status, 200)
        self.assertIn("2027-01-15 22:55:00", page)
        detail_doc = _Doc(page)
        self.assertIn("view=proposals", detail_doc.by_class("planning-back")[0].attrs["href"])
        close = parse_qs(urlsplit(detail_doc.by_class("planning-close")[0].attrs["href"]).query)
        self.assertEqual(close["day"], [day])
        self.assertEqual(close["mode"], ["day"])
        self.assertNotIn("target", close)
        preview_form = next(f for f in detail_doc.tags("form") if f.attrs.get("action") == "/actions/preview")
        preview_fields = {n.attrs["name"]: n.attrs["value"] for n in preview_form.walk() if n.tag == "input"}
        status, preview_url, _ = self.request("/actions/preview", preview_fields)
        self.assertEqual(status, 303)
        preview_id = parse_qs(urlsplit(preview_url).query)["preview"][0]
        self.assertEqual(parse_qs(urlsplit(preview_url).query)["tab"], ["proposal"])
        review = _Doc(self.request(preview_url)[2])
        self.assertIn("日程变更预览", review.tags("dialog")[0].deep_text())
        self.assertTrue(review.by_id("catalog-browser"))
        self.assertFalse(review.by_id("schedule-view"))
        self.assertEqual(self.request(action, fields)[0], 303)
        with session(self.temp.settings.db_path) as db:
            self.assertEqual(list_proposals(db, self.workspace, catalog["id"], target_id=target_id,
                                            observing_day=date.fromisoformat(day)), saved)
            self.assertEqual(get_preview(db, self.workspace, preview_id)["proposal_id"], proposal_id)
            self.assertEqual(latest_schedule(db, self.workspace)["id"], baseline["id"])

    def test_keeps_annual_windows_without_offering_candidates_when_method_is_missing(self):
        target_id = synthetic_target(2)["id"]
        day = date(2027, 1, 1)
        with session(self.temp.settings.db_path) as db:
            profile = latest_profile(db, self.workspace)
            del profile["constraints"]["supported_methods"]
            profile["identity"]["version"] = "no-measurement-method"
            save_profile(db, self.workspace, profile)
        csrf = self.csrf_at("/")
        status, _, _ = self.request("/actions/survey", {"workspace": self.workspace, "csrf": csrf})
        self.assertEqual(status, 303)
        with session(self.temp.settings.db_path) as db:
            catalog = latest_catalog(db, self.workspace)
            self.assertEqual(catalog["profile_version"], "no-measurement-method")
            self.assertIn(day, catalog_target_coverage(catalog)[target_id]["dates"])
        fields = {"workspace": self.workspace, "csrf": csrf, "catalog": catalog["id"], "target": target_id,
                  "day": day.isoformat(), "mode": "target"}
        status, location, _ = self.request("/actions/generate_day_proposals", fields)
        self.assertEqual(status, 303)
        with session(self.temp.settings.db_path) as db:
            self.assertEqual(list_proposals(db, self.workspace, catalog["id"], target_id=target_id), [])
        self.assertIn("设备未配置测距/测速方式", parse_qs(urlsplit(location).query)["msg"][0])

    def test_legacy_candidate_and_preview_cannot_be_published_without_a_supported_method(self):
        proposal = self.temp.plan_demo_day()[0]
        csrf = self.csrf_at("/")
        action_fields = {"workspace": self.workspace, "csrf": csrf, "proposal_id": proposal["id"]}
        status, location, _ = self.request("/actions/preview", action_fields)
        self.assertEqual(status, 303)
        preview_url = location
        preview_id = parse_qs(urlsplit(location).query)["preview"][0]
        with session(self.temp.settings.db_path) as db:
            schedule_id = latest_schedule(db, self.workspace)["id"]
            profile = latest_profile(db, self.workspace)
            del profile["constraints"]["supported_methods"]
            save_profile(db, self.workspace, profile)

        details = "/?" + urlencode({"workspace": self.workspace, "tab": "proposal", "proposal": proposal["id"]})
        for url, action in ((details, "preview"), (preview_url, "confirm")):
            with self.subTest(page=action):
                status, _, page = self.request(url)
                self.assertEqual(status, 200)
                self.assertTrue("设备未配置测距/测速方式" in page)
                form = next(f for f in _Doc(page).tags("form") if f.attrs.get("action") == f"/actions/{action}")
                submit = next(n for n in form.walk() if n.tag == "button")
                self.assertIn("disabled", submit.attrs)

        for action, fields in (("preview", action_fields), ("confirm", {**action_fields, "preview_id": preview_id,
                                                                        "idempotency_key": "old-preview"})):
            with self.subTest(action=action):
                status, location, _ = self.request(f"/actions/{action}", fields)
                self.assertEqual(status, 303)
                self.assertIn("设备未配置测距/测速方式", parse_qs(urlsplit(location).query)["msg"][0])
        with session(self.temp.settings.db_path) as db:
            self.assertEqual(latest_schedule(db, self.workspace)["id"], schedule_id)

    def test_published_catalog_confirmation_can_retry_without_current_method(self):
        proposal = self.temp.plan_demo_day()[0]
        fields = {"workspace": self.workspace, "csrf": self.csrf_at("/")}
        status, location, _ = self.request("/actions/preview", {**fields, "proposal_id": proposal["id"]})
        self.assertEqual(status, 303)
        preview_id = parse_qs(urlsplit(location).query)["preview"][0]
        confirm = {**fields, "preview_id": preview_id, "idempotency_key": "published-catalog"}
        status, published, _ = self.request("/actions/confirm", confirm)
        self.assertEqual(status, 303)
        version = parse_qs(urlsplit(published).query)["version"]
        with session(self.temp.settings.db_path) as db:
            profile = latest_profile(db, self.workspace)
            del profile["constraints"]["supported_methods"]
            save_profile(db, self.workspace, profile)

        status, location, _ = self.request("/actions/confirm", confirm)
        self.assertEqual(status, 303)
        retried = parse_qs(urlsplit(location).query)
        self.assertEqual(retried["version"], version)
        self.assertIn("已打开原版本", retried["msg"][0])
        with session(self.temp.settings.db_path) as db:
            self.assertEqual(len(list_schedule_history(db, self.workspace)), 2)
            self.assertEqual(db.execute("SELECT count(*) FROM decisions").fetchone()[0], 1)

    def test_refuses_a_day_without_a_visible_window(self):
        first = date(2027, 1, 1)
        with session(self.temp.settings.db_path) as db:
            catalog = latest_catalog(db, self.workspace)
            target, day = next((target, first + timedelta(days=n))
                               for target, entry in catalog_target_coverage(catalog).items()
                               for n in range(365) if first + timedelta(days=n) not in entry["dates"])
            original = list_proposals(db, self.workspace, catalog["id"])
        filters = {"workspace": self.workspace, "catalog": catalog["id"], "target": target, "day": day.isoformat()}
        fields = {"workspace": self.workspace, "catalog": catalog["id"], "mode": "day", "csrf": self.csrf_at("/")}
        for value, message in (
            ("2027-01-16", "规划请求格式不正确，请从年度目录重新选择"),
            (f":{target}", "请选择要规划的 UTC 日期"),
            ("2027-01-16:", "请选择要规划的目标"),
            (f"2027-02-30:{target}", "规划请求格式不正确，请从年度目录重新选择"),
        ):
            with self.subTest(plan=value):
                status, location, _ = self.request("/actions/generate_day_proposals", {**fields, "plan": value})
                self.assertEqual(status, 303)
                result = parse_qs(urlsplit(location).query)
                self.assertEqual(result["msg"], [message])
                self.assertEqual(result["msg_level"], ["error"])
                self.assertIn(message, self.request(location)[2])
        status, _, page = self.request("/?" + urlencode(filters))
        self.assertEqual(status, 200)
        self.assertIn("所选日期没有可见窗口", page)
        self.assertFalse(any(button.attrs.get("value") == f"{day}:{target}" for button in _Doc(page).tags("button")))
        status, location, _ = self.request("/actions/generate_day_proposals", {**filters, "csrf": self.csrf_at("/")})
        self.assertEqual(status, 303)
        self.assertEqual(parse_qs(urlsplit(location).query)["msg_level"], ["error"])
        with session(self.temp.settings.db_path) as db:
            self.assertEqual(list_proposals(db, self.workspace, catalog["id"]), original)

    def test_refuses_to_generate_with_a_target_revision_changed_in_the_same_second(self):
        target_id = synthetic_target(2)["id"]
        with session(self.temp.settings.db_path) as db:
            catalog = latest_catalog(db, self.workspace)
            target = get_target(db, target_id)
            original = list_proposals(db, self.workspace, catalog["id"])
            with patch("beamplanner.storage.utcnow_iso", return_value=catalog["generated_at"]):
                upsert_target(db, {**target, "orbit_version": "next-orbit"})
        fields = {"workspace": self.workspace, "catalog": catalog["id"], "target": target_id,
                  "day": "2027-01-16", "csrf": self.csrf_at("/")}
        status, location, _ = self.request("/actions/generate_day_proposals", fields)
        self.assertEqual(status, 303)
        self.assertIn("目标档案已变更", parse_qs(urlsplit(location).query)["msg"][0])
        with session(self.temp.settings.db_path) as db:
            self.assertEqual(list_proposals(db, self.workspace, catalog["id"]), original)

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

    def test_edit_rejects_invalid_stored_methods_before_reassessment(self):
        with session(self.temp.settings.db_path) as db:
            profile = latest_profile(db, self.workspace)
            profile["constraints"]["supported_methods"] = 42
            db.execute("UPDATE equipment_profiles SET payload=? WHERE workspace_id=?",
                       (json.dumps(profile), self.workspace))
        self.assertEqual(self.request("/?tab=equipment")[0], 200)
        page = self.request("/?tab=equipment&edit=1")[2]
        editor = next(f for f in _Doc(page).tags("form") if f.attrs.get("action") == "/actions/update_equipment")
        values = {n.attrs["name"]: n.attrs.get("value", "") for n in editor.walk() if n.tag == "input"}
        for submitted in (values, {**values, "frequency_ghz": "10"}):
            with patch("app.equipment_edit.prepare_workspace_reassessment") as reassess:
                status, _, page = self.request("/actions/update_equipment", submitted)
                reassess.assert_not_called()
            self.assertEqual(status, 422)
            self.assertIn("supported_methods", page)
        with session(self.temp.settings.db_path) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM equipment_profiles WHERE workspace_id=?",
                                        (self.workspace,)).fetchone()[0], 1)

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
        status, opened_day, _ = self.request("/actions/confirm", {**fields, "preview_id": preview_id,
                                                        "idempotency_key": "unnamed-test"})
        self.assertEqual(status, 303)
        with session(self.temp.settings.db_path) as db:
            version = latest_schedule(db, self.workspace)
            item = next(item for item in version["items"] if item.get("proposal_id") == candidate["id"])
            self.assertEqual((item["label"], item["setup_seconds"], item["setup_scope"]),
                             ("未命名任务", candidate["setup_seconds"], candidate["setup_scope"]))
        agenda_day = parse_qs(urlsplit(opened_day).query)["agenda_day"][0]
        self.assertEqual(agenda_day, candidate["start_utc"][:10])
        for path in (opened_day, f"/api/operations/schedule?workspace={self.workspace}&agenda_day={agenda_day}"):
            status, _, html = self.request(path)
            self.assertEqual(status, 200)
            self.assertIn("未命名任务", html)
            self.assertIn("<td class=\"op-agenda-kind\">观测</td>", html)
            self.assertNotIn(target_id, html)

        with session(self.temp.settings.db_path) as db:
            del item["setup_scope"]
            db.execute("UPDATE schedule_versions SET items=? WHERE id=?", (json.dumps(version["items"]), version["id"]))
        for path in ("/?tab=schedule", "/api/operations/schedule?workspace=" + self.workspace):
            status, _, body = self.request(path)
            self.assertEqual(status, 422)
            self.assertIn(version["id"], body)
            self.assertIn("setup_scope", body)

    def test_catalog_summary_failure_is_rejected_without_rebuild_form(self):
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
        self.assertEqual([node for node in _Doc(page).tags("form") if node.attrs["action"] == "/actions/survey"], [])

        status, location, _ = self.request("/actions/survey", fields)
        self.assertEqual(status, 303)
        self.assertEqual(self.request(location)[0], 200)
        with session(self.temp.settings.db_path) as db:
            newest = latest_catalog(db, self.workspace)
            self.assertEqual(newest["parent_id"], revision["id"])
            self.assertEqual(newest["coverage"]["diff_counts"], {"added": 0, "removed": 0, "changed": 0})

    def test_legacy_catalog_is_rejected_and_excluded_from_survey_parent(self):
        with session(self.temp.settings.db_path) as db:
            previous = latest_catalog(db, self.workspace)
        fields = {"workspace": self.workspace, "csrf": self.csrf_at("/")}
        self.assertEqual(self.request("/actions/survey", fields)[0], 303)
        with session(self.temp.settings.db_path) as db:
            revision = latest_catalog(db, self.workspace)
        query = urlencode({"workspace": self.workspace, "catalog": revision["id"]})
        page_url = "/?tab=catalog&" + query
        fragment_url = "/api/catalog/results?" + query
        missing_flag = {**revision["coverage"]}
        del missing_flag["full_windows"]
        missing_revisions = {**revision["coverage"]}
        del missing_revisions["target_revisions"]
        for coverage in ({**revision["coverage"], "full_windows": False}, {**revision["coverage"], "full_windows": 1},
                         missing_flag, missing_revisions):
            with self.subTest(coverage_keys=tuple(coverage), full_windows=coverage.get("full_windows")):
                with session(self.temp.settings.db_path) as db:
                    db.execute("UPDATE catalog_versions SET coverage=? WHERE id=?",
                               (json.dumps(coverage), revision["id"]))
                for url in (page_url, fragment_url):
                    status, _, page = self.request(url)
                    self.assertEqual(status, 422)
                    self.assertIn(revision["id"], page)
                    self.assertIn("该目录为旧格式，请重新生成年度目录", page)
        status, _, page = self.request("/")
        self.assertEqual(status, 422)
        self.assertEqual([node for node in _Doc(page).tags("form") if node.attrs["action"] == "/actions/survey"], [])

        history_url = "/?" + urlencode({"tab": "catalog", "workspace": self.workspace, "catalog": previous["id"]})
        status, _, history = self.request(history_url)
        self.assertEqual(status, 200)
        generate = next(node for node in _Doc(history).tags("form") if node.attrs["action"] == "/actions/survey")
        submitted = {node.attrs["name"]: node.attrs["value"] for node in generate.walk() if node.tag == "input"}
        self.assertEqual(submitted, fields)
        status, location, _ = self.request(generate.attrs["action"], submitted)
        self.assertEqual(status, 303)
        self.assertEqual(self.request(location)[0], 200)
        with session(self.temp.settings.db_path) as db:
            self.assertIsNone(latest_catalog(db, self.workspace)["parent_id"])

    def test_catalog_accepts_empty_opportunities_and_reports_damaged_rows(self):
        fields = {"workspace": self.workspace, "csrf": self.csrf_at("/")}
        with session(self.temp.settings.db_path) as db:
            catalog = latest_catalog(db, self.workspace)
            db.execute("UPDATE catalog_versions SET opportunities='[]', opportunity_count=0, n_visible=0 WHERE id=?",
                       (catalog["id"],))
        query = urlencode({"workspace": self.workspace, "catalog": catalog["id"]})
        url = "/api/catalog/results?" + query
        self.assertEqual(self.request("/?tab=catalog&" + query)[0], 200)
        self.assertEqual(self.request(url)[0], 200)
        for opportunities, message in (("[", "包含无效 JSON"), ("{}", "需要 JSON 列表")):
            with self.subTest(opportunities=opportunities):
                with session(self.temp.settings.db_path) as db:
                    db.execute("UPDATE catalog_versions SET opportunities=? WHERE id=?",
                               (opportunities, catalog["id"]))
                status, _, body = self.request(url)
                self.assertEqual(status, 422)
                self.assertIn(f"目录 {catalog['id']} 的 opportunities {message}", body)
        for bad_field, value, message in (("target_revisions", [], "需要对象"), ("failures", {}, "需要对象列表")):
            with self.subTest(bad_field=bad_field):
                coverage = {**catalog["coverage"], "full_windows": False, bad_field: value}
                with session(self.temp.settings.db_path) as db:
                    db.execute("UPDATE catalog_versions SET coverage=?, opportunities='[]' WHERE id=?",
                               (json.dumps(coverage), catalog["id"]))
                status, _, body = self.request(url)
                self.assertEqual(status, 422)
                self.assertIn(f"coverage.{bad_field} {message}", body)
        with session(self.temp.settings.db_path) as db:
            coverage = {**catalog["coverage"], "full_windows": False}
            db.execute("UPDATE catalog_versions SET coverage=?, opportunities='[' WHERE id=?",
                       (json.dumps(coverage), catalog["id"]))
        status, _, body = self.request(url)
        self.assertEqual(status, 422)
        self.assertIn("opportunities 包含无效 JSON", body)
        status, location, _ = self.request("/actions/survey", fields)
        self.assertEqual(status, 303)
        self.assertIn("opportunities 包含无效 JSON", parse_qs(urlsplit(location).query)["msg"][0])
        with session(self.temp.settings.db_path) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM catalog_versions").fetchone()[0], 1)

    def test_past_first_equipment_use_blocks_preview_and_confirmation_before_window_end(self):
        fields = {"workspace": self.workspace, "csrf": self.csrf_at("/")}
        cases = (
            ("tgt-2027-xa1", "2027-03-12T17:52:00Z", "2027-03-12 17:52:00"),
            ("tgt-2027-qb2", "2027-04-02T20:00:00Z", "2027-04-02 20:00:00"),
        )
        for target_id, instant, expected_cutoff in cases:
            with self.subTest(target=target_id):
                candidate = self._event_candidate(target_id)
                preview_fields = {**fields, "proposal_id": candidate["id"]}
                cutoff = parse_iso(instant)
                with patch("app.server.utcnow", return_value=cutoff - timedelta(minutes=1)):
                    status, preview_url, _ = self.request("/actions/preview", preview_fields)
                self.assertEqual(status, 303)
                preview_id = parse_qs(urlsplit(preview_url).query)["preview"][0]
                confirm_fields = {**fields, "preview_id": preview_id, "idempotency_key": "confirm-" + preview_id}
                overdue = cutoff + timedelta(microseconds=1)
                self.assertLess(overdue, parse_iso(candidate["start_utc"]))
                with patch("app.server.utcnow", return_value=overdue):
                    _, _, preview_page = self.request(preview_url)
                    self.assertIn(expected_cutoff, preview_page)
                    self.assertIn("超过发布截止（首次设备占用）", preview_page)
                    self.assertIn("disabled", _Doc(preview_page).by_class("op-confirm")[0].walk()[-1].attrs)
                    status, rejected, _ = self.request("/actions/confirm", confirm_fields)
                    self.assertEqual(status, 303)
                    self.assertIn("超过发布截止（首次设备占用）", parse_qs(urlsplit(rejected).query)["msg"][0])
                    status, rejected, _ = self.request("/actions/preview", preview_fields)
                    self.assertEqual(status, 303)
                    self.assertIn("超过发布截止（首次设备占用）", parse_qs(urlsplit(rejected).query)["msg"][0])
                    proposal_page = self.request(rejected)[2]
                    button = next(n for n in _Doc(proposal_page).by_class("op-decision")[0].walk() if n.tag == "button")
                    self.assertIn("disabled", button.attrs)
                with patch("app.server.utcnow", return_value=parse_iso(candidate["expires_at"])):
                    _, rejected, _ = self.request("/actions/confirm", confirm_fields)
                    self.assertIn("观测窗口已结束", parse_qs(urlsplit(rejected).query)["msg"][0])
                    _, rejected, _ = self.request("/actions/preview", preview_fields)
                    self.assertIn("观测窗口已结束", parse_qs(urlsplit(rejected).query)["msg"][0])
                with session(self.temp.settings.db_path) as db:
                    self.assertEqual(len(list_schedule_history(db, self.workspace)), 1)
                    self.assertEqual(get_preview(db, self.workspace, preview_id)["status"], "ready")
        with session(self.temp.settings.db_path) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM previews").fetchone()[0], len(cases))
            self.assertEqual(db.execute("SELECT COUNT(*) FROM decisions").fetchone()[0], 0)

    def test_confirmation_at_first_use_and_retry_after_the_window_return_one_version(self):
        candidate = self._event_candidate("tgt-2027-xa1")
        fields = {"workspace": self.workspace, "csrf": self.csrf_at("/")}
        cutoff = parse_iso("2027-03-12T17:52:00Z")
        with patch("app.server.utcnow", return_value=cutoff - timedelta(seconds=1)):
            status, preview_url, _ = self.request("/actions/preview", {**fields, "proposal_id": candidate["id"]})
        self.assertEqual(status, 303)
        preview_id = parse_qs(urlsplit(preview_url).query)["preview"][0]
        confirm_fields = {**fields, "preview_id": preview_id, "idempotency_key": "confirm-" + preview_id}
        with patch("app.server.utcnow", return_value=cutoff):
            self.assertNotIn("disabled", _Doc(self.request(preview_url)[2]).by_class("op-confirm")[0].walk()[-1].attrs)
            status, published, _ = self.request("/actions/confirm", confirm_fields)
        self.assertEqual(status, 303)
        self.assertIn("日程已发布", parse_qs(urlsplit(published).query)["msg"][0])
        with session(self.temp.settings.db_path) as db:
            version = latest_schedule(db, self.workspace)
        self.assertEqual(parse_qs(urlsplit(published).query)["version"], [version["id"]])

        second = self._event_candidate("tgt-2027-qb2")
        with patch("app.server.utcnow", return_value=parse_iso("2027-04-02T19:59:00Z")):
            _, second_preview, _ = self.request("/actions/preview", {**fields, "proposal_id": second["id"]})
            second_id = parse_qs(urlsplit(second_preview).query)["preview"][0]
            _, second_publication, _ = self.request("/actions/confirm", {**fields, "preview_id": second_id,
                                                                       "idempotency_key": "confirm-" + second_id})
        second_version = parse_qs(urlsplit(second_publication).query)["version"][0]
        self.assertNotEqual(second_version, version["id"])
        with patch("app.server.utcnow", return_value=parse_iso("2027-04-03T00:00:00Z")):
            status, repeated, _ = self.request("/actions/confirm", confirm_fields)
        self.assertEqual(status, 303)
        query = parse_qs(urlsplit(repeated).query)
        self.assertEqual("该确认已发布，已打开原版本。", query["msg"][0])
        self.assertEqual(query["version"], [version["id"]])
        self.assertIn(f'data-version="{version["id"]}"', self.request(repeated)[2])
        with session(self.temp.settings.db_path) as db:
            self.assertEqual(latest_schedule(db, self.workspace)["id"], second_version)
            self.assertEqual(len(list_schedule_history(db, self.workspace)), 3)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM decisions").fetchone()[0], 2)

    def test_preview_lifetime_is_independent_from_the_window_and_allows_a_fresh_preview(self):
        fixture = load_fixture_events(self.temp.settings.fixture_dir / "events.json")[0]
        with session(self.temp.settings.db_path) as db:
            profile = latest_profile(db, self.workspace)
            event = ingest_event(db, workspace_id=self.workspace, profile=profile,
                                 event={**fixture, "key": "preview-time", "event_type": "orbit_update", "event_version": 2})
            proposal = next(p for p in list_proposals(db, self.workspace, event_id=event["event_id"]) if p["duration_s"] == 300)
            notification = next(n for n in list_notifications(db, self.workspace) if n["event_id"] == event["event_id"])
        self.assertIn("窗口截止 2027-03-12T22:00:00+00:00", notification["body"])
        fields = {"workspace": self.workspace, "csrf": self.csrf_at("/")}
        preview_fields = {**fields, "proposal_id": proposal["id"]}
        created_at = parse_iso("2027-03-12T17:30:00.234567Z")
        with patch("app.server.utcnow", return_value=created_at):
            status, preview_url, _ = self.request("/actions/preview", preview_fields)
        self.assertEqual(status, 303)
        preview_id = parse_qs(urlsplit(preview_url).query)["preview"][0]
        expires = created_at + timedelta(minutes=10)
        with patch("app.server.utcnow", return_value=expires):
            self.assertNotIn("disabled", _Doc(self.request(preview_url)[2]).by_class("op-confirm")[0].walk()[-1].attrs)
        now = expires + timedelta(microseconds=1)
        with patch("app.server.utcnow", return_value=now):
            page = self.request(preview_url)[2]
            self.assertIn("17:40:00.234567", page)
            self.assertIn("预览已过期，请重新生成预览", page)
            self.assertIn("disabled", _Doc(page).by_class("op-confirm")[0].walk()[-1].attrs)
            _, rejected, _ = self.request("/actions/confirm", {**fields, "preview_id": preview_id, "idempotency_key": "expired"})
            self.assertIn("预览已过期", parse_qs(urlsplit(rejected).query)["msg"][0])
            _, fresh_preview, _ = self.request("/actions/preview", preview_fields)
            fresh_id = parse_qs(urlsplit(fresh_preview).query)["preview"][0]
            self.assertNotIn("disabled", _Doc(self.request(fresh_preview)[2]).by_class("op-confirm")[0].walk()[-1].attrs)
        self.assertNotEqual(fresh_id, preview_id)
        with session(self.temp.settings.db_path) as db:
            self.assertEqual(get_preview(db, self.workspace, preview_id)["expires_at"], expires.isoformat())
            self.assertEqual(get_preview(db, self.workspace, fresh_id)["expires_at"], (now + timedelta(minutes=10)).isoformat())
            self.assertEqual(len(list_schedule_history(db, self.workspace)), 1)
            self.assertIn(notification, list_notifications(db, self.workspace))

    def test_repeated_arrangement_reuses_one_version_across_two_previews(self):
        candidate = self._event_candidate("tgt-2027-xa1")
        fields = {"workspace": self.workspace, "csrf": self.csrf_at("/")}
        proposal_fields = {**fields, "proposal_id": candidate["id"]}
        urls = []
        for _ in range(2):
            status, location, _ = self.request("/actions/preview", proposal_fields)
            self.assertEqual(status, 303)
            urls.append(location)
        preview_ids = [parse_qs(urlsplit(url).query)["preview"][0] for url in urls]
        self.assertEqual(len(set(preview_ids)), 2)
        forms = [{**fields, "preview_id": key, "idempotency_key": "confirm-" + key} for key in preview_ids]
        start = threading.Barrier(2)

        def submit(form):
            start.wait(timeout=5)
            return self.request("/actions/confirm", form)

        with ThreadPoolExecutor(max_workers=2) as executor:
            replies = list(executor.map(submit, forms))
        self.assertEqual([status for status, _, _ in replies], [303, 303])
        results = [parse_qs(urlsplit(url).query) for _, url, _ in replies]
        winner = next(result for result in results if "日程已发布" in result["msg"][0])
        duplicate = next(result for result in results if "方案已在当前日程中" in result["msg"][0])
        version = winner["version"][0]
        self.assertEqual(duplicate["version"], [version])

        with patch("app.server.utcnow", return_value=parse_iso("2027-03-13T00:00:00Z")):
            status, replay, _ = self.request("/actions/preview", proposal_fields)
            detail = _Doc(self.request("/?" + urlencode({"tab": "proposal", "proposal": candidate["id"]}))[2])
        self.assertEqual(status, 303)
        result = parse_qs(urlsplit(replay).query)
        self.assertEqual(result["version"], [version])
        self.assertNotIn("preview", result)
        self.assertIn("方案已在当前日程中", result["msg"][0])
        decision = detail.by_class("op-decision")[0]
        self.assertIn("方案已在当前日程中", decision.deep_text())
        self.assertIn("disabled", next(n for n in decision.walk() if n.tag == "button").attrs)
        agenda = detail.by_class("op-agenda-disclosure")[0]
        self.assertIn("2027-03-12 UTC", agenda.deep_text())
        self.assertEqual(agenda.deep_text().count("本方案"), 1)
        self.assertFalse(any(n.tag == "a" for n in agenda.walk()))

        with session(self.temp.settings.db_path) as db:
            current = latest_schedule(db, self.workspace)
            self.assertEqual(current["id"], version)
            self.assertEqual(sum(item.get("proposal_id") == candidate["id"] for item in current["items"]), 1)
            self.assertEqual(len(list_schedule_history(db, self.workspace)), 2)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM decisions").fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM previews").fetchone()[0], 2)
            states = [get_preview(db, self.workspace, key)["status"] for key in preview_ids]
        self.assertCountEqual(states, [CONFIRMED, READY])
        old_preview = _Doc(self.request(urls[states.index(READY)])[2])
        self.assertIn("方案已在当前日程中", old_preview.by_id("sec-preview")[0].deep_text())
        self.assertIn("disabled", old_preview.by_class("op-confirm")[0].walk()[-1].attrs)
        reject = next(n for n in old_preview.tags("form") if n.attrs.get("action") == "/actions/reject")
        self.assertIn("disabled", next(n for n in reject.walk() if n.tag == "button").attrs)
        status, replay, _ = self.request("/actions/reject", {**fields, "preview_id": preview_ids[states.index(READY)]})
        self.assertEqual(status, 303)
        result = parse_qs(urlsplit(replay).query)
        self.assertEqual(result["version"], [version])
        self.assertIn("方案已在当前日程中", result["msg"][0])

        original = forms[states.index(CONFIRMED)]
        different = self._event_candidate("tgt-2027-qb2")
        _, location, _ = self.request("/actions/preview", {**fields, "proposal_id": different["id"]})
        other_id = parse_qs(urlsplit(location).query)["preview"][0]
        _, rejected, _ = self.request("/actions/confirm", {**original, "preview_id": other_id})
        self.assertIn("确认标识已用于其他预览", parse_qs(urlsplit(rejected).query)["msg"][0])
        with session(self.temp.settings.db_path) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM decisions").fetchone()[0], 1)

    def test_preview_keeps_selected_event_and_historical_schedule_source(self):
        event_candidate = self._event_candidate("tgt-2027-qb2")
        self.assertEqual(event_candidate["feasibility_status"], NOMINAL)
        event_params = {"tab": "events", "event": event_candidate["event_id"]}
        events = _Doc(self.request("/?" + urlencode(event_params))[2])
        self.assertIn("需按假设条件观测", events.by_id("sec-selected")[0].deep_text())

        def link_to(doc, key, label=None):
            return next(a.attrs["href"] for a in doc.tags("a")
                        if key in a.attrs["href"] and (label is None or a.text().strip() == label))

        def form_fields(doc, action):
            form = next(f for f in doc.tags("form") if f.attrs.get("action") == "/actions/" + action)
            return {n.attrs["name"]: n.attrs.get("value", "") for n in form.walk() if n.tag == "input"}

        def assert_return(doc, label, expected):
            close = link_to(doc, "tab=", label)
            query = parse_qs(urlsplit(close).query)
            self.assertEqual({key: query[key][0] for key in expected}, expected)
            self.assertEqual(self.request(close)[0], 200)

        def open_review(href, label, expected):
            detail = _Doc(self.request(href)[2])
            self.assertIn("能力适配", detail.text())
            self.assertIn("预测质量与成本", detail.text())
            self.assertIn("需按假设条件观测", detail.text())
            self.assertNotIn("仅名义/假设下可能适配", detail.text())
            status, review_url, _ = self.request("/actions/preview", form_fields(detail, "preview"))
            self.assertEqual(status, 303)
            review = _Doc(self.request(review_url)[2])
            assert_return(review, label, expected)
            return review

        with session(self.temp.settings.db_path) as db:
            initial_schedule = latest_schedule(db, self.workspace)
        event_detail = link_to(events, "proposal=" + event_candidate["id"])
        event_review = open_review(event_detail, "返回巡天事件", event_params)
        _, rejected, _ = self.request("/actions/reject", form_fields(event_review, "reject"))
        assert_return(_Doc(self.request(rejected)[2]), "返回巡天事件", event_params)
        event_review = open_review(event_detail, "返回巡天事件", event_params)
        _, published, _ = self.request("/actions/confirm", form_fields(event_review, "confirm"))
        published_params = parse_qs(urlsplit(published).query)
        self.assertEqual(published_params["from_event"], [event_candidate["event_id"]])
        assert_return(_Doc(self.request(published)[2]), "返回巡天事件", event_params)
        history = {"tab": "schedule", "version": published_params["version"][0], "agenda_day": "2027-04-02",
                   "agenda_year": "2027", "agenda_layout": "matrix"}
        with session(self.temp.settings.db_path) as db:
            insert_schedule_version(db, {**initial_schedule, "id": "schedule-return-replacement",
                                        "base_version_id": history["version"], "idempotency_key": None,
                                        "created_at": PLANNING_FIXTURE_TIME.isoformat()})
        agenda = _Doc(self.request("/?" + urlencode(history))[2])
        historical_detail = link_to(agenda, "proposal=" + event_candidate["id"])
        schedule_review = open_review(historical_detail, "返回设备日程", history)
        _, rejected, _ = self.request("/actions/reject", form_fields(schedule_review, "reject"))
        assert_return(_Doc(self.request(rejected)[2]), "返回设备日程", history)
        schedule_review = open_review(historical_detail, "返回设备日程", history)
        _, published, _ = self.request("/actions/confirm", form_fields(schedule_review, "confirm"))
        assert_return(_Doc(self.request(published)[2]), "返回设备日程", history)

    def test_preview_feedback_distinguishes_scheduled_work_lock_and_outage(self):
        fields = {"workspace": self.workspace, "csrf": self.csrf_at("/")}
        accepted = self._event_candidate("tgt-2027-xa1")
        alternate = self._event_candidate("tgt-2027-xa1", duration_s=900)
        self.assertNotEqual(accepted["id"], alternate["id"])
        _, location, _ = self.request("/actions/preview", {**fields, "proposal_id": accepted["id"]})
        accepted_preview = parse_qs(urlsplit(location).query)["preview"][0]
        _, published, _ = self.request("/actions/confirm", {**fields, "preview_id": accepted_preview,
                                                           "idempotency_key": "confirm-" + accepted_preview})
        published_id = parse_qs(urlsplit(published).query)["version"][0]

        candidates = [(alternate, "与计划项“2027 XA1”资源重叠", "resource_overlap")]
        source = load_fixture_events(self.temp.settings.fixture_dir / "events.json")[0]
        with session(self.temp.settings.db_path) as db:
            profile = latest_profile(db, self.workspace)
            for key, first, last, message in (
                ("locked", "2027-01-15T09:30:00Z", "2027-01-15T11:00:00Z", "与锁定预约“既有合作观测（锁定）”冲突"),
                ("outage", "2027-02-01T08:30:00Z", "2027-02-01T09:30:00Z", "与停机“设备维护（停机）”冲突"),
            ):
                event = {**source, "key": "s1-" + key,
                         "target": {**source["target"], "id": "target-" + key, "canonical_id": key, "name": key}}
                record = self._ingest_schedule_case(db, profile, event, first, last)
                plan = next(p for p in list_proposals(db, self.workspace, event_id=record["event_id"]) if p["duration_s"] == 300)
                candidates.append((plan, message, "unschedulable"))
        for plan, message, code in candidates:
            with self.subTest(message=message):
                status, location, _ = self.request("/actions/preview", {**fields, "proposal_id": plan["id"]})
                self.assertEqual(status, 303)
                query = parse_qs(urlsplit(location).query)
                self.assertIn(message, query["msg"][0])
                with session(self.temp.settings.db_path) as db:
                    preview = get_preview(db, self.workspace, query["preview"][0])
                    self.assertEqual(preview["status"], BLOCKED)
                    self.assertIn(code, {violation["code"] for violation in preview["validation"]["violations"]})
                    self.assertEqual(latest_schedule(db, self.workspace)["id"], published_id)

    def test_preparation_only_conflict_blocks_preview_and_rechecks_on_confirm(self):
        source = next(e for e in load_fixture_events(self.temp.settings.fixture_dir / "events.json")
                      if e["key"] == "evt-2027-qb2-short-arc")
        fields = {"workspace": self.workspace, "csrf": self.csrf_at("/")}
        examples = (
            ("reservation", "2027-01-15T12:55:00+00:00", "2027-01-15T13:03:00+00:00", "锁定预约"),
            ("outage", "2027-02-01T09:55:00+00:00", "2027-02-01T10:03:00+00:00", "停机"),
            ("boundary", "2027-01-15T13:00:00+00:00", "2027-01-15T13:08:00+00:00", None),
        )
        for key, starts, integration, conflict in examples:
            with self.subTest(key=key):
                with session(self.temp.settings.db_path) as db:
                    profile = latest_profile(db, self.workspace)
                    base_id = latest_schedule(db, self.workspace)["id"]
                    event = {**source, "key": "s5-" + key,
                             "target": {**source["target"], "id": "s5-" + key, "canonical_id": "s5-" + key, "name": key}}
                    end = (parse_iso(starts) + timedelta(hours=1)).isoformat()
                    entry = self._ingest_schedule_case(db, profile, event, starts, end)
                    proposal = next(p for p in list_proposals(db, self.workspace, event_id=entry["event_id"])
                                    if p["duration_s"] == 300)
                self.assertEqual(proposal["setup_scope"], "window")
                self.assertEqual(proposal["start_utc"], integration)
                status, location, _ = self.request("/actions/preview", {**fields, "proposal_id": proposal["id"]})
                self.assertEqual(status, 303)
                result = parse_qs(urlsplit(location).query)
                preview_id = result["preview"][0]
                page = _Doc(self.request(location)[2])
                self.assertEqual("disabled" in page.by_class("op-confirm")[0].walk()[-1].attrs, bool(conflict))
                if conflict:
                    self.assertIn("准备时段与" + conflict, page.by_id("sec-preview")[0].deep_text())
                with session(self.temp.settings.db_path) as db:
                    preview = get_preview(db, self.workspace, preview_id)
                    self.assertEqual(preview["status"], BLOCKED if conflict else READY)
                    if conflict:
                        self.assertIn("准备时段与" + conflict, result["msg"][0])
                        self.assertEqual(preview["diff"]["added"], [])
                        self.assertEqual(preview["diff"]["removed"], [])
                        # A ready preview saved with the previous integration-only rule.
                        item = {"id": "cand-" + proposal["id"], "kind": "proposal", "label": key, "locked": False,
                                "proposal_id": proposal["id"], **{k: proposal[k] for k in
                                    ("start_utc", "end_utc", "setup_scope", "setup_seconds")}}
                        preview_id = "legacy-" + preview_id
                        insert_preview(db, {**preview, "id": preview_id, "status": READY,
                                            "validation": {"ok": True, "validator": "independent_schedule_validator_v0.3"},
                                            "diff": {**preview["diff"], "added": [item], "unschedulable": []}})
                if conflict:
                    legacy_page = _Doc(self.request("/?tab=schedule&" + urlencode({"preview": preview_id}))[2])
                    self.assertIn("准备时段与" + conflict, legacy_page.by_id("sec-preview")[0].deep_text())
                    self.assertIn("disabled", legacy_page.by_class("op-confirm")[0].walk()[-1].attrs)
                status, redirect, _ = self.request("/actions/confirm", {**fields, "preview_id": preview_id,
                                                                      "idempotency_key": "confirm-" + preview_id})
                self.assertEqual(status, 303)
                result = parse_qs(urlsplit(redirect).query)
                with session(self.temp.settings.db_path) as db:
                    current = latest_schedule(db, self.workspace)
                    if conflict:
                        self.assertIn("最终计划未通过独立校验：准备时段与" + conflict, result["msg"][0])
                        self.assertEqual(current["id"], base_id)
                        self.assertEqual(db.execute("SELECT COUNT(*) FROM decisions").fetchone()[0], 0)
                    else:
                        self.assertEqual(result["version"], [current["id"]])
                        self.assertNotEqual(current["id"], base_id)

    def _removal_review_fixture(self):
        with session(self.temp.settings.db_path) as db:
            profile = latest_profile(db, self.workspace)
            base = latest_schedule(db, self.workspace)
            source = next(e for e in load_fixture_events(self.temp.settings.fixture_dir / "events.json")
                          if e["key"] == "evt-2027-qb2-short-arc")
            event = {**source, "key": "s2-replacement"}
            entry = self._ingest_schedule_case(db, profile, event, "2027-04-03T23:55:00Z", "2027-04-04T01:00:00Z")
            candidate = next(p for p in list_proposals(db, self.workspace, event_id=entry["event_id"])
                             if p["duration_s"] == 300)
            tasks = [
                {"id": key, "kind": "task", "label": "合作观测 <A>", "locked": False,
                 "start_utc": start, "end_utc": end}
                for key, start, end in (
                    ("cross-midnight", "2027-04-03T23:59:00.250000Z", "2027-04-04T00:04:00Z"),
                    ("same-day", "2027-04-04T00:05:00Z", "2027-04-04T00:06:00Z"),
                    ("other-slot", "2027-04-04T01:00:00Z", "2027-04-04T01:05:00Z"),
                )
            ]
            items = base["items"] + tasks
            validation = validate_items(items, profile)
            self.assertTrue(validation["ok"], validation)
            review_base = {**base, "id": "s2-base", "base_version_id": base["id"],
                           "items": items, "validation": validation}
            insert_schedule_version(db, review_base)
        return candidate, review_base

    def test_preview_shows_exact_removal_intervals_and_publishes_only_those_removals(self):
        candidate, base = self._removal_review_fixture()
        fields = {"workspace": self.workspace, "csrf": self.csrf_at("/")}
        status, preview_url, _ = self.request("/actions/preview", {**fields, "proposal_id": candidate["id"]})
        self.assertEqual(status, 303)
        preview_id = parse_qs(urlsplit(preview_url).query)["preview"][0]
        with session(self.temp.settings.db_path) as db:
            preview = get_preview(db, self.workspace, preview_id)
            self.assertEqual(preview["status"], READY)
            self.assertEqual(preview["base_version_id"], base["id"])
            self.assertCountEqual([row["item"]["id"] for row in preview["diff"]["removed"]],
                                  ["cross-midnight", "same-day"])
            self.assertEqual(latest_schedule(db, self.workspace)["items"], base["items"])
        page = _Doc(self.request(preview_url)[2])
        rows = page.by_class("op-diff")[0].children
        removals = [content for label, content in (row.children for row in rows) if label.text() == "拟移除"]
        self.assertEqual([row.text() for row in removals], ["合作观测 <A>"] * 2)
        self.assertCountEqual([[detail.text() for detail in row.children] for row in removals], [
            ["2027-04-03 23:59:00.250000–2027-04-04 00:04:00 UTC", "与候选方案冲突，确认后移除该可调整任务"],
            ["2027-04-04 00:05:00–00:06:00 UTC", "与候选方案冲突，确认后移除该可调整任务"],
        ])
        status, published, _ = self.request("/actions/confirm", {
            **fields, "preview_id": preview_id, "idempotency_key": "confirm-" + preview_id,
        })
        self.assertEqual(status, 303)
        with session(self.temp.settings.db_path) as db:
            current = latest_schedule(db, self.workspace)
            self.assertEqual(parse_qs(urlsplit(published).query)["version"], [current["id"]])
            self.assertEqual(current["base_version_id"], base["id"])
            self.assertCountEqual([item["id"] for item in current["items"]],
                                  [item["id"] for item in base["items"]
                                   if item["id"] not in {"cross-midnight", "same-day"}] + ["cand-" + candidate["id"]])

    def test_rejecting_removal_preview_preserves_published_schedule(self):
        candidate, base = self._removal_review_fixture()
        fields = {"workspace": self.workspace, "csrf": self.csrf_at("/")}
        proposal_fields = {**fields, "proposal_id": candidate["id"]}
        status, preview_url, _ = self.request("/actions/preview", proposal_fields)
        self.assertEqual(status, 303)
        preview_id = parse_qs(urlsplit(preview_url).query)["preview"][0]
        fields["preview_id"] = preview_id
        with session(self.temp.settings.db_path) as db:
            preview = get_preview(db, self.workspace, preview_id)
            self.assertEqual(preview["status"], READY)
            self.assertEqual(len(preview["diff"]["removed"]), 2)
            versions = list_schedule_history(db, self.workspace)
        pending = _Doc(self.request(preview_url)[2])
        reject_form = next(form for form in pending.tags("form") if form.attrs.get("action") == "/actions/reject")
        reject_button = next(node for node in reject_form.walk() if node.tag == "button")
        self.assertEqual(reject_button.deep_text(), "拒绝此次变更")
        self.assertNotIn("disabled", reject_button.attrs)
        confirmation = {**fields, "idempotency_key": "confirm-" + preview_id}
        self.enterContext(patch("app.server.utcnow", return_value=PLANNING_FIXTURE_TIME + timedelta(minutes=11)))
        status, expired_url, _ = self.request("/actions/confirm", confirmation)
        self.assertEqual(status, 303)
        self.assertIn("预览已过期", parse_qs(urlsplit(expired_url).query)["msg"][0])

        status, rejected_url, _ = self.request("/actions/reject", fields)
        self.assertEqual(status, 303)
        result = parse_qs(urlsplit(rejected_url).query)
        outcome = "已拒绝此次变更，未发布新的日程版本。"
        self.assertEqual(result["msg"], [outcome])
        self.assertEqual(result["tab"], ["proposal"])
        self.assertEqual(result["proposal"], [candidate["id"]])
        self.assertNotIn("preview", result)
        page = _Doc(self.request(rejected_url)[2])
        self.assertEqual([message.deep_text() for message in page.by_class("flash")], [outcome])
        self.assertFalse(page.by_id("schedule-view"))
        self.assertFalse(page.by_class("op-review-actions"))
        for previous_url in (preview_url, expired_url):
            status, _, original_html = self.request(previous_url)
            self.assertEqual(status, 200)
            original_page = _Doc(original_html)
            self.assertEqual(original_page.by_class("op-outcome")[0].deep_text(), outcome)
            self.assertEqual([message.deep_text() for message in original_page.by_class("flash")], [])

        self.assertEqual(self.request("/actions/reject", fields)[:2], (303, rejected_url))
        status, failure_url, _ = self.request("/actions/confirm", confirmation)
        self.assertEqual(status, 303)
        self.assertEqual(parse_qs(urlsplit(failure_url).query)["msg"], ["该预览已拒绝，无法发布。"])
        status, new_url, _ = self.request("/actions/preview", proposal_fields)
        self.assertEqual(status, 303)
        new_id = parse_qs(urlsplit(new_url).query)["preview"][0]
        self.assertNotEqual(new_id, preview_id)
        with session(self.temp.settings.db_path) as db:
            self.assertEqual(latest_schedule(db, self.workspace)["items"], base["items"])
            self.assertEqual(list_schedule_history(db, self.workspace), versions)
            self.assertEqual(get_preview(db, self.workspace, preview_id), {**preview, "status": REJECTED})
            self.assertEqual(get_preview(db, self.workspace, new_id)["status"], READY)
            decisions = db.execute("SELECT proposal_id, action, actor FROM decisions").fetchall()
            self.assertEqual([tuple(row) for row in decisions], [(candidate["id"], "rejected", self.temp.user["id"])])
            audit = db.execute("SELECT actor FROM audit_log WHERE entity_id=? AND action='user_rejected'", (preview_id,))
            self.assertEqual([row["actor"] for row in audit], [self.temp.user["id"]])

    def test_edit_uses_form_units_invalidates_open_preview_and_builds_new_catalogue(self):
        ok, _, home = self.request("/")
        self.assertEqual(ok, 200)
        self.assertEqual(_Doc(home).tags("h1")[0].deep_text(), "年度机会目录")
        with session(self.temp.settings.db_path) as db:
            original = latest_catalog(db, self.workspace)
            baseline = latest_schedule(db, self.workspace)
        fields = {"workspace": self.workspace, "csrf": self.csrf_at("/")}
        status, _, _ = self.request("/actions/generate_day_proposals", {
            **fields, "catalog": original["id"], "target": synthetic_target(2)["id"], "day": "2027-01-01",
        })
        self.assertEqual(status, 303)
        with session(self.temp.settings.db_path) as db:
            proposals = list_proposals(db, self.workspace, original["id"])
            self.assertTrue(any(p["duration_s"] > 300 for p in proposals))
            selected = next(p for p in proposals if p["ranking_mode"] == UTILITY)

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
        status, _, _ = self.request("/actions/generate_day_proposals", {
            **fields, "catalog": revised["id"], "target": synthetic_target(2)["id"], "day": "2027-01-16",
        })
        self.assertEqual(status, 303)
        with session(self.temp.settings.db_path) as db:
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
    def test_reconcile_event_proposals_through_post_form(self):
        with session(self.temp.settings.db_path) as db:
            profile = latest_profile(db, self.workspace)
            event = build_event_from_target(
                synthetic_target(2),
                "2027-01-28T00:00:00+00:00",
                "2027-01-31T00:00:00+00:00",
                coarse_step_s=3600,
                refine_step_s=60,
                source="jpl_cad+sbdb",
                license_text="JPL SSD API 使用政策",
                data_nature="jpl_cad+sbdb",
                is_synthetic=False,
            )
            event["search"]["cad_anchor"] = {
                "tdb_jd": 0.0,
                "utc": "2027-01-29T21:00:00+00:00",
                "distance_au": 0.2,
            }
            event["search"]["cad_search"] = {"first_days": 14, "max_days": 14}
            event["source_refs"] = {"cad_sha256": "http-cad", "sbdb_sha256": "http-sbdb"}
            result = ingest_event(
                db, workspace_id=self.workspace, profile=profile, event=event,
                backfill=True, actor="ui/test",
            )
            db.commit()
        self.assertGreater(result["proposals"], 0)
        status, _, _ = self.request("/actions/reconcile_event_proposals", {
            "workspace": self.workspace,
            "event": result["event_id"],
            "csrf": self.csrf_at("/"),
        })
        self.assertEqual(status, 303)
        with session(self.temp.settings.db_path) as db:
            proposals = list_proposals(db, self.workspace, event_id=result["event_id"])
            self.assertTrue(any(item["status"] == "active" for item in proposals))

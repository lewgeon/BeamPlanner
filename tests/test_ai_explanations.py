"""科学解释：事实包、缓存键、存储读取、页面状态与生成入口。"""

from __future__ import annotations

import http.client
import json
import unittest
import urllib.error
from dataclasses import replace
from pathlib import Path
from unittest import mock
from urllib.parse import unquote

from tests.support import TempV2

from app.server import BeamHandler
from app.ui.pages.proposal import _target_refresh_link, render
from beamplanner import __version__, ai
from beamplanner.proposals import target_input_fingerprint
from beamplanner.auth import create_session
from beamplanner_status import PROFILE_CHANGED
from beamplanner.storage import (
    EXPLANATION_FAILED,
    EXPLANATION_READY,
    StoredRecordError,
    explanation_for_key,
    get_proposal,
    get_target,
    insert_proposals,
    insert_snapshot,
    latest_explanation,
    list_proposals,
    save_explanation,
    session,
)

PROPOSAL = {
    "id": "prop-1",
    "target_id": "tgt-1",
    "method": "range_rate",
    "duration_s": 300,
    "setup_seconds": 60,
    "start_utc": "2027-01-01T00:00:00+00:00",
    "end_utc": "2027-01-01T00:05:00+00:00",
    "ranking_mode": "information_needed",
    "feasibility_status": "nominal",
    "expires_at": None,
    "g_nats": None,
    "g_status": "unknown",
    "g_dim": 2,
    "u_value": None,
    "components": {"snr_db": None, "g_reason": "轨道协方差或测量噪声不足"},
    "quality": {"status": "nominal", "snr_db": None, "min_snr_db": 15.0, "missing": ["缺少协方差"]},
    "cost": {"energy_kwh": 1.2, "money": 3.4},
    "assumptions": ["轨道协方差缺失时按未知处理"],
    "evidence": [{"kind": "synthetic_ephemeris", "note": "合成二体几何"}],
}

TARGET = {
    "id": "tgt-1",
    "name": "2027 XA",
    "object_type": "asteroid",
    "orbit_version": "orbit-3",
    "covariance_status": "unknown",
    "physical": {"diameter_km": 0.12, "albedo": 0.15},
}

OUTPUT = {
    "summary": "该方案观测 300 秒，可在已知条件下执行。",
    "fills": "",
    "uncertainties": "轨道协方差缺失，信息增益无法量化。",
    "tradeoffs": "延长积分时间会增加能耗。",
    "boundary": "只适用于当前设备配置。",
}


class _BrokenResponse:
    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self, amount):
        raise http.client.IncompleteRead(b"")


class _TruncatedBody:
    def read(self, amount=-1):
        raise http.client.IncompleteRead(b"partial")

    def close(self):
        return None


class _StaticBody:
    def __init__(self, content):
        self.content = content

    def read(self, amount=-1):
        return self.content

    def close(self):
        return None


class ModelLayerTests(unittest.TestCase):
    def test_facts_keep_unknown_values_and_skip_device_details(self):
        facts = ai.build_facts(PROPOSAL, TARGET, [])
        self.assertIsNone(facts["tool_results"]["information_gain_nats"])
        self.assertEqual(facts["tool_results"]["gain_status"], "unknown")
        self.assertEqual(facts["tool_results"]["missing_parameters"], ["缺少协方差"])
        self.assertIsNone(facts["tool_results"]["utility"])
        self.assertEqual(facts["tool_results"]["energy_kwh"], 1.2)
        self.assertEqual(facts["target"]["diameter_km"], 0.12)
        self.assertEqual(facts["evidence_notes"], ["合成二体几何"])
        self.assertNotIn("frequency_mhz", json.dumps(facts))

    def test_facts_drop_device_frequency_and_power_assumptions(self):
        proposal = {**PROPOSAL, "assumptions": [
            "单站雷达方程，频率 8.560 GHz",
            "相干积累假设：相位对齐",
            "整机功率为仿真假设；不是真实电费",
        ]}
        facts = ai.build_facts(proposal, TARGET, [])
        self.assertEqual(facts["assumptions"], ["相干积累假设：相位对齐"])
        self.assertNotIn("GHz", json.dumps(facts))
        self.assertNotIn("功率", json.dumps(facts))

    def test_alternatives_exclude_current_and_unknown_utility(self):
        rows = [
            {"id": "p1", "u_value": 3.0, "duration_s": 300, "method": "m", "start_utc": "s",
             "end_utc": "e", "ranking_mode": "r", "feasibility_status": "f"},
            {"id": "p2", "u_value": 2.0, "duration_s": 600, "method": "m", "start_utc": "s",
             "end_utc": "e", "ranking_mode": "r", "feasibility_status": "f"},
            {"id": "p3", "u_value": None, "duration_s": 900, "method": "m", "start_utc": "s",
             "end_utc": "e", "ranking_mode": "r", "feasibility_status": "f"},
            {"id": "current", "u_value": 9.0, "duration_s": 300, "method": "m", "start_utc": "s",
             "end_utc": "e", "ranking_mode": "r", "feasibility_status": "f"},
        ]
        picked = ai.trim_alternatives(rows, "current")
        self.assertEqual([item["id"] for item in picked], ["p1", "p2"])

    def test_hash_is_stable_and_changes_with_endpoint(self):
        settings = replace(TempV2().settings, llm_endpoint="https://one.example/chat/completions",
                           llm_model="deepseek-flash")
        facts = ai.build_facts(PROPOSAL, TARGET, [])
        first = ai.input_hash(settings, facts)
        self.assertEqual(first, ai.input_hash(settings, facts))
        other = replace(settings, llm_endpoint="https://two.example/chat/completions")
        self.assertNotEqual(first, ai.input_hash(other, facts))

    def test_output_requires_five_string_fields(self):
        with self.assertRaises(ai.ModelError) as raised:
            ai.parse_output(json.dumps({**OUTPUT, "boundary": None}))
        self.assertIn("boundary", str(raised.exception))
        missing = {key: value for key, value in OUTPUT.items() if key != "fills"}
        with self.assertRaises(ai.ModelError) as raised:
            ai.parse_output(json.dumps(missing))
        self.assertIn("fills", str(raised.exception))
        with self.assertRaises(ai.ModelError):
            ai.parse_output("不是 JSON")

    def test_science_text_excludes_internal_terms_but_planning_fields_keep_codes(self):
        for value in ["预测值snr_db偏低", "协方差为null", "range_rate", "utility=0.1"]:
            with self.subTest(value=value), self.assertRaisesRegex(ai.ModelError, "内部字段名"):
                ai.parse_output(json.dumps({**OUTPUT, "tradeoffs": value}))
        self.assertEqual(ai.parse_output(json.dumps(OUTPUT)), OUTPUT)
        self.assertEqual(ai.parse_output('{"method":"range_rate"}', ("method",)), {"method": "range_rate"})

    def test_incomplete_read_becomes_model_error(self):
        settings = replace(TempV2().settings, llm_endpoint="https://api.example.com/chat/completions",
                           llm_api_key="k", llm_model="deepseek-flash")
        facts = ai.build_facts(PROPOSAL, TARGET, [])
        with mock.patch("urllib.request.urlopen", return_value=_BrokenResponse()):
            with self.assertRaises(ai.ModelError):
                ai.explain(settings, facts)

    def test_invalid_endpoint_becomes_model_error(self):
        settings = replace(TempV2().settings, llm_endpoint="not-a-url",
                           llm_api_key="k", llm_model="deepseek-flash")
        with self.assertRaises(ai.ModelError) as raised:
            ai.explain(settings, ai.build_facts(PROPOSAL, TARGET, []))
        self.assertIn("端点地址无效", str(raised.exception))

    def test_endpoint_host_tolerates_invalid_ipv6(self):
        settings = replace(TempV2().settings, llm_endpoint="http://[::1",
                           llm_api_key="k", llm_model="deepseek-flash")
        self.assertEqual(ai.endpoint_host(settings), "")

    def test_truncated_http_error_body_becomes_model_error(self):
        settings = replace(TempV2().settings, llm_endpoint="https://api.example.com/chat/completions",
                           llm_api_key="k", llm_model="deepseek-flash")
        failure = urllib.error.HTTPError(settings.llm_endpoint, 503, "Service Unavailable", {}, _TruncatedBody())
        with mock.patch("urllib.request.urlopen", side_effect=failure):
            with self.assertRaises(ai.ModelError) as raised:
                ai.explain(settings, ai.build_facts(PROPOSAL, TARGET, []))
        self.assertIn("HTTP 503", str(raised.exception))

    def test_invalid_endpoint_error_does_not_leak_full_address(self):
        settings = replace(TempV2().settings, llm_endpoint="api.example.com?api-key=secret",
                           llm_api_key="k", llm_model="deepseek-flash")
        with self.assertRaises(ai.ModelError) as raised:
            ai.explain(settings, ai.build_facts(PROPOSAL, TARGET, []))
        self.assertNotIn("secret", str(raised.exception))

    def test_http_error_does_not_forward_response_body(self):
        settings = replace(TempV2().settings, llm_endpoint="https://api.example.com/chat/completions",
                           llm_api_key="k", llm_model="deepseek-flash")
        failure = urllib.error.HTTPError(
            settings.llm_endpoint, 503, "Service Unavailable", {}, _StaticBody(b"secret-body"))
        with mock.patch("urllib.request.urlopen", side_effect=failure):
            with self.assertRaises(ai.ModelError) as raised:
                ai.explain(settings, ai.build_facts(PROPOSAL, TARGET, []))
        self.assertNotIn("secret-body", str(raised.exception))

    def test_version_comes_from_the_version_file(self):
        version_file = Path(__file__).resolve().parents[1] / "src" / "beamplanner" / "VERSION"
        self.assertEqual(__version__, version_file.read_text(encoding="utf-8").strip())


class ExplanationStorageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = TempV2(target_count=8)
        cls.addClassCleanup(cls.temp.cleanup)

    def save(self, connection, entity_id, status, *, output=OUTPUT, usage=None, error=""):
        return save_explanation(
            connection,
            workspace_id=self.temp.workspace,
            entity_type="proposal",
            entity_id=entity_id,
            model="deepseek-flash",
            endpoint_host="api.deepseek.com",
            prompt_version=ai.PROMPT_VERSION,
            input_hash=f"hash-{entity_id}",
            status=status,
            output=output,
            usage={"total_tokens": 100} if usage is None and status == EXPLANATION_READY else usage,
            error=error,
            latency_ms=900,
        )

    def test_ready_and_failed_on_the_same_key_are_both_readable(self):
        with session(self.temp.settings.db_path) as db:
            ready = self.save(db, "entity-1", EXPLANATION_READY)
            failed = self.save(db, "entity-1", EXPLANATION_FAILED, output=None,
                               error="模型服务不可达：连接被拒绝")
            state = explanation_for_key(db, self.temp.workspace, "proposal", "entity-1",
                                        ai.PROMPT_VERSION, "hash-entity-1")
            self.assertEqual(state["success"]["id"], ready["id"])
            self.assertEqual(state["attempt"]["id"], failed["id"])
            self.assertEqual(latest_explanation(db, self.temp.workspace, "proposal", "entity-1")["id"],
                             ready["id"])

    def test_ready_missing_usage_is_a_stored_record_error(self):
        with session(self.temp.settings.db_path) as db:
            ready = self.save(db, "entity-2", EXPLANATION_READY)
            db.execute("UPDATE ai_explanations SET usage_json = NULL WHERE id = ?", (ready["id"],))
            with self.assertRaises(StoredRecordError) as raised:
                explanation_for_key(db, self.temp.workspace, "proposal", "entity-2",
                                    ai.PROMPT_VERSION, "hash-entity-2")
            self.assertIn("usage_json", str(raised.exception))

    def test_failed_with_output_is_a_stored_record_error(self):
        with session(self.temp.settings.db_path) as db:
            failed = self.save(db, "entity-3", EXPLANATION_FAILED, output=None, error="超时")
            db.execute("UPDATE ai_explanations SET output_json = '{}' WHERE id = ?", (failed["id"],))
            with self.assertRaises(StoredRecordError) as raised:
                explanation_for_key(db, self.temp.workspace, "proposal", "entity-3",
                                    ai.PROMPT_VERSION, "hash-entity-3")
            self.assertIn("output_json", str(raised.exception))

    def test_ready_with_empty_output_is_a_stored_record_error(self):
        with session(self.temp.settings.db_path) as db:
            ready = self.save(db, "entity-5", EXPLANATION_READY)
            db.execute("UPDATE ai_explanations SET output_json = '{}' WHERE id = ?", (ready["id"],))
            with self.assertRaises(StoredRecordError) as raised:
                explanation_for_key(db, self.temp.workspace, "proposal", "entity-5",
                                    ai.PROMPT_VERSION, "hash-entity-5")
            self.assertIn("summary", str(raised.exception))

    def test_workspace_isolation(self):
        with session(self.temp.settings.db_path) as db:
            self.save(db, "entity-4", EXPLANATION_READY)
            self.assertIsNone(explanation_for_key(db, "ws-other", "proposal", "entity-4",
                                                  ai.PROMPT_VERSION, "hash-entity-4")["success"])


class ExplanationRenderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = TempV2(target_count=8)
        cls.addClassCleanup(cls.temp.cleanup)
        cls.proposal = cls.temp.plan_demo_day()[0]
        with session(cls.temp.settings.db_path) as db:
            cls.target = get_target(db, cls.proposal["target_id"])

    def ctx(self, **overrides):
        context = {
            "workspace": {"id": self.temp.workspace},
            "proposal": self.proposal,
            "proposal_target": self.target,
            "proposal_setup_start": self.proposal["start_utc"],
            "proposal_schedule": None,
            "proposal_agenda": [],
            "labels": {},
            "csrf": "token",
            "proposal_return": {},
            "proposal_catalog_windows": None,
            "proposal_quality_distance_au": 0.1,
            "explanation_configured": True,
        }
        context.update(overrides)
        return context

    def ready(self):
        return {"id": "exp-1", "status": EXPLANATION_READY, "model": "deepseek-flash",
                "latency_ms": 900, "created_at": "2026-12-02T00:00:00+00:00",
                "output_json": OUTPUT, "usage_json": {"total_tokens": 100}, "error": ""}

    def failed(self):
        return {"id": "exp-2", "status": EXPLANATION_FAILED, "model": "deepseek-flash",
                "latency_ms": 10, "created_at": "2026-12-02T00:01:00+00:00",
                "output_json": None, "usage_json": None, "error": "模型服务不可达：连接被拒绝"}

    def test_stored_record_error_is_shown_in_the_section(self):
        page = render(self.ctx(explanation_error="方案 p 的 evidence 需要 JSON 列表"))
        self.assertIn("evidence 需要 JSON 列表", page)
        self.assertIn("科学解释", page)

    def test_unconfigured_explains_missing_data_without_code(self):
        page = render(self.ctx(explanation_configured=False, proposal=PROPOSAL))
        self.assertIn("缺少协方差，暂时无法估算信噪比", page)
        self.assertNotIn("BEAM_LLM_", page)
        self.assertIn("未配置模型服务", page)
        self.assertNotIn("生成科学解释", page)

    def test_unconfigured_panel_has_no_generate_button(self):
        panel = render(self.ctx(explanation_configured=False), in_panel=True)
        self.assertIn("未配置模型服务", panel)
        self.assertNotIn("生成科学解释", panel)

    def test_missing_explanation_offers_generate(self):
        page = render(self.ctx())
        self.assertIn("生成科学解释", page)
        self.assertIn("/actions/explain_proposal", page)
        self.assertIn("模型生成 · 不参与计算与排序", page)

    def test_ready_renders_five_sections_and_regenerate(self):
        page = render(self.ctx(explanation=self.ready(), explanation_attempt=self.ready()))
        for title in ("结论", "需要补充的信息", "不确定性与边界", "方案权衡", "适用边界"):
            self.assertIn(title, page)
        self.assertIn("重新生成", page)
        self.assertIn("deepseek-flash", page)

    def test_ready_keeps_last_success_after_a_failed_attempt(self):
        page = render(self.ctx(explanation=self.ready(), explanation_attempt=self.failed()))
        self.assertIn(OUTPUT["summary"], page)
        self.assertIn("本次生成失败", page)
        self.assertIn("连接被拒绝", page)

    def test_history_is_labelled_as_old(self):
        page = render(self.ctx(explanation_history=self.ready()))
        self.assertIn("以下解释基于旧的事实、提示词或模型服务", page)
        self.assertIn("生成当前解释", page)

    def test_history_with_failed_attempt_shows_failure_and_retry(self):
        page = render(self.ctx(explanation_history=self.ready(), explanation_attempt=self.failed()))
        self.assertIn("本次生成失败", page)
        self.assertIn("重试", page)

    def test_stale_target_hides_generate_and_links_to_source(self):
        page = render(self.ctx(proposal_target_state="stale",
                               proposal_target_stored="orbit-1", proposal_target_current="orbit-2"))
        self.assertIn("目标档案已更新到 orbit-2", page)
        self.assertNotIn("生成科学解释", page)
        self.assertIn("前往年度目录重新生成", page)

    def test_unknown_target_version_asks_to_regenerate(self):
        page = render(self.ctx(proposal_target_state="unknown"))
        self.assertIn("未记录计算时的目标轨道版本", page)
        self.assertNotIn("生成科学解释", page)

    def test_unconfigured_avoids_interpreting_stale_data(self):
        page = render(self.ctx(explanation_configured=False, proposal_target_state="stale"))
        self.assertIn("未配置模型服务", page)
        self.assertNotIn("暂时无法估算信噪比", page)
        self.assertIn("请重新生成方案", page)

    def test_stale_with_existing_explanation_shows_history_without_generate(self):
        page = render(self.ctx(explanation=self.ready(), explanation_attempt=self.ready(),
                               proposal_target_state="stale"))
        self.assertIn(OUTPUT["summary"], page)
        self.assertIn("基于旧档案", page)
        self.assertNotIn("/actions/explain_proposal", page)

    def test_stale_with_history_shows_history_without_generate(self):
        page = render(self.ctx(explanation_history=self.ready(), proposal_target_state="stale"))
        self.assertIn(OUTPUT["summary"], page)
        self.assertIn("目标档案已更新", page)
        self.assertNotIn("/actions/explain_proposal", page)

    def test_refresh_link_targets_same_target_event(self):
        ctx = {"proposal": {"id": "p", "catalog_version_id": None, "event_id": "evt"},
               "proposal_target_event_id": "evt-new"}
        self.assertIn("event=evt-new", _target_refresh_link(ctx, "ws-1"))

    def test_panel_shows_summary_and_expand_entry(self):
        panel = render(self.ctx(explanation=self.ready(), explanation_attempt=self.ready()), in_panel=True)
        self.assertIn(OUTPUT["summary"], panel)
        self.assertIn('<details class="op-details"><summary>展开其余解释</summary>', panel)

    def test_panel_keeps_failure_line(self):
        panel = render(self.ctx(explanation=self.ready(), explanation_attempt=self.failed()), in_panel=True)
        self.assertIn("本次生成失败", panel)


class _Handler(BeamHandler):
    def __init__(self, settings, token):
        self.settings = settings
        self.token = token
        self.sent = None

    def _session_token(self):
        return self.token

    def _send_html(self, body, status=200, **kwargs):
        self.sent = ("html", status, body)

    def _redirect(self, location, status=303):
        self.sent = ("redirect", status, location)


class ExplanationEntryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = TempV2(target_count=8)
        cls.addClassCleanup(cls.temp.cleanup)
        cls.proposals = cls.temp.plan_demo_day()
        with session(cls.temp.settings.db_path) as db:
            cls.token, _ = create_session(db, cls.temp.user["id"])
        cls.settings = replace(
            cls.temp.settings,
            llm_endpoint="https://api.example.com/chat/completions",
            llm_api_key="test-key",
            llm_model="deepseek-flash",
        )

    def handler(self, settings=None):
        return _Handler(settings or self.settings, self.token)

    def explain(self, handler, proposal_id, **extra):
        handler._handle_explain_proposal(self.temp.user, {"proposal_id": proposal_id, **extra}, self.temp.workspace)

    def test_context_exposes_facts_and_empty_state(self):
        handler = BeamHandler.__new__(BeamHandler)
        handler.settings = self.settings
        with session(self.temp.settings.db_path) as db:
            proposal = get_proposal(db, self.temp.workspace, self.proposals[0]["id"])
            target = get_target(db, proposal["target_id"])
            state = handler._explanation_context(db, self.temp.workspace, proposal, target)
        self.assertEqual(state["facts"]["proposal"]["id"], proposal["id"])
        self.assertNotIn("frequency_mhz", json.dumps(state["facts"]))
        self.assertIsNone(state["success"])
        self.assertIsNone(state["attempt"])
        self.assertIsNone(state["history"])

    def test_history_with_internal_names_is_not_shown(self):
        handler = self.handler()
        old = {"output_json": {**OUTPUT, "summary": "该方案 method 为 range_rate"}}
        with session(self.temp.settings.db_path) as db, mock.patch("app.server.latest_explanation", return_value=old):
            proposal = get_proposal(db, self.temp.workspace, self.proposals[0]["id"])
            target = get_target(db, proposal["target_id"])
            state = handler._explanation_context(db, self.temp.workspace, proposal, target)
        self.assertIsNone(state["history"])

    def test_target_state_distinguishes_current_stale_unknown(self):
        handler = BeamHandler.__new__(BeamHandler)
        with session(self.temp.settings.db_path) as db:
            proposal = get_proposal(db, self.temp.workspace, self.proposals[0]["id"])
            target = get_target(db, proposal["target_id"])
            self.assertEqual(handler._target_state(db, proposal, target), "current")
            self.assertEqual(handler._target_state(
                db, {**proposal, "target_orbit_version": "orbit-old"}, target), "stale")
            self.assertEqual(handler._target_state(
                db, {**proposal, "target_orbit_version": None}, target), "unknown")

    def test_target_parameter_change_is_stale(self):
        handler = BeamHandler.__new__(BeamHandler)
        with session(self.temp.settings.db_path) as db:
            proposal = get_proposal(db, self.temp.workspace, self.proposals[0]["id"])
            target = get_target(db, proposal["target_id"])
            changed = {**target, "physical": {**(target.get("physical") or {}), "diameter_km": 9.99}}
            self.assertEqual(handler._target_state(db, proposal, changed), "stale")
            self.assertEqual(handler._target_state(db, proposal, target), "current")

    def test_same_target_different_receipt_time_is_current(self):
        handler = BeamHandler.__new__(BeamHandler)

        def snapshot(db, fetched_at, sha):
            return insert_snapshot(
                db, workspace_id=self.temp.workspace, source="fixture", url="",
                fetched_at=fetched_at, http_status=200, sha256=sha,
                payload_json="{}", license_text="", notes="",
            )

        with session(self.temp.settings.db_path) as db:
            proposal = get_proposal(db, self.temp.workspace, self.proposals[0]["id"])
            target = get_target(db, proposal["target_id"])
            first = snapshot(db, "2027-01-01T00:00:00+00:00", "sha-one")
            second = snapshot(db, "2027-01-02T00:00:00+00:00", "sha-two")
            self.assertNotEqual(first, second)
            self.assertEqual(handler._target_state(
                db, {**proposal, "target_snapshot_id": first},
                {**target, "source_snapshot_id": second}), "current")

    def test_orbit_elements_change_is_stale(self):
        handler = BeamHandler.__new__(BeamHandler)
        with session(self.temp.settings.db_path) as db:
            proposal = get_proposal(db, self.temp.workspace, self.proposals[0]["id"])
            target = get_target(db, proposal["target_id"])
            changed = {**target, "elements": {**(target.get("elements") or {}), "mean_anomaly_deg": 217.0}}
            self.assertEqual(handler._target_state(db, proposal, changed), "stale")

    def test_equivalent_numeric_physical_is_current(self):
        handler = BeamHandler.__new__(BeamHandler)
        with session(self.temp.settings.db_path) as db:
            proposal = get_proposal(db, self.temp.workspace, self.proposals[0]["id"])
            target = get_target(db, proposal["target_id"])
            diameter = (target.get("physical") or {}).get("diameter_km")
            if diameter is None:
                self.skipTest("目标缺少直径")
            changed = {**target, "physical": {**(target.get("physical") or {}), "diameter_km": str(diameter)}}
            self.assertEqual(handler._target_state(db, proposal, changed), "current")

    def test_covariance_setup_scope_is_part_of_fingerprint(self):
        base = {**TARGET, "covariance_status": "known"}
        empty = target_input_fingerprint({**base, "covariance": {}})
        missing = target_input_fingerprint({**base, "covariance": {"sigma_range_m": 100.0}})
        self.assertNotEqual(empty, missing)

    def test_non_gaussian_ignores_valid_but_different_priors(self):
        base = {**TARGET, "covariance_status": "non_gaussian"}
        one = target_input_fingerprint({**base, "covariance": {
            "sigma_range_m": 100, "sigma_range_rate_mps": 50, "correlation": 0.1}})
        two = target_input_fingerprint({**base, "covariance": {
            "sigma_range_m": 300, "sigma_range_rate_mps": 80, "correlation": -0.2}})
        self.assertEqual(one, two)

    def test_known_distinguishes_valid_priors(self):
        base = {**TARGET, "covariance_status": "known"}
        one = target_input_fingerprint({**base, "covariance": {
            "sigma_range_m": 100, "sigma_range_rate_mps": 50, "correlation": 0.1}})
        two = target_input_fingerprint({**base, "covariance": {
            "sigma_range_m": 300, "sigma_range_rate_mps": 80, "correlation": -0.2}})
        self.assertNotEqual(one, two)

    def test_cleared_and_recreated_proposal_response_is_not_written(self):
        race = {**self.proposals[0], "id": "prop-race"}
        with session(self.temp.settings.db_path) as db:
            insert_proposals(db, [race])
        handler = self.handler()
        result = {"output": OUTPUT, "usage": {"total_tokens": 100}, "latency_ms": 880}

        def explain_then_recreate(settings, facts):
            with session(self.temp.settings.db_path) as db:
                db.execute("DELETE FROM proposals WHERE id = ?", ("prop-race",))
                insert_proposals(db, [{**race, "record_id": "recreated-record"}])
            return result

        with mock.patch("app.server.ai.explain", side_effect=explain_then_recreate):
            self.explain(handler, "prop-race")
        self.assertEqual(handler.sent[0], "redirect")
        self.assertIn("方案已更新或已清空", unquote(handler.sent[2]))
        with session(self.temp.settings.db_path) as db:
            self.assertEqual(db.execute(
                "SELECT count(*) FROM ai_explanations WHERE entity_id = ?", ("prop-race",)
            ).fetchone()[0], 0)

    def test_stale_proposal_blocks_generation(self):
        stale = {**self.proposals[0], "id": "prop-stale", "target_orbit_version": "orbit-old"}
        with session(self.temp.settings.db_path) as db:
            insert_proposals(db, [stale])
        handler = self.handler()
        with mock.patch("app.server.ai.explain") as call:
            self.explain(handler, "prop-stale")
            call.assert_not_called()
        self.assertEqual(handler.sent[0], "redirect")
        self.assertIn("目标轨道已更新", unquote(handler.sent[2]))

    def test_alternatives_exclude_changed_status(self):
        changed = {**self.proposals[0], "id": "prop-changed", "status": PROFILE_CHANGED}
        with session(self.temp.settings.db_path) as db:
            insert_proposals(db, [changed])
            proposal = get_proposal(db, self.temp.workspace, self.proposals[0]["id"])
            target = get_target(db, proposal["target_id"])
            handler = BeamHandler.__new__(BeamHandler)
            handler.settings = self.settings
            state = handler._explanation_context(db, self.temp.workspace, proposal, target)
        ids = {item["id"] for item in state["facts"]["alternatives"]}
        self.assertNotIn("prop-changed", ids)

    def test_unconfigured_does_not_write_a_record(self):
        handler = self.handler(replace(self.settings, llm_endpoint="", llm_api_key="", llm_model=""))
        proposal = self.proposals[0]
        self.explain(handler, proposal["id"])
        self.assertEqual(handler.sent[0], "redirect")
        self.assertIn("未配置模型服务", unquote(handler.sent[2]))
        with session(self.temp.settings.db_path) as db:
            self.assertIsNone(explanation_for_key(
                db, self.temp.workspace, "proposal", proposal["id"],
                ai.PROMPT_VERSION, "unused",
            )["success"])

    def test_generate_cache_hit_and_regenerate(self):
        proposal = self.proposals[1]
        handler = self.handler()
        result = {"output": OUTPUT, "usage": {"total_tokens": 100}, "latency_ms": 880}
        with mock.patch("app.server.ai.explain", return_value=result) as call:
            self.explain(handler, proposal["id"])
            self.assertEqual(call.call_count, 1)
            self.assertIn("已生成科学解释", unquote(handler.sent[2]))
            self.explain(handler, proposal["id"])
            self.assertEqual(call.call_count, 1)
            self.assertIn("已载入已保存的解释", unquote(handler.sent[2]))
            self.explain(handler, proposal["id"], regenerate="1")
            self.assertEqual(call.call_count, 2)
        with session(self.temp.settings.db_path) as db:
            self.assertEqual(db.execute(
                "SELECT count(*) FROM ai_explanations WHERE workspace_id = ? AND entity_id = ?",
                (self.temp.workspace, proposal["id"]),
            ).fetchone()[0], 2)

    def test_failed_regenerate_keeps_previous_success(self):
        proposal = self.proposals[2]
        handler = self.handler()
        result = {"output": OUTPUT, "usage": {"total_tokens": 100}, "latency_ms": 880}
        with mock.patch("app.server.ai.explain", return_value=result):
            self.explain(handler, proposal["id"])
        with session(self.temp.settings.db_path) as db:
            before = explanation_for_key(db, self.temp.workspace, "proposal", proposal["id"],
                                         ai.PROMPT_VERSION,
                                         ai.input_hash(self.settings, handler._explanation_context(
                                             db, self.temp.workspace, get_proposal(db, self.temp.workspace, proposal["id"]),
                                             get_target(db, proposal["target_id"]))["facts"]))
            previous = before["success"]
            self.assertIsNotNone(previous)
        with mock.patch("app.server.ai.explain", side_effect=ai.ModelError("模型服务不可达：连接被拒绝")):
            self.explain(handler, proposal["id"], regenerate="1")
        with session(self.temp.settings.db_path) as db:
            state = explanation_for_key(db, self.temp.workspace, "proposal", proposal["id"],
                                        ai.PROMPT_VERSION,
                                        ai.input_hash(self.settings, handler._explanation_context(
                                            db, self.temp.workspace, get_proposal(db, self.temp.workspace, proposal["id"]),
                                            get_target(db, proposal["target_id"]))["facts"]))
            self.assertEqual(state["success"]["id"], previous["id"])
            self.assertEqual(state["attempt"]["status"], EXPLANATION_FAILED)


if __name__ == "__main__":
    unittest.main()

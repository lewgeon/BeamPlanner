"""合成事件窗口在设备修订后的重评与历史保护。"""

from __future__ import annotations

from copy import deepcopy
import sqlite3
import unittest
from unittest.mock import patch

from tests.support import TempV2
from beamplanner import events as event_module
from app.equipment_edit import save_equipment_edit
from app.equipment_fields import FIELDS
from beamplanner_status import (
    ACTIVE,
    DUPLICATE,
    FEASIBILITY_URGENCY,
    INFORMATION_NEEDED,
    INSUFFICIENT,
    KNOWN,
    NOMINAL,
    PROFILE_CHANGED,
    SUPERSEDED,
    UNKNOWN,
    UTILITY,
)
from beamplanner.events import ingest_event, load_fixture_events, reassess_workspace_events
from beamplanner.demo import synthetic_target
from beamplanner.live_event import build_event_from_target, event_window_evidence, select_event_window
from beamplanner.storage import (
    get_event, get_target, latest_profile, list_audit, list_events, list_notifications, list_proposals, save_profile, session,
)
from beamplanner.utils import json_dumps, json_loads, sha256_text


class EventReassessmentTests(unittest.TestCase):
    def setUp(self):
        self.temp = TempV2(target_count=2)
        self.workspace = self.temp.workspace
        self.db = self.temp.settings.db_path
        self.fixtures = {e["key"]: e for e in load_fixture_events(self.temp.settings.fixture_dir / "events.json")}
        with session(self.db) as con:
            profile = latest_profile(con, self.workspace)
            self.base_inputs = {f.name: f.input_value(profile) for f in FIELDS}

    def tearDown(self):
        self.temp.cleanup()

    def edit(self, con, **changes):
        base = latest_profile(con, self.workspace)["identity"]["version"]
        return save_equipment_edit(con, self.workspace, base, {**self.base_inputs, **changes}, self.temp.user["id"])

    def computed_event(self):
        target = {**synthetic_target(2), "id": "tgt-demo-xa1", "orbit_version": "orbit-a"}
        return build_event_from_target(
            target, "2027-01-29T00:00:00Z", "2027-01-31T00:00:00Z",
            coarse_step_s=3600, refine_step_s=60,
        )

    def test_search_event_and_device_edit_compute_outside_write_lock(self):
        def independent_write(*args, **kwargs):
            with sqlite3.connect(self.db, timeout=0) as second:
                second.execute("INSERT OR IGNORE INTO meta(key, value) VALUES('probe', 'writable')")
            return select_event_window(*args, **kwargs)

        event = self.computed_event()
        event["search"]["start_utc"] = "2027-01-29T08:00:00+08:00"
        self.assertNotIn("nominal_window", event)
        with session(self.db) as con, patch("beamplanner.events.select_event_window", side_effect=independent_write):
            profile = latest_profile(con, self.workspace)
            result = ingest_event(con, workspace_id=self.workspace, profile=profile, event=event)
            event_id = result["event_id"]
            old = list_proposals(con, self.workspace, event_id=event_id)
            self.assertEqual(len(old), 3)
            frozen = [event_window_evidence(proposal) for proposal in old]
            self.assertEqual(frozen[0]["window"]["start_utc"], "2027-01-29T21:10:00+00:00")
            self.assertEqual(frozen[0]["window"]["end_utc"], "2027-01-30T10:45:00+00:00")
            saved = get_event(con, self.workspace, event_id)["payload"]
            self.assertEqual(saved["search"]["start_utc"], "2027-01-29T00:00:00+00:00")
            self.assertEqual(event["search"]["start_utc"], "2027-01-29T08:00:00+08:00")
            self.assertEqual(frozen[0]["source_snapshot_id"], saved["source_snapshot_id"])
            con.execute("UPDATE targets SET orbit_version=?, elements='{}' WHERE id=?", ("newer", event["target"]["id"]))
            con.commit()

            updated = self.edit(con, altitude_m="101")
            proposals = list_proposals(con, self.workspace, event_id=event_id)
            old_after = {p["id"]: p for p in proposals if p["status"] == PROFILE_CHANGED}
            self.assertEqual([event_window_evidence(old_after[p["id"]]) for p in old], frozen)
            active = [event_window_evidence(p) for p in proposals if p["status"] == ACTIVE]
            self.assertEqual(len(active), 3)
            self.assertTrue(all(t["profile_version"] == updated["identity"]["version"] and
                                t["orbit_version"] == "orbit-a" for t in active))
            self.assertNotEqual(active[0]["window"]["min_range_au"], frozen[0]["window"]["min_range_au"])

            self.edit(con, max_range_au="0.1")
            current = get_event(con, self.workspace, event_id)["payload"]
            self.assertEqual(current["search"], saved["search"])
            self.assertEqual(current["proposal_ids"], [])
            self.assertIn("无可见窗口", current["assessment_note"])

    def test_ingest_discards_calculation_when_equipment_version_changes(self):
        evaluate = event_module._event_proposals
        examples = (self.computed_event(), self.fixtures["evt-2027-tc3-live"])
        for event in examples:
            with self.subTest(key=event["key"]):
                version = f"concurrent-{event['key']}"

                def revise(**kwargs):
                    with session(self.db) as second:
                        profile = latest_profile(second, self.workspace)
                        profile["identity"]["version"] = version
                        save_profile(second, self.workspace, profile)
                    return evaluate(**kwargs)

                with self.assertRaisesRegex(ValueError, "计算期间设备配置已更新"), session(self.db) as con:
                    profile = latest_profile(con, self.workspace)
                    with patch.object(event_module, "_event_proposals", side_effect=revise):
                        ingest_event(con, workspace_id=self.workspace, profile=profile, event=event)
                with session(self.db) as con:
                    self.assertEqual(latest_profile(con, self.workspace)["identity"]["version"], version)
                    self.assertEqual(len(list_events(con, self.workspace)), 2)
                    self.assertEqual(list_notifications(con, self.workspace), [])

    def test_input_search_rejects_ambiguous_times_and_invalid_steps_before_writing(self):
        event = self.computed_event()
        with session(self.db) as con:
            profile = latest_profile(con, self.workspace)
            with self.assertRaisesRegex(ValueError, "请填写事件搜索区间（search）"):
                ingest_event(con, workspace_id=self.workspace, profile=profile,
                             event={key: value for key, value in event.items() if key != "search"})
            for field in ("start_utc", "end_utc", "coarse_step_s", "refine_step_s"):
                missing = {key: value for key, value in event["search"].items() if key != field}
                with self.subTest(missing=field), self.assertRaisesRegex(ValueError, rf"请填写.*search\.{field}"):
                    ingest_event(con, workspace_id=self.workspace, profile=profile, event={**event, "search": missing})
            for field, value in (("start_utc", "2027-01-29"), ("end_utc", "2027-01-31T00:00:00"),
                                 ("end_utc", "2027-01-28T00:00:00Z"), ("coarse_step_s", True),
                                 ("refine_step_s", 0)):
                with self.subTest(field=field, value=value), self.assertRaisesRegex(ValueError, rf"search\.{field}"):
                    ingest_event(con, workspace_id=self.workspace, profile=profile,
                                 event={**event, "search": {**event["search"], field: value}})
            self.assertEqual(len(list_events(con, self.workspace)), 2)

    def test_search_preserves_geometry_when_measurement_method_is_missing(self):
        event = self.computed_event()
        with session(self.db) as con:
            profile = latest_profile(con, self.workspace)
            del profile["constraints"]["supported_methods"]
            profile["identity"]["version"] = "without-method"
            save_profile(con, self.workspace, profile)
            con.commit()
            result = ingest_event(con, workspace_id=self.workspace, profile=profile, event=event)
            saved = get_event(con, self.workspace, result["event_id"])["payload"]
            self.assertEqual(result["proposals"], 0)
            self.assertIn("未配置测距/测速", result["assessment_note"])
            self.assertEqual(saved["assessment_window"]["start_utc"], "2027-01-29T21:10:00+00:00")

    def test_legacy_snapshot_with_missing_metadata_and_license_can_be_reassessed(self):
        event = {**self.computed_event(), "source": "fixture"}
        with session(self.db) as con:
            profile = latest_profile(con, self.workspace)
            result = ingest_event(con, workspace_id=self.workspace, profile=profile, event=event)
            self.assertEqual(result["proposals"], 3)
            saved = get_event(con, self.workspace, result["event_id"])
            snapshot_id = saved["payload"]["source_snapshot_id"]
            legacy = json_dumps({"event": {key: value for key, value in event.items()
                                            if key not in {"source", "event_type", "event_version", "license"}}})
            con.execute("UPDATE source_snapshots SET payload=?, sha256=? WHERE id=?",
                        (legacy, sha256_text(legacy), snapshot_id))
            con.commit()

            profile = self.edit(con, max_continuous_seconds="300")
            updated = get_event(con, self.workspace, saved["id"])
            self.assertEqual(updated["dedupe_key"], saved["dedupe_key"])
            self.assertEqual((updated["payload"]["source"], updated["event_type"], updated["event_version"]),
                             ("fixture", "new_discovery", 1))
            self.assertEqual(updated["payload"]["profile_version"], profile["identity"]["version"])
            self.assertEqual(len(updated["payload"]["proposal_ids"]), 1)
            self.assertEqual(con.execute("SELECT payload FROM source_snapshots WHERE id=?", (snapshot_id,)).fetchone()[0],
                             legacy)

    def test_equipment_edit_discards_calculation_when_an_event_arrives(self):
        with session(self.db) as con:
            profile = latest_profile(con, self.workspace)
            ingest_event(con, workspace_id=self.workspace, profile=profile, event=self.computed_event())

        def add_event(target, equipment, search, **kwargs):
            if target["id"] == "tgt-demo-xa1":
                with session(self.db) as second:
                    ingest_event(second, workspace_id=self.workspace, profile=profile,
                                 event=self.fixtures["evt-2027-tc3-live"])
            return select_event_window(target, equipment, search, **kwargs)

        with session(self.db) as con, patch("beamplanner.events.select_event_window", side_effect=add_event):
            with self.assertRaisesRegex(ValueError, "计算期间事件已更新"):
                self.edit(con, altitude_m="101")
            self.assertEqual(latest_profile(con, self.workspace), profile)
            self.assertEqual(len(list_events(con, self.workspace)), 4)
            self.assertFalse(any(p["status"] == PROFILE_CHANGED for p in list_proposals(con, self.workspace)))

    def test_gates_and_restoration_keep_old_records_without_new_notifications(self):
        with session(self.db) as con:
            initial = list_events(con, self.workspace)
            self.assertEqual(len(initial), 2)
            old = set(p["id"] for p in list_proposals(con, self.workspace) if p["event_id"] and p["status"] == ACTIVE)
            self.assertEqual(len(old), 6)
            other = list_events(con, "ws-other")
            for changes, reason in (({"max_range_au": "0.01"}, "无可见窗口"),
                                    ({"min_elevation_deg": "89"}, "无可见窗口"),
                                    ({"max_continuous_seconds": "100"}, "时长")):
                with self.subTest(changes=changes):
                    p = self.edit(con, **changes)
                    for event in list_events(con, self.workspace):
                        self.assertEqual(event["ranking_mode"], INFORMATION_NEEDED)
                        self.assertEqual(event["payload"]["proposal_ids"], [])
                        self.assertIn(reason, event["payload"]["assessment_note"])
                        self.assertEqual(event["payload"]["profile_version"], p["identity"]["version"])
                    self.assertFalse(any(prop["status"] == ACTIVE for prop in list_proposals(con, self.workspace)))
            new = self.edit(con)
            proposals = list_proposals(con, self.workspace)
            active = {p["id"] for p in proposals if p["event_id"] and p["status"] == ACTIVE}
            self.assertEqual(len(active), 6)
            self.assertFalse(old & active)
            self.assertTrue(all(p["status"] == PROFILE_CHANGED for p in proposals if p["id"] in old))
            for event in list_events(con, self.workspace):
                self.assertEqual(len(event["payload"]["proposal_ids"]), 3)
                self.assertTrue(set(event["payload"]["proposal_ids"]) <= active)
            audit_before = list_audit(con, self.workspace)
            reassess_workspace_events(con, self.workspace, new, "retry")
            self.assertEqual(list_audit(con, self.workspace), audit_before)
            self.assertEqual(list_events(con, "ws-other"), other)
            self.assertEqual(list_notifications(con, self.workspace), [])
            self.assertEqual(con.execute("select count(*) from source_snapshots where workspace_id=?", (self.workspace,)).fetchone()[0], 2)

    def test_reassessment_never_revives_replaced_orbit_or_writes_target(self):
        with session(self.db) as con:
            ev = deepcopy(self.fixtures["evt-2027-qb2-update"])
            new = ingest_event(con, workspace_id=self.workspace, profile=latest_profile(con, self.workspace), event=ev)
            update_id = new["event_id"]
            old = next(e for e in list_events(con, self.workspace) if e["target_id"] == "tgt-2027-qb2" and e["id"] != update_id)
            con.execute("update events set status='active' where id=?", (old["id"],))  # 旧库状态
            con.execute("update targets set orbit_version='external-newest' where id='tgt-2027-qb2'")
            con.commit()
            notification = list_notifications(con, self.workspace)
            target = get_target(con, "tgt-2027-qb2")
            self.edit(con, max_continuous_seconds="300")
            stale = get_event(con, self.workspace, old["id"])
            self.assertEqual(stale["status"], SUPERSEDED)
            self.assertFalse(any(p["status"] == ACTIVE for p in list_proposals(con, self.workspace, event_id=old["id"])))
            current = get_event(con, self.workspace, update_id)
            self.assertEqual(current["ranking_mode"], UTILITY)
            self.assertEqual(len(current["payload"]["proposal_ids"]), 1)
            self.assertEqual(get_target(con, "tgt-2027-qb2"), target)
            self.assertEqual(list_notifications(con, self.workspace), notification)
            older = deepcopy(self.fixtures["evt-2027-qb2-short-arc"])
            older["key"] = "out-of-order-discovery"
            late = ingest_event(con, workspace_id=self.workspace, profile=latest_profile(con, self.workspace), event=older)
            self.assertEqual((late["proposals"], late["notifications"]), (0, 0))
            self.assertEqual(get_event(con, self.workspace, late["event_id"])["status"], SUPERSEDED)
            self.assertEqual(get_target(con, "tgt-2027-qb2"), target)
            foreign = ingest_event(con, workspace_id="ws-other", profile=latest_profile(con, "ws-other"), event=older)
            self.assertEqual(foreign["proposals"], 3)
            self.assertEqual(get_target(con, "tgt-2027-qb2"), target)
            self.assertEqual(get_event(con, self.workspace, update_id)["status"], ACTIVE)

    def test_missing_geometry_limits_only_the_affected_event(self):
        with session(self.db) as con:
            event, other = list_events(con, self.workspace)
            snap_id = event["payload"]["source_snapshot_id"]
            payload = json_loads(con.execute("SELECT payload FROM source_snapshots WHERE id=?", (snap_id,)).fetchone()[0], {})
            payload["event"]["target"]["elements"].pop("a_au")
            con.execute("UPDATE source_snapshots SET payload=? WHERE id=?", (json_dumps(payload), snap_id))
            con.commit()
            self.edit(con, frequency_ghz="10")
            affected = get_event(con, self.workspace, event["id"])["payload"]
            self.assertIn("elements.a_au", affected["assessment_note"])
            self.assertEqual(affected["proposal_ids"], [])
            self.assertTrue(get_event(con, self.workspace, other["id"])["payload"]["proposal_ids"])

    def test_missing_link_or_damaged_snapshot_rolls_back_equipment_edit(self):
        with session(self.db) as con:
            event = list_events(con, self.workspace)[0]
            snap_id = event["payload"]["source_snapshot_id"]
            original = con.execute("SELECT payload FROM source_snapshots WHERE id=?", (snap_id,)).fetchone()[0]
            old_profile = latest_profile(con, self.workspace)
            old_proposals = list_proposals(con, self.workspace)
            missing = dict(event["payload"])
            del missing["source_snapshot_id"]
            for broken_link in (missing, {**missing, "source_snapshot_id": 2**63}):
                con.execute("UPDATE events SET payload=? WHERE id=?", (json_dumps(broken_link), event["id"]))
                con.commit()
                with self.assertRaisesRegex(ValueError, rf"{event['id']}.*缺少有效的原始快照关联"):
                    self.edit(con, frequency_ghz="10")
                self.assertEqual(latest_profile(con, self.workspace), old_profile)
                self.assertEqual(list_proposals(con, self.workspace), old_proposals)

            con.execute("UPDATE events SET payload=? WHERE id=?", (json_dumps(event["payload"]), event["id"]))
            mismatched = json_loads(original, None)
            mismatched["event"]["event_type"] = "orbit_update" if event["event_type"] == "new_discovery" else "new_discovery"
            for damaged in ("invalid JSON", json_dumps(mismatched)):
                con.execute("UPDATE source_snapshots SET payload=? WHERE id=?", (damaged, snap_id))
                con.commit()
                with self.assertRaisesRegex(ValueError, rf"{event['id']}.*快照 {snap_id} 无法读取"):
                    self.edit(con, frequency_ghz="10")
                self.assertEqual(latest_profile(con, self.workspace), old_profile)
                self.assertEqual(list_proposals(con, self.workspace), old_proposals)

    def test_out_of_range_json_number_keeps_its_snapshot_link(self):
        with session(self.db) as con:
            fixture = deepcopy(self.fixtures["evt-2027-tc3-live"])
            fixture["target"]["elements"]["a_au"] = json_loads("1e309", None)
            result = ingest_event(con, workspace_id=self.workspace, profile=latest_profile(con, self.workspace), event=fixture)
            self.assertEqual(result["proposals"], 0)
            con.commit()
            profile = self.edit(con, frequency_ghz="10")
            event = get_event(con, self.workspace, result["event_id"])["payload"]
            self.assertIsInstance(event["source_snapshot_id"], int)
            self.assertEqual(event["profile_version"], profile["identity"]["version"])
            self.assertIn("elements.a_au", event["assessment_note"])

    def test_reassessment_of_legacy_covariance_status_keeps_geometry_and_omits_gain(self):
        with session(self.db) as con:
            event = next(e for e in list_events(con, self.workspace) if e["target_id"] == "tgt-2027-xa1")
            snapshot_id = event["payload"]["source_snapshot_id"]
            saved = con.execute("SELECT payload FROM source_snapshots WHERE id=?", (snapshot_id,)).fetchone()[0]
            snapshot = json_loads(saved, None)
            snapshot["event"]["target"]["covariance_status"] = "gaussian"
            legacy = json_dumps(snapshot)
            con.execute("UPDATE source_snapshots SET payload=?, sha256=? WHERE id=?",
                        (legacy, sha256_text(legacy), snapshot_id))
            con.commit()

            profile = self.edit(con, max_continuous_seconds="300")
            updated = get_event(con, self.workspace, event["id"])
            self.assertEqual(updated["payload"]["profile_version"], profile["identity"]["version"])
            self.assertEqual(updated["ranking_mode"], FEASIBILITY_URGENCY)
            active = [p for p in list_proposals(con, self.workspace, event_id=event["id"]) if p["status"] == ACTIVE]
            self.assertEqual([(p["g_status"], p["g_nats"], p["u_value"]) for p in active], [(UNKNOWN, None, None)])
            self.assertEqual(con.execute("SELECT payload FROM source_snapshots WHERE id=?", (snapshot_id,)).fetchone()[0],
                             legacy)

    def test_notifications_explain_geometry_gate(self):
        with session(self.db) as con:
            p = self.edit(con, min_elevation_deg="81")
            e = deepcopy(self.fixtures["evt-2027-tc3-live"])
            denied = ingest_event(con, workspace_id=self.workspace, profile=p, event=e)
            self.assertEqual((denied["notifications"], denied["proposals"]), (1, 0))
            self.assertIn("最低仰角", list_notifications(con, self.workspace)[0]["body"])
            duplicate = ingest_event(con, workspace_id=self.workspace, profile=p, event=e)
            self.assertEqual(duplicate["status"], DUPLICATE)
            self.assertEqual(len(list_notifications(con, self.workspace)), 1)

    def test_low_snr_keeps_regular_event_for_operator_decision(self):
        with session(self.db) as con:
            p = self.edit(con, min_snr_db="100")
            result = ingest_event(con, workspace_id=self.workspace, profile=p, event=self.fixtures["evt-2027-tc3-live"])
            self.assertEqual((result["proposals"], result["ranking_mode"], result["feasibility_status"]),
                             (3, FEASIBILITY_URGENCY, NOMINAL))
            choices = list_proposals(con, self.workspace, event_id=result["event_id"])
            self.assertTrue(all(q["quality"]["snr_db"] < 100 for q in choices))
            self.assertTrue(all(q["status"] == ACTIVE and q["quality"]["status"] == INSUFFICIENT for q in choices))
            self.assertEqual(result["g_status"], KNOWN)
            body = list_notifications(con, self.workspace)[0]["body"]
            self.assertIn("100 dB", body)
            self.assertIn("G 估计为", body)

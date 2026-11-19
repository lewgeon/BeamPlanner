"""合成事件窗口在设备修订后的重评与历史保护。"""

from __future__ import annotations

from copy import deepcopy
import unittest

from tests.support import TempV2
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
    UTILITY,
)
from beamplanner.events import ingest_event, load_fixture_events, reassess_workspace_events
from beamplanner.storage import (
    get_event, get_target, latest_profile, list_audit, list_events, list_notifications, list_proposals, session,
)
from beamplanner.utils import json_dumps, json_loads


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

    def test_gates_and_restoration_keep_old_records_without_new_notifications(self):
        with session(self.db) as con:
            initial = list_events(con, self.workspace)
            self.assertEqual(len(initial), 2)
            old = set(p["id"] for p in list_proposals(con, self.workspace) if p["event_id"] and p["status"] == ACTIVE)
            self.assertEqual(len(old), 6)
            other = list_events(con, "ws-other")
            for changes, reason in (({"max_range_au": "0.01"}, "距离"),
                                    ({"min_elevation_deg": "89"}, "仰角"),
                                    ({"latitude_deg": "39"}, "站址"),
                                    ({"longitude_deg": "115"}, "站址"),
                                    ({"altitude_m": "101"}, "站址"),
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
            payload["event"]["nominal_window"].pop("distance_au")
            con.execute("UPDATE source_snapshots SET payload=? WHERE id=?", (json_dumps(payload), snap_id))
            con.commit()
            self.edit(con, frequency_ghz="10")
            affected = get_event(con, self.workspace, event["id"])["payload"]
            self.assertIn("几何", affected["assessment_note"])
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
            fixture["nominal_window"]["distance_au"] = json_loads("1e309", None)
            result = ingest_event(con, workspace_id=self.workspace, profile=latest_profile(con, self.workspace), event=fixture)
            self.assertEqual(result["proposals"], 0)
            con.commit()
            profile = self.edit(con, frequency_ghz="10")
            event = get_event(con, self.workspace, result["event_id"])["payload"]
            self.assertIsInstance(event["source_snapshot_id"], int)
            self.assertEqual(event["profile_version"], profile["identity"]["version"])
            self.assertIn("几何", event["assessment_note"])

    def test_notifications_explain_actual_gates_and_known_nominal_gain(self):
        with session(self.db) as con:
            p = self.edit(con, min_elevation_deg="81")
            e = deepcopy(self.fixtures["evt-2027-tc3-live"])
            denied = ingest_event(con, workspace_id=self.workspace, profile=p, event=e)
            self.assertEqual((denied["notifications"], denied["proposals"]), (1, 0))
            self.assertIn("最低仰角", list_notifications(con, self.workspace)[0]["body"])
            duplicate = ingest_event(con, workspace_id=self.workspace, profile=p, event=e)
            self.assertEqual(duplicate["status"], DUPLICATE)
            self.assertEqual(len(list_notifications(con, self.workspace)), 1)
            con.commit()
            p = self.edit(con)
            e.update(key="nominal-known", nominal_only=True, event_version=2)
            known = ingest_event(con, workspace_id=self.workspace, profile=p, event=e)
            self.assertEqual((known["ranking_mode"], known["g_status"]), (FEASIBILITY_URGENCY, KNOWN))
            body = list_notifications(con, self.workspace)[-1]["body"]
            self.assertIn("G 估计为", body)
            self.assertNotIn("G 不可用", body)

    def test_low_snr_keeps_regular_event_for_operator_decision(self):
        with session(self.db) as con:
            p = self.edit(con, min_snr_db="100")
            result = ingest_event(con, workspace_id=self.workspace, profile=p, event=self.fixtures["evt-2027-tc3-live"])
            self.assertEqual((result["proposals"], result["ranking_mode"], result["feasibility_status"]),
                             (3, FEASIBILITY_URGENCY, NOMINAL))
            choices = list_proposals(con, self.workspace, event_id=result["event_id"])
            self.assertTrue(all(q["quality"]["snr_db"] < 100 for q in choices))
            self.assertTrue(all(q["status"] == ACTIVE and q["quality"]["status"] == INSUFFICIENT for q in choices))
            self.assertIn("100 dB", list_notifications(con, self.workspace)[0]["body"])

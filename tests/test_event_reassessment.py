"""合成事件窗口在设备修订后的重评与历史保护。"""

from __future__ import annotations

from copy import deepcopy
import unittest

from tests.support import TempV2
from app.equipment_edit import save_equipment_edit
from app.equipment_fields import FIELDS
from beamplanner.events import ingest_event, load_fixture_events, reassess_workspace_events
from beamplanner.storage import (
    get_event, get_target, latest_profile, list_audit, list_events, list_notifications, list_proposals, session,
)
from beamplanner.utils import json_dumps, json_loads


class EventReassessmentTests(unittest.TestCase):
    def setUp(self):
        self.temp = TempV2(target_count=2)
        self.workspace = self.temp.settings.default_workspace
        self.db = self.temp.settings.db_path
        self.fixtures = {e["key"]: e for e in load_fixture_events(self.temp.settings.fixture_dir / "events.json")}
        with session(self.db) as con:
            profile = latest_profile(con, self.workspace)
            self.base_inputs = {f.name: f.input_value(profile) for f in FIELDS}

    def tearDown(self):
        self.temp.cleanup()

    def edit(self, con, **changes):
        base = latest_profile(con, self.workspace)["identity"]["version"]
        return save_equipment_edit(con, self.workspace, base, {**self.base_inputs, **changes}, self.temp.settings.demo_user)

    def test_gates_and_restoration_keep_old_records_without_new_notifications(self):
        with session(self.db) as con:
            initial = list_events(con, self.workspace)
            self.assertEqual(len(initial), 2)
            old = set(p["id"] for p in list_proposals(con, self.workspace) if p["event_id"] and p["status"] == "active")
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
                        self.assertEqual(event["ranking_mode"], "information_needed")
                        self.assertEqual(event["payload"]["proposal_ids"], [])
                        self.assertIn(reason, event["payload"]["assessment_note"])
                        self.assertEqual(event["payload"]["profile_version"], p["identity"]["version"])
                    self.assertFalse(any(prop["status"] == "active" for prop in list_proposals(con, self.workspace)))
            new = self.edit(con)
            proposals = list_proposals(con, self.workspace)
            active = {p["id"] for p in proposals if p["event_id"] and p["status"] == "active"}
            self.assertEqual(len(active), 6)
            self.assertFalse(old & active)
            self.assertTrue(all(p["status"] == "profile_changed" for p in proposals if p["id"] in old))
            for event in list_events(con, self.workspace):
                self.assertEqual(len(event["payload"]["proposal_ids"]), 3)
                self.assertTrue(set(event["payload"]["proposal_ids"]) <= active)
            audit_before = list_audit(con, self.workspace)
            reassess_workspace_events(con, self.workspace, new, "retry")
            self.assertEqual(list_audit(con, self.workspace), audit_before)
            self.assertEqual(list_events(con, "ws-other"), other)
            self.assertEqual(list_notifications(con, self.workspace), [])
            self.assertEqual(con.execute("select count(*) from source_snapshots where workspace_id=?", (self.workspace,)).fetchone()[0], 2)

    def test_legacy_snapshot_reassessment_never_revives_replaced_orbit_or_writes_target(self):
        with session(self.db) as con:
            ev = deepcopy(self.fixtures["evt-2027-qb2-update"])
            ev.pop("reference_station")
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
            self.assertEqual(stale["status"], "superseded")
            self.assertFalse(any(p["status"] == "active" for p in list_proposals(con, self.workspace, event_id=old["id"])))
            current = get_event(con, self.workspace, update_id)
            self.assertEqual(current["ranking_mode"], "utility")
            self.assertEqual(len(current["payload"]["proposal_ids"]), 1)
            self.assertEqual(get_target(con, "tgt-2027-qb2"), target)
            self.assertEqual(list_notifications(con, self.workspace), notification)
            older = deepcopy(self.fixtures["evt-2027-qb2-short-arc"])
            older["key"] = "out-of-order-discovery"
            late = ingest_event(con, workspace_id=self.workspace, profile=latest_profile(con, self.workspace), event=older)
            self.assertEqual((late["proposals"], late["notifications"]), (0, 0))
            self.assertEqual(get_event(con, self.workspace, late["event_id"])["status"], "superseded")
            self.assertEqual(get_target(con, "tgt-2027-qb2"), target)
            foreign = ingest_event(con, workspace_id="ws-other", profile=latest_profile(con, "ws-other"), event=older)
            self.assertEqual(foreign["proposals"], 3)
            self.assertEqual(get_target(con, "tgt-2027-qb2"), target)
            self.assertEqual(get_event(con, self.workspace, update_id)["status"], "active")

    def test_bad_source_snapshot_or_missing_geometry_blocks_only_affected_event(self):
        with session(self.db) as con:
            for idx, e in enumerate(list_events(con, self.workspace)):
                snap_id = e["payload"]["source_snapshot_id"]
                payload = json_loads(con.execute("SELECT payload FROM source_snapshots WHERE id=?", (snap_id,)).fetchone()[0], {})
                payload["event"]["nominal_window"].pop("distance_au")
                con.execute("UPDATE source_snapshots SET payload=? WHERE id=?", ("invalid JSON" if idx == 0 else json_dumps(payload), snap_id))
            con.commit()
            self.edit(con, frequency_ghz="10")
            events = list_events(con, self.workspace)
            self.assertEqual(len(events), 2)
            notes = [e["payload"]["assessment_note"] for e in events]
            self.assertTrue(any("缺少可追溯" in n for n in notes))
            self.assertTrue(any("几何" in n for n in notes))
            self.assertTrue(all(not e["payload"]["proposal_ids"] for e in events))

    def test_notifications_explain_actual_gates_and_known_nominal_gain(self):
        with session(self.db) as con:
            p = self.edit(con, min_elevation_deg="81")
            e = deepcopy(self.fixtures["evt-2027-tc3-live"])
            denied = ingest_event(con, workspace_id=self.workspace, profile=p, event=e)
            self.assertEqual((denied["notifications"], denied["proposals"]), (1, 0))
            self.assertIn("最低仰角", list_notifications(con, self.workspace)[0]["body"])
            duplicate = ingest_event(con, workspace_id=self.workspace, profile=p, event=e)
            self.assertEqual(duplicate["status"], "duplicate")
            self.assertEqual(len(list_notifications(con, self.workspace)), 1)
            con.commit()
            p = self.edit(con)
            e.update(key="nominal-known", nominal_only=True, event_version=2)
            known = ingest_event(con, workspace_id=self.workspace, profile=p, event=e)
            self.assertEqual((known["ranking_mode"], known["g_status"]), ("feasibility_urgency", "known"))
            body = list_notifications(con, self.workspace)[-1]["body"]
            self.assertIn("G 估计为", body)
            self.assertNotIn("G 不可用", body)

    def test_low_snr_keeps_regular_event_for_operator_decision(self):
        with session(self.db) as con:
            p = self.edit(con, min_snr_db="100")
            result = ingest_event(con, workspace_id=self.workspace, profile=p, event=self.fixtures["evt-2027-tc3-live"])
            self.assertEqual((result["proposals"], result["ranking_mode"], result["feasibility_status"]),
                             (3, "feasibility_urgency", "nominal"))
            choices = list_proposals(con, self.workspace, event_id=result["event_id"])
            self.assertTrue(all(q["quality"]["snr_db"] < 100 for q in choices))
            self.assertTrue(all(q["status"] == "active" and q["quality"]["status"] == "insufficient" for q in choices))
            self.assertIn("100 dB", list_notifications(con, self.workspace)[0]["body"])

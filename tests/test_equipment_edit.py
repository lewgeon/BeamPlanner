"""仿真设备的单位、授权、版本竞态与日程发布边界。"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import sqlite3
from threading import Barrier
import unittest
from unittest.mock import patch

from tests.support import PLANNING_FIXTURE_TIME, TempV2

from app.equipment_edit import save_equipment_edit
from app.equipment_fields import FIELDS, can_edit_equipment
from beamplanner_status import ACTIVE, PROFILE_CHANGED, READY
from beamplanner.schedule import confirm_preview, preview_proposal
from beamplanner.storage import (
    get_proposal, insert_proposals, latest_catalog, latest_profile, latest_schedule,
    list_audit, list_profiles, list_proposals, save_profile, session,
)


class EquipmentFieldTests(unittest.TestCase):
    def test_bounds_and_units_of_every_visible_field(self):
        for field in FIELDS:
            with self.subTest(field=field.name):
                self.assertEqual(field.parse({field.name: str(field.minimum)}), field.minimum * 10**field.exponent)
                self.assertEqual(field.parse({field.name: str(field.maximum)}), field.maximum * 10**field.exponent)
                for invalid in ("", "NaN", "+inf", "1_0", "no", str(field.minimum - 1), str(field.maximum + 1)):
                    with self.assertRaises(ValueError):
                        field.parse({field.name: invalid})
                with self.assertRaises(ValueError):
                    field.parse({})
                if field.integer:
                    with self.assertRaisesRegex(ValueError, "整数秒"):
                        field.parse({field.name: "3.5"})
                mid = (field.minimum + field.maximum) / 2
                if field.integer:
                    mid = int(mid)
                internal = field.parse({field.name: str(mid)})
                raw = field.input_value({field.group: {field.key: internal}})
                self.assertEqual(field.parse({field.name: raw}), internal)

    def test_permission_flags_must_explicitly_allow_simulated_equipment(self):
        identity = {"is_real_facility": False, "upload_allowed": True, "data_nature": "simulation"}
        profile = {"identity": identity}
        self.assertTrue(can_edit_equipment({"simulation": 1}, profile))
        self.assertFalse(can_edit_equipment({"simulation": 0}, profile))
        for key in identity:
            self.assertFalse(can_edit_equipment({"simulation": 1}, {"identity": {**identity, key: None}}))
        self.assertFalse(can_edit_equipment({"simulation": 1}, {"identity": {**identity, "is_real_facility": True}}))


class EquipmentSaveTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("beamplanner.schedule.utcnow", return_value=PLANNING_FIXTURE_TIME))
        self.temp = TempV2(target_count=2)
        self.settings = self.temp.settings
        self.workspace = self.temp.workspace
        self.actor = self.temp.user["id"]
        with session(self.settings.db_path) as con:
            self.profile = latest_profile(con, self.workspace)
        self.version = self.profile["identity"]["version"]
        self.form = {field.name: field.input_value(self.profile) for field in FIELDS}

    def tearDown(self):
        self.temp.cleanup()

    def save(self, con, changes=None, *, base=None, actor=None):
        return save_equipment_edit(con, self.workspace, base or self.version,
                                   {**self.form, **(changes or {})}, self.actor if actor is None else actor)

    def test_save_converts_units_preserves_history_and_schedule(self):
        with session(self.settings.db_path) as con:
            catalog = latest_catalog(con, self.workspace)
            schedule = latest_schedule(con, self.workspace)
            proposals = list_proposals(con, self.workspace)
            active = [p for p in proposals if p["status"] == ACTIVE]
            self.assertTrue(active)
            insert_proposals(con, [{**active[0], "id": "foreign", "workspace_id": "ws-other"}])
            con.commit()
            new = self.save(con, {"frequency_ghz": "9.55", "tx_power_kw": "1234", "bandwidth_mhz": "1.56"})
            self.assertEqual((new["radar"]["frequency_hz"], new["radar"]["tx_power_w"], new["radar"]["bandwidth_hz"]),
                             (9_550_000_000.0, 1_234_000.0, 1_560_000.0))
            self.assertEqual(new["survey"], self.profile["survey"])
            self.assertEqual(new["policy"], self.profile["policy"])
            self.assertEqual(list_profiles(con, self.workspace), [new, self.profile])
            self.assertEqual(latest_profile(con, self.workspace), new)
            self.assertEqual(latest_schedule(con, self.workspace), schedule)
            self.assertEqual(latest_catalog(con, self.workspace), catalog)
            past = {p["id"]: p["status"] for p in proposals}
            after = {p["id"]: p["status"] for p in list_proposals(con, self.workspace)}
            self.assertEqual({k: after[k] for k in past}, {k: (PROFILE_CHANGED if s == ACTIVE else s) for k, s in past.items()})
            new_ids = set(after) - set(past)
            self.assertTrue(new_ids)
            self.assertTrue(all(after[k] == ACTIVE for k in new_ids))
            self.assertEqual(get_proposal(con, "ws-other", "foreign")["status"], ACTIVE)
            self.assertEqual(list_audit(con, self.workspace)[0]["action"], "equipment_edited")
            self.assertEqual(list_audit(con, self.workspace)[0]["actor"], self.actor)

    def test_noop_invalid_and_unauthorized_do_not_invalidate(self):
        with session(self.settings.db_path) as con:
            original = list_proposals(con, self.workspace)
            self.assertTrue(any(p["status"] == ACTIVE for p in original))
            self.assertEqual(self.save(con), self.profile)
            with self.assertRaises(PermissionError):
                self.save(con, {"latitude_deg": "20"}, actor="user-b")
            for changes in ({"bandwidth_mhz": ""}, {"latitude_deg": "91"}, {"setup_seconds": "2.8"}):
                with self.assertRaises(ValueError):
                    self.save(con, changes)
            for key, value in (("is_real_facility", True), ("upload_allowed", False), ("data_nature", "measured")):
                save_profile(con, self.workspace, {**self.profile, "identity": {**self.profile["identity"], key: value}})
                con.commit()
                with self.assertRaises(PermissionError):
                    self.save(con, {"latitude_deg": "20"})
            save_profile(con, self.workspace, self.profile)
            con.execute("UPDATE workspaces SET simulation=0 WHERE id=?", (self.workspace,))
            con.commit()
            with self.assertRaises(PermissionError):
                self.save(con, {"latitude_deg": "20"})
            self.assertEqual(list_profiles(con, self.workspace), [self.profile])
            self.assertEqual(list_proposals(con, self.workspace), original)
            self.assertNotIn("equipment_edited", [a["action"] for a in list_audit(con, self.workspace)])

    def test_audit_failure_rolls_back_history_and_invalidation_and_can_retry(self):
        with session(self.settings.db_path) as con:
            original = list_proposals(con, self.workspace)
            con.execute("CREATE TRIGGER force_audit_failure BEFORE INSERT ON audit_log "
                        "BEGIN SELECT RAISE(ABORT, 'forced audit failure'); END")
            with self.assertRaisesRegex(sqlite3.IntegrityError, "forced audit failure"):
                self.save(con, {"setup_seconds": "60"})
            self.assertEqual(list_profiles(con, self.workspace), [self.profile])
            self.assertEqual(list_proposals(con, self.workspace), original)
            con.execute("DROP TRIGGER force_audit_failure")
            self.assertNotEqual(self.save(con, {"setup_seconds": "60"})["identity"]["version"], self.version)

    def test_concurrent_forms_allow_one_success_and_one_version_conflict(self):
        gate = Barrier(2)
        def worker(latitude):
            with session(self.settings.db_path) as con:
                gate.wait(timeout=10)
                try:
                    return self.save(con, {"latitude_deg": str(latitude)})["station"]["latitude_deg"]
                except ValueError as exc:
                    self.assertIn("版本已变化", str(exc))
                    return "conflict"
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(worker, (24, 37)))
        self.assertEqual(results.count("conflict"), 1)
        with session(self.settings.db_path) as con:
            versions = list_profiles(con, self.workspace)
            self.assertEqual(len(versions), 2)
            self.assertIn(versions[0]["station"]["latitude_deg"], results)
            self.assertEqual(versions[1], self.profile)

    def test_legacy_ready_preview_and_proposal_cannot_publish_after_edit(self):
        with session(self.settings.db_path) as con:
            base = latest_schedule(con, self.workspace)
            for candidate in list_proposals(con, self.workspace):
                if candidate["status"] != ACTIVE:
                    continue
                preview = preview_proposal(con, workspace_id=self.workspace, profile=self.profile,
                                           proposal=candidate, base_version=base, actor=self.actor)
                if preview["status"] == READY:
                    break
            else:
                self.fail("需要一条改动前可以确认的活跃方案")
            con.commit()
            new = self.save(con, {"frequency_ghz": "8"})
            with self.assertRaisesRegex(ValueError, "历史设备参数"):
                confirm_preview(con, workspace_id=self.workspace, profile=new, preview_id=preview["id"],
                                idempotency_key="stale-edit", actor=self.actor)
            invalid = get_proposal(con, self.workspace, candidate["id"])
            with self.assertRaisesRegex(ValueError, "设备参数已更新"):
                preview_proposal(con, workspace_id=self.workspace, profile=new, proposal=invalid,
                                 base_version=base, actor=self.actor)
            self.assertEqual(latest_schedule(con, self.workspace), base)

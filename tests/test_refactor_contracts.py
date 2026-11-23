from __future__ import annotations

import json
import re
import sqlite3
import unittest
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import tests.support  # noqa: F401

from beamplanner_status import (
    DUPLICATE,
    FEASIBILITY_URGENCY,
    INFORMATION_NEEDED,
    INSERTED,
)
from beamplanner.config import PROJECT_ROOT, load_equipment, load_settings
from beamplanner.demo import synthetic_target
from beamplanner.ephemeris import visibility
from beamplanner.events import ingest_event, reassess_workspace_events
from app.ui.format import target_label as display_target_label
from beamplanner.models import Window, target_label
from beamplanner.quality import assess_radar, prepare_physical
from beamplanner.utility import prepare_policy
from beamplanner.proposals import build_proposal, rank_proposals, setup_plan
from beamplanner.schedule import preview_proposal, validate_items
from beamplanner.storage import (
    SCHEMA, add_workspace_member, create_workspace, get_target, insert_proposals, latest_profile,
    list_events, save_profile, upsert_target,
)


TEMPLATE = PROJECT_ROOT / "configs" / "equipment_demo.toml"
FIELDS = (
    ("station", "altitude_m", "海拔"),
    ("station", "min_elevation_deg", "最低仰角"),
    ("station", "max_range_au", "名义距离上限"),
    ("constraints", "setup_seconds", "准备时间"),
    ("constraints", "max_continuous_seconds", "连续观测上限"),
    ("radar", "loss_db", "系统损耗"),
    ("radar", "min_snr_db", "信噪比门限"),
)


class RefactorContractTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        create_workspace(self.db, "station", "观测站", simulation=True)
        self.profile = load_equipment(TEMPLATE)
        self.target = synthetic_target(2)
        upsert_target(self.db, self.target)
        self.start = datetime(2027, 1, 1, tzinfo=timezone.utc)

    def build(self, profile):
        window = Window(self.start, self.start + timedelta(hours=1), 40.0, 0.1, 60)
        return build_proposal(workspace_id="station", profile=profile, target=self.target,
                              physical=prepare_physical(self.target["physical"]), policy=prepare_policy(profile["policy"]),
                              window=window, duration_s=300, catalog_version_id=None, now=self.start)

    def test_target_labels_agree_on_missing_names_and_preserve_literal_names(self):
        for name, expected in ((None, "未命名目标"), ("  ", "未命名目标"), ("tgt-a", "未命名目标"),
                               ("未命名目标", "未命名目标"), ("Ryugu", "Ryugu")):
            with self.subTest(name=name):
                self.assertEqual(target_label(name, "tgt-a"), expected)
                self.assertEqual(display_target_label(name, "tgt-a"), expected)
        self.assertEqual(target_label(None, "tgt-a", fallback="未命名任务"), "未命名任务")
        self.assertEqual(target_label("未命名目标", "tgt-a", fallback="未命名任务"), "未命名目标")

    def test_settings_distinguish_blank_from_an_explicit_value(self):
        with patch("beamplanner.config._read_dotenv"):
            with patch.dict("os.environ", {}, clear=True):
                baseline = load_settings()
            for blank in ("", "  "):
                with patch.dict("os.environ", dict.fromkeys(
                    ("BEAM_PORT", "BEAM_DB_PATH", "BEAM_EQUIPMENT_CONFIG",
                     "BEAM_FIXTURE_DIR"), blank
                ), clear=True):
                    self.assertEqual(load_settings(), baseline)
            with patch.dict("os.environ", {
                "BEAM_PORT": " 9000 ", "BEAM_DB_PATH": "other.db",
                "BEAM_EQUIPMENT_CONFIG": "other.toml", "BEAM_FIXTURE_DIR": "fixtures",
            }, clear=True):
                actual = load_settings()
            self.assertEqual((actual.port, actual.db_path, actual.equipment_path,
                              actual.fixture_dir),
                             (9000, PROJECT_ROOT / "other.db", PROJECT_ROOT / "other.toml",
                              PROJECT_ROOT / "fixtures"))

    def test_invalid_fields_fail_at_both_config_boundaries(self):
        with TemporaryDirectory() as temp:
            path = Path(temp) / "equipment.toml"
            source = TEMPLATE.read_text(encoding="utf-8")
            for group, key, label in FIELDS:
                for invalid in ('', 'true'):
                    with self.subTest(key=key, invalid=invalid):
                        replacement = f"{key} = {invalid}" if invalid else ""
                        path.write_text(re.sub(rf"^{key} = [^\n]*", replacement, source, flags=re.M),
                                        encoding="utf-8")
                        profile = deepcopy(self.profile)
                        if invalid:
                            profile[group][key] = True
                        else:
                            del profile[group][key]
                        with self.assertRaisesRegex(ValueError, label):
                            load_equipment(path)
                        with self.assertRaisesRegex(ValueError, label):
                            save_profile(self.db, "station", profile)

    def test_equipment_range_and_survey_fail_at_toml_and_database_boundaries(self):
        cases = (
            ("station", "latitude_deg", "91", 91), ("station", "longitude_deg", "-181", -181),
            ("station", "min_elevation_deg", "200", 200), ("station", "max_range_au", "-1", -1),
            ("radar", "frequency_hz", "0", 0), ("radar", "bandwidth_hz", "nan", float("nan")),
            ("constraints", "max_continuous_seconds", "0", 0),
            ("survey", "coarse_step_s", "0", 0), ("survey", "refine_step_s", "0", 0),
            ("survey", "max_targets", "0", 0), ("survey", "max_proposals", "0", 0),
            ("survey", "annual_end", '"2026-01-01T00:00:00Z"', "2026-01-01T00:00:00Z"),
        )
        save_profile(self.db, "station", self.profile)
        source = TEMPLATE.read_text(encoding="utf-8")
        with TemporaryDirectory() as temp:
            path = Path(temp) / "equipment.toml"
            for group, key, literal, value in cases:
                with self.subTest(key=key):
                    path.write_text(re.sub(rf"^{key} = [^\n]*", f"{key} = {literal}", source, flags=re.M), encoding="utf-8")
                    with self.assertRaisesRegex(ValueError, key):
                        load_equipment(path)
                    profile = deepcopy(self.profile)
                    profile[group][key] = value
                    self.db.execute("UPDATE equipment_profiles SET payload=?", (json.dumps(profile),))
                    with self.assertRaisesRegex(ValueError, key):
                        latest_profile(self.db, "station")

    def test_missing_locked_is_not_treated_as_an_unlocked_reservation(self):
        task = {"id": "task", "kind": "task", "start_utc": "2027-01-01T00:00:00Z",
                "end_utc": "2027-01-01T00:01:00Z", "label": "观测"}
        reservation = {**task, "id": "reservation", "kind": "reservation"}
        with self.assertRaisesRegex(KeyError, "locked"):
            validate_items([task, reservation], self.profile)
        self.assertTrue(validate_items([task, {**reservation, "locked": False}], self.profile)["ok"])

    def test_profile_read_distinguishes_absent_invalid_and_zero(self):
        self.assertIsNone(latest_profile(self.db, "station"))
        self.profile["station"]["altitude_m"] = 0
        self.profile["constraints"]["setup_seconds"] = 0
        save_profile(self.db, "station", self.profile)
        self.assertEqual(latest_profile(self.db, "station"), self.profile)
        self.profile["constraints"]["setup_seconds"] = 0.5
        with self.assertRaisesRegex(ValueError, "整数秒"):
            save_profile(self.db, "station", self.profile)
        self.profile["constraints"]["setup_seconds"] = 0
        del self.profile["station"]["altitude_m"]
        self.db.execute("UPDATE equipment_profiles SET payload = ?", (json.dumps(self.profile),))
        with self.assertRaisesRegex(ValueError, "海拔"):
            latest_profile(self.db, "station")
        self.db.execute("UPDATE equipment_profiles SET payload = '{'")
        with self.assertRaisesRegex(ValueError, "JSON"):
            latest_profile(self.db, "station")

    def test_calculation_reports_exact_missing_field(self):
        for group, key, _label in FIELDS:
            profile = deepcopy(self.profile)
            del profile[group][key]
            with self.subTest(key=key):
                with self.assertRaises(KeyError) as error:
                    if group == "station":
                        visibility(self.start, self.target, profile)
                    elif key == "setup_seconds":
                        setup_plan(profile, self.target)
                    else:
                        self.build(profile)
                self.assertEqual(error.exception.args, (key,))
                if key == "setup_seconds":
                    with self.assertRaises(KeyError) as error:
                        self.build(profile)
                    self.assertEqual(error.exception.args, (key,))
        proposal = self.build(self.profile)
        del self.profile["constraints"]["max_continuous_seconds"]
        for run in (
            lambda: validate_items([], self.profile),
            lambda: preview_proposal(self.db, workspace_id="station", profile=self.profile,
                                     proposal=proposal, base_version={"items": []}, actor="tester",
                                     now=self.start - timedelta(hours=1)),
        ):
            with self.assertRaises(KeyError) as error:
                run()
            self.assertEqual(error.exception.args, ("max_continuous_seconds",))

    def test_new_proposal_requires_both_setup_fields(self):
        self.profile["constraints"]["setup_seconds"] = 0
        proposal = self.build(self.profile)
        for key in ("setup_seconds", "setup_scope"):
            with self.subTest(key=key):
                incomplete = dict(proposal)
                del incomplete[key]
                with self.assertRaises(KeyError) as error:
                    insert_proposals(self.db, [incomplete])
                self.assertEqual(error.exception.args, (key,))
                self.assertEqual(self.db.execute("SELECT count(*) FROM proposals").fetchone()[0], 0)
        insert_proposals(self.db, [proposal])
        self.assertEqual(self.db.execute("SELECT setup_seconds FROM proposals").fetchone()[0], 0)

    def test_proposal_schedule_requires_preparation_fields(self):
        item = {"id": "planned", "kind": "proposal", "start_utc": "2027-01-01T00:00:00Z",
                "end_utc": "2027-01-01T00:05:00Z", "setup_seconds": 0, "setup_scope": "window"}
        self.assertTrue(validate_items([item], self.profile)["ok"])
        for field in ("setup_seconds", "setup_scope"):
            sparse = {key: value for key, value in item.items() if key != field}
            violation, = validate_items([sparse], self.profile)["violations"]
            self.assertEqual(violation["code"], "invalid_setup")
            self.assertIn(field, violation["message"])
        columns = {row["name"]: row for row in self.db.execute("PRAGMA table_info(proposals)")}
        for field in ("setup_seconds", "setup_scope"):
            self.assertEqual(columns[field]["notnull"], 1)
            self.assertIsNone(columns[field]["dflt_value"])

    def test_radar_distinguishes_zero_from_missing_and_preserves_numeric_strings(self):
        radar = {**self.profile["radar"], "loss_db": 0, "min_snr_db": 0}
        params = {"range_au": .01, "duration_s": 300, "radar": radar}
        good = assess_radar(**params, physical=prepare_physical({"diameter_km": .15, "albedo": .3}))
        self.assertEqual(good, assess_radar(**params, physical=prepare_physical({"diameter_km": ".15", "albedo": ".3"})))
        self.assertEqual(good[0]["min_snr_db"], 0)
        self.assertIsNotNone(good[1])
        for albedo, expected in ((0, "SNR 非正"), (None, "目标反照率未知")):
            result, covariance = assess_radar(**params, physical=prepare_physical({"diameter_km": .15, "albedo": albedo}))
            self.assertEqual(result["missing"], [expected])
            self.assertIsNone(covariance)

    def test_rank_deadline_orders_dates_then_unknown_and_uses_duration_to_break_ties(self):
        rows = [{"id": name, "target_id": "target", "ranking_mode": FEASIBILITY_URGENCY,
                 "duration_s": duration, "expires_at": expires}
                for name, duration, expires in (("unknown", 300, None), ("bad", 300, "no-date"),
                    ("short", 300, "2027-01-01T00:00:00Z"), ("long", 900, "2027-01-01T00:00:00Z"),
                    ("later", 1800, "2027-01-02T00:00:00Z"))]
        self.assertEqual([row["id"] for row in rank_proposals(rows)[FEASIBILITY_URGENCY]],
                         ["long", "short", "later", "bad", "unknown"])

    def test_event_version_respects_the_storage_integer_boundary(self):
        for invalid in (-(2**63) - 1, 2**63):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(ValueError, "event_version.*整数范围"):
                ingest_event(self.db, workspace_id="station", profile=self.profile, backfill=True,
                             event={"key": "edge", "event_version": invalid})
        for valid in (-(2**63), 2**63 - 1):
            result = ingest_event(self.db, workspace_id="station", profile=self.profile, backfill=True,
                                  event={"key": "edge", "event_version": valid})
            self.assertEqual(result["status"], INSERTED)
        self.assertEqual({e["event_version"] for e in list_events(self.db, "station")}, {-(2**63), 2**63 - 1})

    def test_event_versions_dedupe_as_integers_and_keep_raw_evidence(self):
        kwargs = dict(workspace_id="station", profile=self.profile, backfill=True)
        first = ingest_event(self.db, **kwargs, event={"key": "review", "event_version": "01"})
        again = ingest_event(self.db, **kwargs, event={"key": "review", "event_version": 1})
        self.assertEqual((again["status"], again["event_id"]), (DUPLICATE, first["event_id"]))
        event, = list_events(self.db, "station")
        self.assertEqual(event["event_version"], 1)
        self.assertEqual(json.loads(event["dedupe_key"]), ["fixture", "review", 1])
        snapshot = self.db.execute("SELECT payload FROM source_snapshots").fetchone()
        self.assertEqual(json.loads(snapshot[0])["event"]["event_version"], "01")

    def test_event_keys_keep_colons_inside_their_fields(self):
        kwargs = dict(workspace_id="station", profile=self.profile)
        inputs = ({"source": "fixture:a", "key": "1"}, {"source": "fixture", "key": "a:1"})
        results = [ingest_event(self.db, **kwargs, event=event) for event in inputs]
        self.assertEqual([result["status"] for result in results], ["inserted", "inserted"])
        self.assertEqual([result["notifications"] for result in results], [1, 1])
        self.assertNotEqual(results[0]["event_id"], results[1]["event_id"])
        self.assertCountEqual([json.loads(row["dedupe_key"]) for row in list_events(self.db, "station")],
                              [["fixture:a", "1", 1], ["fixture", "a:1", 1]])
        for event, first in zip(inputs, results):
            again = ingest_event(self.db, **kwargs, event={**event, "event_version": "01"})
            self.assertEqual((again["status"], again["event_id"], again["notifications"]),
                             ("duplicate", first["event_id"], 0))

    def test_nominal_window_requires_explicit_station_and_positive_integer_step(self):
        kwargs = dict(workspace_id="station", profile=self.profile, backfill=True)
        coordinates = {key: self.profile["station"][key] for key in ("latitude_deg", "longitude_deg", "altitude_m")}
        window = {"start_utc": "2027-01-15T09:00:00Z", "end_utc": "2027-01-15T10:00:00Z",
                  "distance_au": 0.01, "max_elevation_deg": 60, "step_s": 3600}
        event = {"key": "nominal", "target": self.target, "nominal_window": window, "reference_station": coordinates}
        for override, field in (
            ({"reference_station": None}, "reference_station"),
            ({"reference_station": {}}, "reference_station.latitude_deg"),
            ({"nominal_window": {key: value for key, value in window.items() if key != "step_s"}}, "step_s"),
            ({"nominal_window": {**window, "step_s": 0}}, "step_s"),
            ({"nominal_window": {**window, "step_s": 1.5}}, "step_s"),
        ):
            with self.subTest(override=override), self.assertRaisesRegex(ValueError, field):
                ingest_event(self.db, **kwargs, event={**event, **override})
        self.assertEqual(self.db.execute("SELECT count(*) FROM source_snapshots").fetchone()[0], 0)
        complete = ingest_event(self.db, **kwargs, event=event)
        self.assertGreater(complete["proposals"], 0)
        incomplete = ingest_event(self.db, **kwargs, event={"key": "no-window", "nominal_window": None,
                                                             "target": {**self.target, "id": "other-target",
                                                                        "canonical_id": "other-target"}})
        self.assertEqual((incomplete["status"], incomplete["ranking_mode"], incomplete["proposals"]),
                         (INSERTED, INFORMATION_NEEDED, 0))

    def test_noncanonical_stored_event_key_blocks_import_and_replay(self):
        kwargs = dict(workspace_id="station", profile=self.profile, backfill=True)
        first = ingest_event(self.db, **kwargs, event={"key": "review", "event_version": 1})
        for old_version, suffix, version, message in ((1, "1", 1, "请重建旧业务数据"), (1, "01", 1, "请重建旧业务数据"), ("1_0", "1_0", 10, "非整数版本")):
            with self.subTest(old_version=old_version, suffix=suffix):
                key = f"fixture:review:{suffix}"
                self.db.execute("UPDATE events SET dedupe_key = ?, event_version = ?", (key, old_version))
                for operation in (
                    lambda: ingest_event(self.db, **kwargs, event={"key": "review", "event_version": version}),
                    lambda: reassess_workspace_events(self.db, "station", self.profile, "test"),
                ):
                    with self.assertRaisesRegex(ValueError, rf"{first['event_id']}.*{key}.*{message}"):
                        operation()
        self.assertEqual(self.db.execute("SELECT count(*) FROM events").fetchone()[0], 1)
        self.assertEqual(self.db.execute("SELECT count(*) FROM source_snapshots").fetchone()[0], 1)

    def test_target_read_distinguishes_absent_empty_and_invalid_data(self):
        self.assertIsNone(get_target(self.db, "absent"))
        self.db.execute("UPDATE targets SET physical='{}' WHERE id=?", (self.target["id"],))
        self.assertEqual(get_target(self.db, self.target["id"])["physical"], {})
        for invalid in ("{", "[]", "null"):
            self.db.execute("UPDATE targets SET physical=? WHERE id=?", (invalid, self.target["id"]))
            with self.assertRaisesRegex(ValueError, "physical"):
                get_target(self.db, self.target["id"])

    def test_membership_requires_an_explicit_current_role(self):
        self.assertIsNone(self.db.execute("SELECT role FROM workspace_members").fetchone())
        with self.assertRaises(TypeError):
            add_workspace_member(self.db, "station", "u")
        with self.assertRaises(ValueError):
            add_workspace_member(self.db, "station", "u", role="researcher")
        add_workspace_member(self.db, "station", "u", role="member")
        self.assertEqual(self.db.execute("SELECT role FROM workspace_members").fetchone()[0], "member")

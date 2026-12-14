"""JPL CAD/SBDB 真实响应解析与 J2000 换算。"""

import json
import unittest
from http.client import IncompleteRead
from pathlib import Path
from unittest.mock import patch

from tests.support import ROOT  # noqa: F401

from app.ui.pages.proposal import _source_note
from beamplanner.sources import (
    fetch_json,
    j2000_mean_anomaly,
    parse_cad_response,
    parse_cad_rows,
    parse_sbdb_target,
)

SBDB_PAYLOAD = {
    "object": {"des": "2004 XO29", "fullname": "(2004 XO29)", "orbit_id": "19", "orbit_class": {"name": "Apollo"}},
    "orbit": {
        "epoch": "2461200.5",
        "elements": [
            {"name": "e", "value": ".6720552198542004"},
            {"name": "a", "value": "1.233471970478897"},
            {"name": "i", "value": "21.6664650186664"},
            {"name": "om", "value": "80.68110610851016"},
            {"name": "w", "value": "145.1435537841556"},
            {"name": "ma", "value": "175.1841906946912"},
            {"name": "per", "value": "500.3712569448231"},
            {"name": "tp", "value": "2460957.007961958988"},
        ],
    },
    "phys_par": [{"name": "H", "value": "20.97"}],
}

CAD_PAYLOAD = {
    "fields": ["des", "orbit_id", "jd", "cd", "dist", "v_rel", "h", "diameter", "fullname"],
    "data": [
        ["2004 XO29", "19", "2461406.677959061", "2027-Jan-01 04:16", "0.190008", "26.68", "20.97", None, "(2004 XO29)"],
        ["2004 XO29", "19", "2461500.0", "2027-Apr-01 00:00", "0.100000", "30.00", "20.97", 0.2, "(2004 XO29)"],
        ["2008 BX2", "22", "2461407.106947581", "2027-Jan-01 14:34", "0.110941", "12.69", "23.6", None, "(2008 BX2)"],
    ],
}


FIXTURE_DIR = Path(__file__).resolve().parent / "fixtures" / "jpl"


class FixtureTests(unittest.TestCase):
    def manifest(self):
        return json.loads((FIXTURE_DIR / "manifest.json").read_text(encoding="utf-8"))

    def test_manifest_covers_acceptance_samples_and_baseline(self):
        manifest = self.manifest()
        for designation in ("218017", "7341", "462238", "2020 LV"):
            self.assertIn(designation, manifest["samples"])
        self.assertEqual(len(manifest["baseline_targets"]), 10)
        self.assertTrue((FIXTURE_DIR / "cad_2027.json").is_file())
        self.assertTrue((FIXTURE_DIR / "profile_demo1.json").is_file())

    def test_218017_reference_windows_match_manifest(self):
        sample = self.manifest()["samples"]["218017"]
        self.assertTrue(sample["window_15"]["window_start_utc"].startswith("2027-04-10T17:43:37"))
        self.assertAlmostEqual(sample["window_15"]["min_range_au"], 0.158477, places=5)
        self.assertTrue(sample["window_20"]["window_start_utc"].startswith("2027-04-14T17:02:37"))

    def test_7341_same_and_next_day_windows(self):
        sample = self.manifest()["samples"]["7341"]
        self.assertTrue(sample["window_15_same_day"]["window_start_utc"].startswith("2027-01-22T01:40:58"))
        self.assertTrue(sample["window_15_next_day"]["window_start_utc"].startswith("2027-01-23T01:45:58"))

    def test_462238_requires_expanded_window(self):
        sample = self.manifest()["samples"]["462238"]
        self.assertNotIn("window_15", sample)
        self.assertTrue(sample["window_15_expanded"]["window_start_utc"].startswith("2027-04-09T01:17:22"))
        self.assertAlmostEqual(sample["window_15_expanded"]["min_range_au"], 0.217732, places=5)

    def test_2020_lv_keeps_both_close_approach_rows(self):
        rows = self.manifest()["samples"]["2020 LV"]["cad_rows"]
        self.assertEqual(len(rows), 2)
        self.assertAlmostEqual(rows[0]["distance_au"], 0.172552, places=5)
        self.assertAlmostEqual(rows[1]["distance_au"], 0.022706, places=5)


class RealSourceTests(unittest.TestCase):
    def test_fetch_json_reports_incomplete_http_body(self):
        with patch("beamplanner.sources.urllib.request.urlopen") as opener:
            response = opener.return_value.__enter__.return_value
            response.read.side_effect = IncompleteRead(b'{"count":', 6)
            with self.assertRaisesRegex(ValueError, "响应未完整接收"):
                fetch_json("https://example.invalid/cad")

    def test_cad_success_with_no_rows_needs_no_column_definitions(self):
        self.assertEqual(parse_cad_response({"count": 0}), (0, []))
        self.assertEqual(parse_cad_response({"count": 0, "data": []}), (0, []))

    def test_j2000_mean_anomaly_matches_period_conversion(self):
        value = j2000_mean_anomaly(175.1841906946912, 2461200.5, 500.3712569448231)
        self.assertAlmostEqual(value, 68.382288, places=6)

    def test_parse_sbdb_target_maps_elements_and_missing_physical(self):
        target = parse_sbdb_target(
            SBDB_PAYLOAD, designation="2004 XO29", snapshot_id=7, source_url="https://example.invalid")
        self.assertEqual(target["id"][:4], "tgt-")
        self.assertEqual(target["orbit_version"], "jpl-19")
        self.assertAlmostEqual(target["elements"]["mean_anomaly_deg"], 68.382288, places=6)
        self.assertAlmostEqual(target["elements"]["a_au"], 1.233471970478897, places=12)
        self.assertIsNone(target["physical"]["diameter_km"])
        self.assertIsNone(target["physical"]["albedo"])
        self.assertFalse(target["is_synthetic"])
        self.assertEqual(target["source_snapshot_id"], 7)
        self.assertLess(abs(target["period_delta_days"]), 1.0)

    def test_parse_cad_rows_chooses_closest_approach_per_designation(self):
        rows = parse_cad_rows(CAD_PAYLOAD)
        self.assertEqual([row["designation"] for row in rows], ["2004 XO29", "2008 BX2"])
        self.assertAlmostEqual(rows[0]["distance_au"], 0.1)
        self.assertAlmostEqual(rows[0]["tdb_jd"], 2461500.0)
        self.assertAlmostEqual(rows[0]["diameter_km"], 0.2)

    def test_parse_sbdb_missing_elements_raises(self):
        payload = {**SBDB_PAYLOAD, "orbit": {"epoch": "2461200.5", "elements": []}}
        with self.assertRaises(ValueError) as raised:
            parse_sbdb_target(payload, designation="x", snapshot_id=1, source_url="u")
        self.assertIn("a", str(raised.exception))

    def test_parse_cad_missing_field_raises(self):
        with self.assertRaises(ValueError) as raised:
            parse_cad_rows({"fields": ["des"], "data": [["x"]]})
        self.assertIn("jd", str(raised.exception))

    def test_source_note_shows_urls_hash_and_local_boundary(self):
        html = _source_note({"proposal_source_refs": {
            "cad_url": "https://example.invalid/cad",
            "sbdb_url": "https://example.invalid/sbdb",
            "sbdb_sha256": "abcdef1234567890",
            "sbdb_fetched_at": "2026-12-03T00:00:00+00:00",
        }})
        self.assertIn("来源数据：JPL CAD/SBDB", html)
        self.assertIn("https://example.invalid/cad", html)
        self.assertIn("https://example.invalid/sbdb", html)
        self.assertIn("abcdef123456", html)


if __name__ == "__main__":
    unittest.main()

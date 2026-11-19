"""设备档案以已载入配置作为剖面、单位和版本的唯一来源。"""

import math
import re
import unittest
from html.parser import HTMLParser

from app.equipment_fields import FIELDS
from app.ui.pages.equipment import render


def equipment_page(angle, **sections):
    identity = {key: sections.pop(key) for key in ("id", "name", "version", "data_nature", "provenance") if key in sections}
    profile = {"identity": identity, "station": {"min_elevation_deg": angle}, **sections}
    return render({"profile": profile, "workspace": {"id": "site / one"}})


class EquipmentFileTests(unittest.TestCase):
    def test_plotted_elevation_matches_threshold_including_edges(self):
        tips = set()
        for degrees in (0, 15, 30, 60, 90):
            with self.subTest(degrees=degrees):
                page = equipment_page(degrees)
                path = re.search(r'class="eq-plot__limit" d="M([\d.]+) ([\d.]+) L192 150 L([\d.]+) ([\d.]+)"', page)
                self.assertIsNotNone(path)
                left, y1, right, y2 = map(float, path.groups())
                tips.add((right, y2))
                self.assertAlmostEqual(192 - left, right - 192, places=2)
                self.assertEqual(y1, y2)
                actual_angle = math.degrees(math.atan2(150 - y2, right - 192))
                self.assertAlmostEqual(actual_angle, degrees, delta=0.01)
        self.assertEqual(len(tips), 5)

    def test_unplottable_thresholds_do_not_invent_a_diagram(self):
        for angle in (None, "", 91, -2, float("nan"), "<script>"):
            with self.subTest(angle=angle):
                page = equipment_page(angle)
                self.assertIn("eq-chart-empty", page)
                self.assertNotIn('class="eq-plot"', page)
                self.assertNotIn("<script>", page)

    def test_profile_units_and_workspace_link(self):
        page = equipment_page(0, radar={"frequency_hz": 8560000000, "tx_power_w": 1250},
                              name="站点 <A>", version="release<2")
        self.assertIn("8.56 GHz", page)
        self.assertIn("1.25 kW", page)
        self.assertIn("站点 &lt;A&gt;", page)
        self.assertIn("release&lt;2", page)
        self.assertIn("workspace=site+%2F+one&amp;tab=catalog", page)
        self.assertNotIn("— GHz", page)

    def test_missing_profile_shows_creation_route_without_fake_limits(self):
        page = render({"profile": None, "workspace": {"id": "site-one", "name": "观测站"}, "csrf": "sample-token"})
        self.assertIn('action="/actions/equipment_create"', page)
        fields = _FormFields(page).inputs
        self.assertEqual(fields["frequency_ghz"]["value"], "")
        self.assertEqual(fields["frequency_ghz"]["data-example"], "8.56")
        self.assertIn("创建设备配置", page)
        self.assertNotIn("eq-plot__limit", page)


class _FormFields(HTMLParser):
    def __init__(self, page):
        super().__init__()
        self.inputs = {}
        self.buttons = []
        self.feed(page)

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        if tag == "input":
            self.inputs[attributes["name"]] = attributes
        if tag == "button":
            self.buttons.append(attributes)


class EquipmentEditUITests(unittest.TestCase):
    def setUp(self):
        self.context = {
            "workspace": {"id": "site-one", "name": "观测站", "simulation": 1},
            "csrf": "sample-token",
            "profile": {
                "identity": {
                    "id": "radar-one", "name": "合成雷达", "version": "initial",
                    "data_nature": "simulation", "upload_allowed": True, "is_real_facility": False,
                },
                "radar": {"frequency_hz": 8_560_000_000, "tx_power_w": 1_000_000},
            },
            "edit_equipment": True,
        }

    def test_prefill_converted_values_and_form_scope(self):
        ctx = self.context
        self.assertIn("&amp;edit=1", render({**ctx, "edit_equipment": False}))
        page = render(ctx)
        fields = _FormFields(page).inputs
        self.assertIn('method="post" action="/actions/update_equipment"', page)
        self.assertEqual(set(fields), {"csrf", "workspace", "base_version"} | {f.name for f in FIELDS})
        self.assertEqual(fields["csrf"]["value"], "sample-token")
        self.assertEqual(fields["workspace"]["value"], "site-one")
        self.assertEqual(fields["base_version"]["value"], "initial")
        self.assertEqual(fields["frequency_ghz"]["value"], "8.56")
        self.assertEqual(fields["tx_power_kw"]["value"], "1000")
        self.assertEqual(fields["latitude_deg"]["inputmode"], "decimal")
        self.assertEqual(fields["setup_seconds"]["inputmode"], "numeric")
        self.assertNotIn(" 至 ", page)
        for field in FIELDS:
            self.assertEqual(fields[field.name]["aria-describedby"], f"eq-{field.name}-unit")
            self.assertNotIn("placeholder", fields[field.name])
            self.assertNotIn("title", fields[field.name])

    def test_rejected_values_stay_visible_and_are_escaped(self):
        draft = {"base_version": "initial", "latitude_deg": 'bad"><script>', "longitude_deg": ""}
        page = render({**self.context, "equipment_draft": draft, "equipment_error": "纬度需要有限数值",
                       "equipment_field_errors": {"latitude_deg": "纬度需要有限数值"}})
        form = _FormFields(page)
        self.assertEqual(form.inputs["latitude_deg"]["value"], draft["latitude_deg"])
        self.assertEqual(form.inputs["latitude_deg"]["type"], "text")
        self.assertEqual(form.inputs["latitude_deg"]["aria-invalid"], "true")
        self.assertEqual(form.inputs["longitude_deg"]["value"], "")
        self.assertEqual(form.inputs["frequency_ghz"]["value"], "")
        self.assertNotIn("<script>", page)
        self.assertNotIn("disabled", form.buttons[0])

    def test_stale_or_absent_version_requires_reload(self):
        for draft in ({"base_version": "old"}, {}):
            with self.subTest(draft=draft):
                page = render({**self.context, "equipment_draft": draft, "equipment_error": "设备配置版本已变化"})
                form = _FormFields(page)
                self.assertEqual(form.inputs["base_version"]["value"], draft.get("base_version", ""))
                self.assertIn("重新载入当前配置", page)
                self.assertIn("disabled", form.buttons[0])

    def test_direct_edit_link_only_works_for_editable_simulation_profiles(self):
        for patch in ({"workspace": {**self.context["workspace"], "simulation": 0}},
                      {"profile": {**self.context["profile"], "identity": {**self.context["profile"]["identity"], "is_real_facility": True}}},
                      {"profile": {**self.context["profile"], "identity": {**self.context["profile"]["identity"], "upload_allowed": False}}},
                      {"profile": None}):
            with self.subTest(patch=patch):
                page = render({**self.context, **patch})
                self.assertNotIn("/actions/update_equipment", page)
                self.assertNotIn("&amp;edit=1", page)

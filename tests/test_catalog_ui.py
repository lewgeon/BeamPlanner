"""验证年历、UTC 月份筛选和分页在同一目录快照上工作。"""

from __future__ import annotations

import unittest
from urllib.parse import parse_qs, urlsplit

from tests.test_ui_workbench import _Doc
from app.server import _catalog_filters
from beamplanner_status import FEASIBILITY_URGENCY, INFORMATION_NEEDED, INSUFFICIENT, KNOWN, QUALIFIED, UNKNOWN, UTILITY
from app.ui.pages.catalog import render
from app.ui.pages.proposal import render as render_proposal


def window(target_id, name, start, end):
    return {"target_id": target_id, "target_name": name, "start_utc": start, "end_utc": end}


class CatalogViewTests(unittest.TestCase):
    def setUp(self):
        # UTC 1 月末两个粗筛窗口，UTC 2 月 29 日一个。第一项的输入时区为 UTC+8。
        self.windows = [
            window("t-a", "Alpha", "2028-02-01T07:30:00+08:00", "2028-02-01T01:00:00Z"),
            window("t-a", "Alpha", "2028-01-31T20:00:00Z", "2028-02-01T00:00:00Z"),
            window("t-b", "Beta", "2028-02-29T10:00:00Z", "2028-02-29T16:00:00Z"),
        ]
        items = [{**self.windows[0], "id": f"p-{i:02d}", "ranking_mode": UTILITY,
                  "g_status": KNOWN, "g_nats": 0., "u_value": 0.} for i in range(12)]
        for i, track in enumerate((FEASIBILITY_URGENCY, INFORMATION_NEEDED)):
            items.append({**self.windows[2], "id": f"secondary-{i}", "ranking_mode": track})
        self.catalog = {"id": "c-a", "target_count": 3, "n_visible": 2, "opportunity_count": 3,
                        "opportunities": self.windows,
                        "coverage": {"full_windows": True, "target_revisions": {},
                                     "range_start": "2028-01-15T00:00:00Z",
                                     "range_end": "2028-03-01T00:00:00Z"}}
        self.ctx = {"catalog": self.catalog, "workspace": {"id": "w-1"}, "catalogs": [self.catalog],
                    "proposals": items, "profile": {"identity": {"id": "eq-1"}}, "csrf": "test",
                    **_catalog_filters(self.catalog, {})}

    def page(self, **query):
        return _Doc(render({**self.ctx, **query}))

    @staticmethod
    def results(doc):
        return doc.by_id("catalog-results")[0]

    def test_month_navigation_selects_leap_month_and_preserves_snapshot(self):
        doc = self.page(view="windows")
        months = doc.by_class("cat-month")
        self.assertEqual([n.attrs["aria-label"] for n in months], [
            "2028 年 1 月，按月查看窗口", "2028 年 2 月，按月查看窗口"])
        query = parse_qs(urlsplit(months[1].attrs["href"]).query)
        self.assertEqual(query, {"tab": ["catalog"], "month": ["2028-02"], "catalog": ["c-a"],
                                 "workspace": ["w-1"], "view": ["windows"]})

    def test_month_search_and_raw_window_records_ignore_legacy_track(self):
        candidates = self.results(self.page(month="2028-02", q="beTa", track=FEASIBILITY_URGENCY, view="proposals"))
        links = [n.attrs.get("href") or "" for n in candidates.walk() if n.tag == "a"]
        self.assertTrue(any("proposal=secondary-0" in url for url in links))
        self.assertTrue(any("proposal=secondary-1" in url for url in links))
        self.assertFalse(any("track=" in url or "proposal=p-" in url for url in links))
        self.assertIn("效用 U", candidates.deep_text())
        self.assertIn("目标、时长", candidates.deep_text())
        january = self.results(self.page(month="2028-01", view="windows"))
        self.assertIn("Alpha", january.deep_text())
        self.assertNotIn("Beta", january.deep_text())
        self.assertIn("共 2 条", january.deep_text())
        empty = self.results(self.page(month="2028-02", q="Alpha", view="proposals"))
        self.assertIn("没有符合条件的记录", empty.deep_text())
        self.assertIn("清除筛选", empty.deep_text())

    def test_full_catalog_counts_actual_days_and_waits_from_the_selected_day(self):
        self.windows.extend([
            window("t-a", "Alpha", "2028-02-04T10:00:00Z", "2028-02-05T00:00:00Z"),
            window("t-b", "Beta", "2028-02-01T09:00:00Z", "2028-02-01T10:00:00Z"),
        ])
        self.catalog["opportunity_count"] = len(self.windows)

        def select(target, day):
            return self.page(**_catalog_filters(self.catalog, {"target": [target], "day": [day], "view": ["windows"]}))

        alpha = select("t-a", "2028-01-31")
        self.assertIn("错过所选日，需等待 1 天", alpha.text())
        self.assertIn("Alpha · 3/46 日", alpha.text())
        periods = alpha.by_class("cat-coverage-periods")[0]
        self.assertEqual([n.deep_text() for n in periods.walk() if n.tag == "li"],
                         ["2028-01-31 至 2028-02-01", "2028-02-04"])
        clear = next(n.attrs["href"] for n in alpha.by_class("cat-clear"))
        self.assertNotIn("target", parse_qs(urlsplit(clear).query))

        day_after_midnight = select("t-a", "2028-02-01")
        self.assertIn("错过所选日，需等待 3 天", day_after_midnight.text())
        self.assertIn("共 1 条", self.results(day_after_midnight).deep_text())
        self.assertIn("2028-01-31", self.results(day_after_midnight).deep_text())
        self.assertIn("错过所选日，需等待 28 天", select("t-b", "2028-02-01").text())

        beta = select("t-b", "2028-02-29")
        self.assertIn("等待时间未知。目录搜索截至 2028-02-29 UTC", beta.text())
        self.assertNotIn("Alpha", self.results(beta).deep_text())

        for window_row in self.windows:
            window_row["target_name"] = None
        choices = [n.deep_text() for n in select("t-a", "2028-01-31").tags("option")]
        self.assertIn("未命名目标（t-a） · 3/46 日", choices)
        self.assertIn("未命名目标（t-b） · 2/46 日", choices)

    def test_day_plan_keeps_quality_outcomes_and_unavailable_values_in_one_table(self):
        filters = _catalog_filters(self.catalog, {
            "target": ["t-a"], "day": ["2028-02-01"], "mode": ["target"],
            "view": ["proposals"], "track": [FEASIBILITY_URGENCY],
        })
        candidates = [
            {**self.windows[0], "id": "p-300", "duration_s": 300, "quality": {"status": UNKNOWN},
             "g_status": UNKNOWN, "g_nats": None, "u_value": None, "ranking_mode": FEASIBILITY_URGENCY,
             "reference_duration_s": 900},
            {**self.windows[0], "id": "p-900", "duration_s": 900, "quality": {"status": QUALIFIED, "snr_db": 11.3},
             "g_status": KNOWN, "g_nats": 1.25, "u_value": 0.5, "ranking_mode": UTILITY,
             "reference_duration_s": 900},
            {**self.windows[0], "id": "p-1800", "duration_s": 1800, "quality": {"status": INSUFFICIENT, "snr_db": 0},
             "g_status": KNOWN, "g_nats": 1.5, "u_value": 0.25, "ranking_mode": FEASIBILITY_URGENCY,
             "reference_duration_s": 900},
        ]
        relations = {"p-300": ("clear", ""), "p-900": ("scheduled", ""), "p-1800": ("blocked", "锁定任务")}
        result = self.results(self.page(**filters, proposals=candidates, candidate_schedule=relations))
        rows = [[td.deep_text() for td in row.children] for row in result.walk() if row.tag == "tr"][1:]
        self.assertEqual([row[1:6] for row in rows], [
            ["300", "无重叠", "—", "—", "—"],
            ["900", "已排", "11.30", "1.2500", "0.5000"],
            ["1800", "冲突", "0.00", "1.5000", "0.2500"],
        ])

    def test_full_catalog_starts_with_target_chart_and_has_an_independent_date_query(self):
        self.ctx["proposals"] = []
        initial = self.page(**_catalog_filters(self.catalog, {}))
        self.assertIn("日内窗口（UTC）", initial.text())
        self.assertEqual(len(initial.by_class("cat-target-link")), 2)
        self.assertFalse(initial.by_class("cat-pager"))
        periods = initial.by_class("cat-window-table")[0]
        self.assertEqual([node.deep_text() for node in periods.walk() if node.attrs.get("class") == "table__mono"], [
            "2028-01-31 20:00–2028-02-01 00:00",
            "2028-01-31 23:30–2028-02-01 01:00",
        ])
        submitted = self.page(**_catalog_filters(self.catalog, {"mode": ["day"], "day": ["2028-01-31"]}))
        result = submitted.by_id("cat-date-results")[0]
        self.assertIn("1 个可见目标", result.deep_text())
        self.assertEqual(len(submitted.by_class("cat-daily-axis")), 1)
        self.assertEqual([tag.deep_text() for tag in submitted.by_class("cat-daily-time")],
                         ["20:00", "24:00", "23:30", "24:00"])
        invalid = self.page(**_catalog_filters(self.catalog, {"mode": ["day"], "day": ["2028-02-30"]}))
        field = next(tag for tag in invalid.tags("input") if tag.attrs.get("name") == "day")
        self.assertEqual(field.attrs["aria-invalid"], "true")
        self.assertEqual(field.attrs["value"], "2028-02-30")
        self.assertFalse(invalid.by_id("cat-date-results"))

        self.catalog["coverage"].update(range_start="2028-02-29T00:00:00Z", range_end="2028-03-01T00:00:00Z")
        self.catalog["opportunities"] = [self.windows[2]]
        short_scan = self.page(**_catalog_filters(self.catalog, {"target": ["t-b"]}))
        self.assertEqual(short_scan.by_class("cat-coverage-note")[0].deep_text(),
                         "扫描期内每天都有可见窗口")
        summary = short_scan.by_class("cat-coverage-periods")[0]
        self.assertIn("1 个可见日", summary.deep_text())
        self.assertEqual([node.deep_text() for node in summary.walk() if node.tag == "li"], ["2028-02-29"])

    def test_non_january_period_keeps_distinct_same_named_months(self):
        self.catalog["coverage"].update(range_start="2027-11-15T12:00:00Z", range_end="2028-11-15T12:00:00Z")
        doc = self.page(view="windows", month="2028-11")
        months = doc.by_class("cat-month")
        self.assertEqual(len(months), 13)
        self.assertIn("month=2027-11", months[0].attrs["href"])
        self.assertIn("month=2028-11", months[-1].attrs["href"])
        self.assertEqual(months[-1].attrs["aria-current"], "true")
        self.assertIn("2027", months[0].deep_text())
        self.assertIn("2028", months[-1].deep_text())
        self.assertIn("没有符合条件的记录", self.results(doc).deep_text())

    def test_detail_returns_to_filtered_page_of_selected_version(self):
        doc = self.page(q="Alpha", month="2028-01", track=UTILITY, page="2", view="proposals")
        href = next(n.attrs["href"] for n in self.results(doc).walk()
                    if n.tag == "a" and "proposal=p-10" in n.attrs.get("href", ""))
        query = {k: v[0] for k, v in parse_qs(urlsplit(href).query).items()}
        selected = {**self.ctx["proposals"][10], "catalog_version_id": self.catalog["id"]}
        detail = _Doc(render_proposal({**self.ctx, **query, "workspace": self.ctx["workspace"], "proposal": selected}))
        back = urlsplit(detail.by_class("op-back")[0].attrs["href"])
        self.assertEqual(back.fragment, "catalog-results")
        actual = parse_qs(back.query)
        self.assertEqual([actual[k][0] for k in ("catalog", "month", "q", "page")],
                         ["c-a", "2028-01", "Alpha", "2"])
        self.assertNotIn("track", actual)

    def test_every_proposal_reachable_and_unknown_query_safe(self):
        first = self.results(self.page(track="invalid", month="1999-03", page="-1", view="proposals"))
        last = self.results(self.page(page="900", view="proposals"))
        ids = lambda node: {parse_qs(urlsplit(n.attrs["href"]).query)["proposal"][0]
                            for n in node.walk() if n.tag == "a" and "proposal=" in n.attrs.get("href", "")}
        self.assertEqual(ids(first), {f"p-{i:02d}" for i in range(10)})
        self.assertEqual(ids(last), {"p-10", "p-11", "secondary-0", "secondary-1"})
        self.assertIn("0.0000", first.deep_text())
        self.assertIn("1 / 2", first.deep_text())
        for n in last.walk():
            if n.tag == "a" and "proposal=" in n.attrs.get("href", ""):
                self.assertEqual(parse_qs(urlsplit(n.attrs["href"]).query)["catalog"], ["c-a"])
        self.assertNotIn("<script>alert(1)</script>", render({**self.ctx, "q": "<script>alert(1)</script>"}))

    def test_empty_catalog_never_lists_workspace_event_proposals(self):
        doc = self.page(catalog=None, profile=None)
        self.assertFalse(doc.by_class("cat-month"))
        self.assertIn("尚未生成年度目录", doc.text())
        self.assertTrue(any("disabled" in b.attrs for b in doc.tags("button")))
        self.assertNotIn("proposal=secondary-0", doc.raw)

    def test_historical_equipment_catalog_shows_both_versions(self):
        catalog = {**self.catalog, "equipment_profile_id": "eq-1", "profile_version": "original"}
        page = self.page(catalog=catalog, profile={"identity": {"id": "eq-1", "version": "edit-0001"}})
        self.assertIn("历史设备配置 original", page.text())
        self.assertIn("当前配置 edit-0001", page.text())
        current = self.page(catalog=catalog, profile={"identity": {"id": "eq-1", "version": "original"}})
        self.assertNotIn("历史设备配置 original", current.text())

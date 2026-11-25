from __future__ import annotations

import unittest
import json
from datetime import date
from html.parser import HTMLParser
from urllib.parse import parse_qs, urlsplit

from tests.support import TempV2
from app.ui.pages import events, proposal, schedule
from app.server import BeamHandler
from app.render import render_page
from beamplanner_status import ACTIVE, BLOCKED, PUBLISHED, READY, SUPERSEDED
from beamplanner.schedule import schedule_item_timing
from beamplanner.storage import ScheduleItemsError, StoredRecordError, session
from beamplanner.utils import parse_iso


class Markup(HTMLParser):
    def __init__(self, source):
        super().__init__()
        self.nodes = []
        self.feed(source)

    def handle_starttag(self, tag, attrs):
        self.nodes.append((tag, dict(attrs)))

    def with_attr(self, tag, key, value):
        return [attrs for name, attrs in self.nodes if name == tag and attrs.get(key) == value]


class OperationsUITests(unittest.TestCase):
    def test_proposal_agenda_includes_preparation_across_midnight_and_excludes_boundary_overlap(self):
        jobs = [
            {"kind": "proposal", "proposal_id": "other", "label": "跨午夜观测",
             "start_utc": "2027-01-16T00:02:00Z", "end_utc": "2027-01-16T00:04:00Z",
             "setup_seconds": 480, "setup_scope": "pre"},
            {"kind": "reservation", "label": "前置预约", "locked": True,
             "start_utc": "2027-01-15T23:00:00Z", "end_utc": "2027-01-15T23:55:00Z"},
            {"kind": "outage", "label": "次日停机", "locked": True,
             "start_utc": "2027-01-16T00:00:00Z", "end_utc": "2027-01-16T00:01:00Z"},
        ]
        occupied = [(schedule_item_timing(item)[1], item) for item in jobs]
        start, end = map(parse_iso, ("2027-01-15T23:55:00Z", "2027-01-15T23:58:00Z"))
        html = schedule.proposal_agenda(occupied, True, "candidate", start, end)
        self.assertIn("前置预约", html)
        self.assertIn("23:54:00", html)
        self.assertIn("跨午夜观测", html)
        self.assertNotIn("次日停机", html)
        self.assertEqual(html.count("与所需占用重叠"), 1)

    def test_malformed_records_identify_the_record_and_field(self):
        temp = TempV2(target_count=8)
        self.addCleanup(temp.cleanup)
        workspace = temp.workspace
        with session(temp.settings.db_path) as db:
            entry = db.execute("SELECT id, event_id FROM proposals WHERE workspace_id=? AND event_id IS NOT NULL LIMIT 1",
                               (workspace,)).fetchone()
            fields = ["historical note", "unknown", 42, "legacy evidence", {"revision": 1}]
            db.execute("UPDATE proposals SET components=?, quality=?, cost=?, evidence=?, assumptions=? WHERE id=?",
                       (*map(json.dumps, fields), entry["id"]))
            db.execute("UPDATE events SET payload=? WHERE id=?", (json.dumps("archived"), entry["event_id"]))
            version = db.execute("SELECT id, items FROM schedule_versions WHERE workspace_id=?", (workspace,)).fetchone()
        handler = object.__new__(BeamHandler)
        handler.settings = temp.settings
        handler._user = temp.user
        for tab, params, expected in [
            ("proposal", {"proposal": [entry["id"]]}, f'{entry["id"]} 的 quality'),
            ("events", {"event": [entry["event_id"]]}, f'{entry["event_id"]} 的 payload'),
        ]:
            with self.subTest(tab=tab), self.assertRaisesRegex(StoredRecordError, expected):
                handler._context({"workspace": [workspace], "tab": [tab], **params})
        item = json.loads(version["items"])[0]
        for items, expected in (
            (["bad entry"], "第 1 项需要任务对象"),
            ([{**item, "id": None}], "第 1 项的 id"),
            ([{**item, "start_utc": None}], "第 1 项的 start_utc"),
            ([{**item, "end_utc": None}], "第 1 项的 end_utc"),
            ([{**item, "kind": "proposal", "setup_seconds": 0}], f"任务 {item['id']} 的 setup_scope"),
        ):
            with session(temp.settings.db_path) as db:
                db.execute("UPDATE schedule_versions SET items=? WHERE id=?", (json.dumps(items), version["id"]))
            with self.subTest(expected=expected), self.assertRaisesRegex(
                ScheduleItemsError, f"{version['id']}.*{expected}"
            ):
                handler._context({"workspace": [workspace], "tab": ["schedule"]})
        with session(temp.settings.db_path) as db:
            db.execute("UPDATE schedule_versions SET items=?, validation='[]' WHERE id=?", (version["items"], version["id"]))
        with self.assertRaisesRegex(ScheduleItemsError, f"{version['id']}.*validation"):
            handler._context({"workspace": [workspace], "tab": ["schedule"]})

    def test_unreadable_preview_diff_cannot_offer_publish(self):
        ctx = {"csrf": "test-token", "workspace": {"id": "station"}, "preview": {
            "id": "historical", "status": READY, "validation": {"ok": True}, "diff": None,
        }}
        with self.assertRaisesRegex(KeyError, "csrf"):
            schedule.render_preview(ctx["preview"], {"workspace": ctx["workspace"]}, {})
        source = schedule.render_preview(ctx["preview"], ctx, {})
        self.assertIn("变更明细无法读取", source)
        self.assertIn("disabled", Markup(source).with_attr("button", "class", "btn btn--primary")[0])

    def test_ready_preview_disables_publish_after_orbit_update(self):
        preview = {"id": "ready", "status": READY, "diff": {"added": [], "removed": []},
                   "validation": {"ok": True}}
        for state in [ACTIVE, SUPERSEDED]:
            with self.subTest(state=state):
                source = schedule.render_preview(preview, {
                    "csrf": "test-token", "workspace": {"id": "station"}, "preview_proposal_status": state,
                }, {})
                self.assertEqual("轨道更新已替代" in source, state == SUPERSEDED)
                primary = Markup(source).with_attr("button", "class", "btn btn--primary")[0]
                self.assertEqual("disabled" in primary, state == SUPERSEDED)

    def test_year_navigation_preserves_selection_version_preview_and_utc_coverage(self):
        entries = [
            {"label": "跨年任务", "kind": "task", "start_utc": "2027-01-01T07:00:00+08:00", "end_utc": "2027-01-02T00:00:00Z"},
            {"label": "年初任务", "kind": "task", "start_utc": "2027-01-01T12:00:00Z", "end_utc": "2027-01-01T13:00:00Z"},
            {"label": "年初预约", "kind": "reservation", "start_utc": "2027-01-01T14:00:00Z", "end_utc": "2027-01-01T15:00:00Z"},
        ]
        old = {"id": "historical", "status": PUBLISHED, "items": entries}
        ctx = {
            "csrf": "test-token", "workspace": {"id": "station A"}, "schedule": old, "schedules": [{"id": "current", "status": PUBLISHED}, old],
            "preview": {"id": "pending", "status": BLOCKED, "diff": None},
            "today": date(2026, 11, 24), "agenda_year": 2027, "agenda_day": date(2027, 1, 1), "agenda_layout": "matrix",
        }
        source = schedule.render(ctx)
        self.assertIn("历史日程", source)
        doc = Markup(source)
        self.assertEqual(len(doc.with_attr("th", "scope", "col")), 4)
        for label in ("任务", "起止（UTC）"):
            self.assertIn(f'<th scope="col">{label}</th>', source)
        self.assertIn('<th scope="col" class="table__num">类型</th>', source)
        self.assertIn('<th scope="col" class="table__num">锁定状态</th>', source)
        self.assertIn("<strong>当前版本</strong>", source)
        self.assertIn("<strong>历史版本 1</strong>", source)
        # UTC start is December 31. The interval ends at midnight; Jan 2 is free.
        self.assertEqual(doc.with_attr("a", "aria-current", "date")[0]["data-day"], "2027-01-01")
        self.assertEqual(doc.with_attr("a", "data-day", "2027-01-01")[0]["aria-label"], "2027-01-01 UTC，2 项观测，含预约或停机")
        self.assertEqual(doc.with_attr("a", "data-day", "2027-01-02")[0]["aria-label"], "2027-01-02 UTC，0 项观测")
        self.assertIn("2026-12-31 23:00:00", source)
        self.assertIn("2 项观测 · 3 项日程", source)
        for label, expected in [("上一年", "2026"), ("下一年", "2028")]:
            url = urlsplit(doc.with_attr("a", "aria-label", label)[0]["href"])
            self.assertEqual(parse_qs(url.query), {
                "workspace": ["station A"], "tab": ["schedule"], "version": ["historical"],
                "preview": ["pending"], "agenda_year": [expected], "agenda_day": ["2027-01-01"], "agenda_layout": ["matrix"],
            })
        browsed = schedule.render({**ctx, "agenda_year": 2028})
        self.assertFalse(Markup(browsed).with_attr("a", "aria-current", "date"))
        self.assertIn("2027-01-01 UTC</h2>", browsed)
        self.assertEqual(len([attrs for tag, attrs in Markup(browsed).nodes if tag == "a" and "data-day" in attrs]), 366)

    def test_decision_preserves_catalog_search_and_blocks_superseded(self):
        ctx = {"workspace": {"id": "org"}, "proposal_schedule": {"id": "sch-A"}, "month": "2027-01", "q": "α & β", "page": "2",
               "proposal": {"id": "P", "status": ACTIVE, "catalog_version_id": "V"}}
        page = Markup(proposal.render(ctx))
        back = urlsplit(page.with_attr("a", "class", "op-back")[0]["href"])
        self.assertEqual(back.fragment, "catalog-results")
        self.assertEqual(parse_qs(back.query), {"workspace": ["org"], "tab": ["catalog"], "catalog": ["V"],
                                               "month": ["2027-01"], "q": ["α & β"], "page": ["2"]})
        self.assertNotIn("disabled", page.with_attr("button", "type", "submit")[0])
        outdated = {**ctx, "proposal": {**ctx["proposal"], "status": SUPERSEDED}}
        self.assertIn("disabled", Markup(proposal.render(outdated)).with_attr("button", "type", "submit")[0])

    def test_notification_cursor_matches_displayed_batch(self):
        ctx = {"workspace": {"id": "station"}, "selected_event": {"id": "evt-N"}, "unread": 2, "notification_cursor": 7,
               "notifications": [{"id": 4, "title": "Earlier", "event_id": "evt-O"},
                                 {"id": 7, "title": "Latest", "event_id": "evt-N"}]}
        source = events.render(ctx)
        self.assertLess(source.index("Latest"), source.index("Earlier"))
        doc = Markup(source)
        self.assertEqual(doc.with_attr("input", "name", "until_id")[0]["value"], "7")
        self.assertNotIn("disabled", doc.with_attr("button", "id", "mark-read")[0])
        self.assertIn("disabled", Markup(events.render({**ctx, "unread": 0})).with_attr("button", "id", "mark-read")[0])
        self.assertTrue(doc.with_attr("a", "href", "/?workspace=station&tab=events&event=evt-N#sec-selected"))


if __name__ == "__main__":
    unittest.main()

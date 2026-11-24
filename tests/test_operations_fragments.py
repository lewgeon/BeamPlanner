"""Exercise event selection and schedule month/version fragments through HTTP."""

from __future__ import annotations

import threading
import unittest
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from urllib.parse import urlencode

from tests.support import TempV2
from app.server import BeamHandler
from beamplanner.storage import latest_schedule, list_events, session


class OperationsFragmentTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = TempV2(target_count=8)
        cls.addClassCleanup(cls.temp.cleanup)
        cls.workspace = cls.temp.workspace
        with session(cls.temp.settings.db_path) as db:
            cls.version = latest_schedule(db, cls.workspace)["id"]
            cls.event_ids = [event["id"] for event in list_events(db, cls.workspace)]

        class Handler(BeamHandler):
            def log_message(self, *args):
                pass

        Handler.settings = cls.temp.settings
        Handler._user = cls.temp.user
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.addClassCleanup(cls.server.server_close)
        cls.addClassCleanup(cls.server.shutdown)

    def request(self, page, **params):
        connection = HTTPConnection(*self.server.server_address, timeout=10)
        try:
            connection.request("GET", f"/api/operations/{page}?" + urlencode(params))
            response = connection.getresponse()
            return response.status, response.read().decode()
        finally:
            connection.close()

    def test_selected_events_return_distinct_inspectors_without_the_notification_stream(self):
        self.assertGreaterEqual(len(self.event_ids), 2)
        for event_id in self.event_ids[:2]:
            status, body = self.request("events", workspace=self.workspace, event=event_id)
            self.assertEqual(status, 200)
            self.assertIn(f'data-event="{event_id}"', body)
            self.assertIn('id="sec-selected"', body)
            self.assertNotIn("notification-list", body)
            self.assertNotIn("<!doctype", body.lower())
        self.assertEqual(self.request("events", workspace=self.workspace, event="missing")[0], 404)
        status, inspector = self.request("events", workspace=self.workspace, event=self.event_ids[1], region="inspector")
        self.assertEqual(status, 200)
        self.assertIn('id="sec-selected"', inspector)
        self.assertNotIn('id="sec-events"', inspector)

    def test_year_only_and_version_return_separate_regions(self):
        for year, heading in ((2027, "2027 年"), (2028, "2028 年")):
            status, calendar = self.request("schedule", workspace=self.workspace, version=self.version,
                                            agenda_year=year, agenda_day="2027-01-29", region="calendar")
            self.assertEqual(status, 200)
            self.assertIn(heading, calendar)
            self.assertNotIn('id="sec-items"', calendar)
            self.assertNotIn('id="confirm-note"', calendar)
            self.assertEqual('aria-current="date"' in calendar, year == 2027)
        status, version_view = self.request("schedule", workspace=self.workspace, version=self.version)
        self.assertEqual(status, 200)
        for section in ("sec-items", "sec-calendar", "sec-history"):
            self.assertIn(f'id="{section}"', version_view)
        self.assertNotIn("<!doctype", version_view.lower())

    def test_fragments_enforce_membership_and_requested_object_scope(self):
        for page in ("events", "schedule"):
            self.assertEqual(self.request(page)[0], 400)
            self.assertEqual(self.request(page, workspace="ws-other")[0], 403)
        self.assertEqual(self.request("schedule", workspace=self.workspace, version="unknown-version")[0], 404)
        self.assertEqual(self.request("schedule", workspace=self.workspace, preview="unknown-preview")[0], 404)

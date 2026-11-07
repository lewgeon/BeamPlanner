"""HTTP invariants for catalogue filtering with and without JavaScript."""
from __future__ import annotations

import threading
import unittest
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from urllib.parse import urlencode

from tests.support import TempV2
from app.server import BeamHandler
from beamplanner.storage import insert_catalog, latest_catalog, session


class CatalogFragmentTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = TempV2(target_count=8)
        cls.addClassCleanup(temp.cleanup)
        cls.workspace = temp.settings.default_workspace
        with session(temp.settings.db_path) as db:
            snapshot = latest_catalog(db, cls.workspace)
            cls.catalog = snapshot["id"]
            insert_catalog(db, {**snapshot, "workspace_id": "ws-other", "id": "other-catalog"})

        class Handler(BeamHandler):
            settings = temp.settings
            _user = temp.user

            def log_message(self, *args):
                pass

        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        cls.addClassCleanup(cls.server.server_close)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.addClassCleanup(cls.server.shutdown)

    def get(self, path, **query):
        connection = HTTPConnection(*self.server.server_address, timeout=10)
        try:
            connection.request("GET", path + "?" + urlencode(query))
            response = connection.getresponse()
            return response.status, response.read().decode()
        finally:
            connection.close()

    def test_fragment_uses_same_results_and_scoped_links_as_full_page(self):
        variants = (
            ({"view": "windows"}, "最近距离 / AU"),
            ({"track": "utility"}, "效用 U"),
            ({"month": "2027-01", "q": "<nonexistent>"}, "没有符合条件的记录"),
        )
        fragments = []
        for filters, distinguishing_label in variants:
            with self.subTest(filters=filters):
                query = dict(tab="catalog", workspace=self.workspace, catalog=self.catalog, **filters)
                status, fragment = self.get("/api/catalog/results", **query)
                self.assertEqual(status, 200)
                self.assertIn(distinguishing_label, fragment)
                self.assertIn(f'data-catalog="{self.catalog}"', fragment)
                self.assertNotIn("window-year", fragment)
                self.assertNotIn("<nonexistent>", fragment)
                status, full = self.get("/", **query)
                self.assertEqual(status, 200)
                self.assertIn(fragment, full)
                self.assertIn('id="window-year"', full)
                fragments.append(fragment)
        self.assertEqual(len(set(fragments)), len(variants))

    def test_fragment_requires_an_explicit_authorized_version(self):
        for workspace, catalog, status in (
            ("", self.catalog, 400),
            (self.workspace, "", 400),
            ("ws-other", "other-catalog", 403),
            (self.workspace, "other-catalog", 404),
            (self.workspace, "missing", 404),
        ):
            with self.subTest(workspace=workspace, catalog=catalog):
                actual, body = self.get("/api/catalog/results", workspace=workspace, catalog=catalog)
                self.assertEqual(actual, status)
                self.assertNotIn('id="catalog-results"', body)

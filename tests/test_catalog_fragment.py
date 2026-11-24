"""HTTP invariants for catalogue filtering with and without JavaScript."""
from __future__ import annotations

import threading
import unittest
import json
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from urllib.parse import urlencode

from tests.support import TempV2
from app.server import BeamHandler
from beamplanner_status import UTILITY
from beamplanner.storage import insert_catalog, latest_catalog, session


class CatalogFragmentTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = TempV2(target_count=8)
        cls.addClassCleanup(temp.cleanup)
        cls.workspace = temp.workspace
        with session(temp.settings.db_path) as db:
            snapshot = latest_catalog(db, cls.workspace)
            cls.catalog = snapshot["id"]
            cls.unnamed_id = snapshot["opportunities"][0]["target_id"]
            for window in snapshot["opportunities"]:
                if window["target_id"] == cls.unnamed_id:
                    window["target_name"] = None
            target = db.execute("SELECT name FROM targets WHERE id=?", (cls.unnamed_id,)).fetchone()
            cls.failure_name = target["name"]
            snapshot["coverage"]["failures"] = [
                {"target_id": cls.unnamed_id, "target_name": cls.failure_name, "reason": "目录粗筛失败"},
                {"target_id": "tgt-absent-test", "target_name": None, "reason": "缺少目标档案"},
            ]
            db.execute("UPDATE catalog_versions SET coverage=? WHERE id=?",
                       (json.dumps(snapshot["coverage"]), cls.catalog))
            db.execute("UPDATE catalog_versions SET opportunities=? WHERE id=?",
                       (json.dumps(snapshot["opportunities"]), cls.catalog))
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
            ({"view": "windows"}, "按月或按日查看窗口"),
            ({"view": "windows", "month": "2027-01"}, "最近距离 / AU"),
            ({"view": "proposals", "track": UTILITY}, "尚无当天候选方案"),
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
                if filters.get("view") == "windows" and filters.get("month"):
                    self.assertIn("未命名目标", fragment)
                    self.assertNotIn(self.unnamed_id, fragment)
                status, full = self.get("/", **query)
                self.assertEqual(status, 200)
                self.assertIn(fragment, full)
                self.assertIn('id="window-year"', full)
                self.assertIn(f"<td>{self.failure_name}</td><td>目录粗筛失败</td>", full)
                self.assertIn("<td>未命名目标</td><td>缺少目标档案</td>", full)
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

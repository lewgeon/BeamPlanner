from __future__ import annotations

import unittest

from tests.support import TempV2

from app.render import render_page
from app.server import BeamHandler
from beamplanner_status import UTILITY


class UITests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = TempV2(target_count=8)
        self.handler = object.__new__(BeamHandler)
        self.handler.settings = self.temp.settings
        self.handler._user = self.temp.user

    def tearDown(self) -> None:
        self.temp.cleanup()

    def test_all_five_pages_render(self) -> None:
        for tab in ("equipment", "catalog", "events", "proposal", "schedule"):
            ctx = self.handler._context(
                {"tab": [tab], "workspace": [self.temp.workspace]}
            )
            page = render_page(ctx)
            self.assertIn(" · BeamPlanner</title>", page)
            self.assertIn("<span>BeamPlanner</span>", page)
            self.assertIn('<footer class="footer"><span>合成观测数据</span>', page)
            if tab in {"catalog", "events"}:
                self.assertIn("csrf", page)
            self.assertNotIn("None", page)

    def test_proposal_detail_renders_components(self) -> None:
        proposal = next(item for item in self.temp.plan_demo_day() if item["ranking_mode"] == UTILITY)
        ctx = self.handler._context(
            {
                "tab": ["proposal"],
                "workspace": [self.temp.workspace],
                "proposal": [proposal["id"]],
            }
        )
        page = render_page(ctx)
        self.assertIn("信息增益与效用分解", page)
        self.assertIn("生成日程变更预览", page)
        self.assertIn("二维距离—距离率", page)

    def test_tenant_isolation_blocks_other_workspace(self) -> None:
        with self.assertRaises(PermissionError):
            self.handler._context({"tab": ["equipment"], "workspace": ["ws-other"]})


if __name__ == "__main__":
    unittest.main()

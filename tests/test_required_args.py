from __future__ import annotations

import inspect
import unittest

import tests.support  # noqa: F401  引导 sys.path

from app.server import serve
from beamplanner.config import load_equipment
from beamplanner.proposals import build_proposal


class RequiredArgumentTests(unittest.TestCase):
    """剪枝回归守卫：这些参数必填，重新引入兜底默认值会让这里变红。"""

    def test_load_equipment_path_required(self):
        self.assertIs(
            inspect.signature(load_equipment).parameters["path"].default,
            inspect.Parameter.empty,
        )
        with self.assertRaises(AttributeError):
            load_equipment(None)

    def test_build_proposal_now_required(self):
        self.assertIs(
            inspect.signature(build_proposal).parameters["now"].default,
            inspect.Parameter.empty,
        )

    def test_serve_settings_required(self):
        for name in ("host", "port", "settings"):
            self.assertIs(inspect.signature(serve).parameters[name].default, inspect.Parameter.empty)
        with self.assertRaises(TypeError):
            serve()
        with self.assertRaises(AttributeError):
            serve("127.0.0.1", 8000, settings=None)


if __name__ == "__main__":
    unittest.main()
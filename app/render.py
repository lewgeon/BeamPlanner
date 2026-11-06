"""稳定渲染入口（契约：C-PAGE-RENDER@1）。

本模块只做薄再导出，保持既有 ``from app.render import render_page`` 可用；
真正的页面与组件实现位于 ``app.ui`` 包。
"""

from __future__ import annotations

from typing import Any

from .ui import render_page

__all__ = ["render_page"]
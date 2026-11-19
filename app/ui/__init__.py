"""服务端 UI 包：仅消费 ``ctx`` 与自身 token/组件模块，不导入业务实现。"""

from __future__ import annotations

from typing import Any, Callable, Mapping

from .pages import catalog, equipment, events, proposal, schedule
from .shell import document

PAGE_RENDERERS: dict[str, Callable[[Mapping[str, Any]], str]] = {
    "equipment": equipment.render,
    "catalog": catalog.render,
    "events": events.render,
    "proposal": proposal.render,
    "schedule": schedule.render,
}


def render_page(ctx: Mapping[str, Any]) -> str:
    """按入口确定的页面分发工作台上下文。"""
    return document(ctx, PAGE_RENDERERS[ctx["tab"]](ctx))


__all__ = ["PAGE_RENDERERS", "render_page"]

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
    """按 ``ctx["tab"]`` 分发页面并包裹整站骨架；未知 tab 回退设备能力页。"""
    tab = str(ctx.get("tab") or "equipment")
    renderer = PAGE_RENDERERS.get(tab, PAGE_RENDERERS["equipment"])
    return document(ctx, renderer(ctx))


__all__ = ["PAGE_RENDERERS", "render_page"]
"""服务端 UI 包：仅消费 ``ctx`` 与自身 token/组件模块，不导入业务实现。"""

from __future__ import annotations

from typing import Any, Callable, Mapping

from .pages import catalog, equipment, events, proposal, schedule
from .format import target_label
from .nav import page_url
from .planning import panel, proposal_source, query_url, with_background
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
    tab = ctx["tab"]
    if tab == "proposal" and (dialog := render_planning_fragment(ctx)):
        opening = ctx.get("planning_catalog")
        background = catalog.render({**ctx, **opening}) if opening else proposal.render(ctx)
        return document(ctx, with_background(background, dialog), planning=True)
    return document(ctx, PAGE_RENDERERS[tab](ctx), planning=tab == "catalog" and catalog.day_plan(ctx))


def render_planning_fragment(ctx: Mapping[str, Any]) -> str:
    if ctx["tab"] == "catalog" and catalog.day_plan(ctx):
        return catalog.render_day_plan(ctx)
    if ctx["tab"] == "proposal" and (ctx.get("planning_catalog") or ctx.get("preview")):
        return _render_planning_proposal(ctx)
    return ""


def _render_planning_proposal(ctx: Mapping[str, Any]) -> str:
    plan = ctx.get("proposal") or {}
    opening = ctx.get("planning_catalog")
    preview = ctx.get("preview")
    workspace = ctx["workspace"]["id"]
    trace = ctx.get("proposal_catalog_windows") or {}
    day = trace.get("day")
    name = target_label((ctx.get("proposal_target") or {}).get("name"), plan.get("target_id")) if plan else ""
    duration = plan.get("duration_s")
    subject = [name, f"{day} UTC" if day else "", f"{duration} 秒" if duration is not None else ""]
    close = ""
    close_label = "关闭规划"
    origin = ctx.get("proposal_return") or {}
    proposal_url = page_url(workspace, "proposal", proposal=preview["proposal_id"] if preview else plan["id"], **origin)
    if opening:
        mode, month, q = opening["mode"], opening["chart_month"], opening["q"]
        version, target = opening["catalog"]["id"], plan["target_id"]
        close = query_url(workspace, version, mode, target, day, chart_month=month, q=q) + "#catalog-browser"
        previous = page_url(workspace, "catalog", catalog=version, mode=mode, target=target, day=day,
                            chart_month=month or None, q=q or None, view="proposals") + "#catalog-browser"
        proposal_url += "#catalog-browser"
    else:
        previous = ""
        if source := proposal_source(workspace, origin, plan.get("event_id")):
            close_label, close = source
    if preview:
        stage, back, back_label = "日程变更预览", proposal_url, "返回方案"
        body = '<div class="ops">' + schedule.render_preview(preview, ctx, ctx.get("preview_base_latest") or {}) + '</div>'
    else:
        stage, back, back_label = "核对观测方案", previous, "返回当天候选方案"
        body = proposal.render(ctx, in_panel=True)
    return panel(body, stage=stage, context=" · ".join(part for part in subject if part),
                 back=back, back_label=back_label, close=close, close_label=close_label,
                 message=ctx.get("msg", ""), level=ctx.get("msg_level", "info"))


__all__ = ["PAGE_RENDERERS", "render_page"]

"""观测工作台的固定导航与工作区选择。"""

from __future__ import annotations

from typing import Any, Mapping
from urllib.parse import urlencode

from .format import esc

BRAND_NAME = "beamplanner"
DEFAULT_TAB = "catalog"
PAGE_LABELS = {
    "catalog": "年度机会目录",
    "events": "新目标中心",
    "schedule": "设备日程",
    "equipment": "设备能力",
    "proposal": "方案详情",
}
_ICONS = {
    "catalog": '<path d="M3 5.5h18v14H3zM3 10h18M8 10v9.5M8 14.5h13"/>',
    "events": '<path d="m3 14 3.2-9h11.6l3.2 9v5H3zM3 14h5l1.4 2h5.2l1.4-2h5"/>',
    "schedule": '<rect x="3" y="5" width="18" height="16" rx="2"/><path d="M7 3v4m10-4v4M3 10h18m-14 4h4m2 3h4"/>',
    "equipment": '<path d="M4 7a11 11 0 0 0 13 10L4 4v3Zm6 10-2 4m1-1h8m-3-9 4-4m-3 0h3v3"/>',
    "workspace": '<rect x="3" y="3" width="7" height="7" rx="1"/><rect x="14" y="3" width="7" height="7" rx="1"/><rect x="3" y="14" width="7" height="7" rx="1"/><rect x="14" y="14" width="7" height="7" rx="1"/>',
    "toggle": '<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M9 4v16"/>',
    "clock": '<circle cx="12" cy="12" r="8.5"/><path d="M12 6.8v5.5l3.4 1.9"/>',
    "close": '<path d="m6 6 12 12M6 18 18 6"/>',
}


def icon(name: str) -> str:
    return (
        '<svg class="ui-icon" width="20" height="20" viewBox="0 0 24 24" fill="none" '
        'stroke="currentColor" stroke-width="1.65" stroke-linecap="round" '
        f'stroke-linejoin="round" aria-hidden="true">{_ICONS[name]}</svg>'
    )


def page_url(workspace_id: str, tab: str, **extra: Any) -> str:
    """返回可直接写入 HTML 属性的工作区 URL。"""
    query = {"workspace": workspace_id, "tab": tab}
    query.update({key: value for key, value in extra.items() if value is not None})
    return esc("/?" + urlencode(query))


def _nav_link(ctx: Mapping[str, Any], tab: str, current: str) -> str:
    workspace_id = (ctx.get("workspace") or {}).get("id", "")
    selected = ' aria-current="page"' if current == tab else ""
    unread = int(ctx.get("unread") or (ctx.get("stats") or {}).get("unread") or 0)
    badge = ""
    if tab == "events" and unread > 0:
        badge = f'<span id="unread-count" class="nav-item__badge" aria-label="{unread} 条未读通知">{unread}</span>'
    return (
        f'<a class="nav-item" data-tab="{tab}" href="{page_url(workspace_id, tab)}"'
        f'{selected} title="{PAGE_LABELS[tab]}">{icon(tab)}'
        f'<span class="nav-item__label">{PAGE_LABELS[tab]}</span>{badge}</a>'
    )


def _station_plate(ctx: Mapping[str, Any]) -> str:
    profile = ctx.get("profile") or {}
    if not profile:
        return ""
    href = page_url((ctx.get("workspace") or {}).get("id", ""), "equipment")
    return (
        f'<a class="station-plate" href="{href}" aria-label="查看当前设备能力">'
        '<img src="/static/station.svg" alt="" width="172" height="94">'
        '<div class="station-plate__caption"><small>当前设备</small>'
        f'<strong>{esc(profile.get("name") or profile.get("id"))}</strong></div></a>'
    )


def render_sidebar(ctx: Mapping[str, Any]) -> str:
    workspace_id = (ctx.get("workspace") or {}).get("id", "")
    current = str(ctx.get("tab") or DEFAULT_TAB)
    if current == "proposal":
        current = "events" if (ctx.get("proposal") or {}).get("event_id") else "catalog"
    sections = []
    for label, tabs in (("观测工作区", ("catalog", "schedule", "events")), ("台站管理", ("equipment",))):
        links = "".join(_nav_link(ctx, tab, current) for tab in tabs)
        sections.append(f'<div class="nav-group"><div class="nav-group__title">{label}</div>{links}</div>')
    return (
        '<aside class="app__sidebar" id="app-sidebar"><div class="sidebar">'
        f'<a class="brand" href="{page_url(workspace_id, DEFAULT_TAB)}" aria-label="返回年度机会目录">'
        '<img src="/static/mark.svg" alt="" width="33" height="33">'
        f'<span class="brand__text"><strong>{BRAND_NAME}</strong><small>行星雷达观测规划</small></span></a>'
        f'<button id="drawer-close" type="button" aria-label="关闭导航">{icon("close")}</button>'
        f'<nav class="sidebar__nav" aria-label="主导航">{"".join(sections)}</nav>'
        f'{_station_plate(ctx)}</div></aside>'
    )


def render_topbar(ctx: Mapping[str, Any]) -> str:
    workspace = ctx.get("workspace") or {}
    workspaces = ctx.get("workspaces") or []
    tab = ctx.get("tab") or DEFAULT_TAB
    name = esc(workspace.get("name") or "观测工作区")
    if len(workspaces) > 1:
        options = "".join(
            f'<option value="{esc(w.get("id"))}"{" selected" if w.get("id") == workspace.get("id") else ""}>'
            f'{esc(w.get("name"))}</option>' for w in workspaces
        )
        switcher = (
            '<form action="/" method="get" class="workspace-switch">'
            f'<input type="hidden" name="tab" value="{esc(tab if tab != "proposal" else DEFAULT_TAB)}">'
            f'<select name="workspace" aria-label="工作区">{options}</select><button class="btn btn--sm">切换</button></form>'
        )
    else:
        switcher = f'<span class="workspace-name">{name}</span>'
    return (
        '<header class="topbar"><div class="topbar__left">'
        '<button class="sidebar-toggle" id="sidebar-toggle" type="button" aria-controls="app-sidebar" '
        f'aria-expanded="true" aria-label="切换导航" title="切换导航">{icon("toggle")}</button>'
        f'<span class="topbar__divider"></span>{icon("workspace")}{switcher}'
        f'</div><div class="utc-clock" title="当前协调世界时">{icon("clock")}'
        '<time id="utc-clock">UTC</time></div></header>'
    )

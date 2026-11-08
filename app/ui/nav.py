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
    "toggle": '<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M9 4v16"/>',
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


def _primary_nav(ctx: Mapping[str, Any]) -> str:
    current = str(ctx.get("tab") or DEFAULT_TAB)
    if current == "proposal":
        current = "events" if (ctx.get("proposal") or {}).get("event_id") else "catalog"
    links = "".join(_nav_link(ctx, tab, current) for tab in ("catalog", "schedule", "events", "equipment"))
    return f'<nav id="primary-nav" class="primary-nav" aria-label="主导航">{links}</nav>'


def account_controls(user: Mapping[str, Any], csrf: str, *, current: bool = False) -> str:
    username = str(user.get("username") or "")
    label = esc(user.get("display_name") or username)
    if current:
        identity = f'<span class="topbar__user" title="{esc(username)}">{label}</span>'
    else:
        identity = (f'<a class="topbar__user" href="/account" title="{esc(username)} · 账号设置" '
                    f'aria-label="{label}，账号设置">{label}</a>')
    return (
        f'{identity}<form class="topbar__logout" method="post" action="/actions/logout">'
        f'<input type="hidden" name="csrf" value="{esc(csrf)}">'
        '<button class="btn btn--sm" type="submit">退出</button></form>'
    )


def render_topbar(ctx: Mapping[str, Any]) -> str:
    workspace = ctx.get("workspace") or {}
    workspaces = ctx.get("workspaces") or []
    tab = ctx.get("tab") or DEFAULT_TAB
    user = ctx.get("user") or {}
    user_block = account_controls(user, ctx.get("csrf") or "") if user else ""
    switcher = ""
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
    return (
        '<header class="topbar"><div class="brand">'
        '<img src="/static/mark.svg" alt="" width="24" height="24">'
        f'<span>{BRAND_NAME}</span></div>{_primary_nav(ctx)}'
        f'<div class="shell-tools">{user_block}{switcher}'
        '<button type="button" class="layout-toggle" id="layout-toggle" aria-controls="primary-nav" '
        f'aria-pressed="false" aria-label="切换为侧栏导航" title="切换为侧栏导航" hidden>{icon("toggle")}'
        '<span>导航布局</span></button></div></header>'
    )

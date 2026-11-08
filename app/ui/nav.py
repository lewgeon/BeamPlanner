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
    "catalog": '<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M3 9h18M8.5 9v11m3-7h6m-6 3.5h4"/>',
    "events": '<path d="M7 4h10a2 2 0 0 1 1.9 1.4L21 13v5a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-5l2.1-7.6A2 2 0 0 1 7 4Z"/><path d="M3 13h5l1.5 3h5l1.5-3h5"/>',
    "schedule": '<rect x="3" y="5" width="18" height="15.5" rx="2"/><path d="M7.5 3v4m9-4v4M3 10h18m-13 5h4"/>',
    "equipment": '<g transform="rotate(24 12 9)"><path d="M3 8h18c-1 4.6-4.5 8-9 8s-8-3.4-9-8Z"/>'
                 '<path d="m8 8 4-6 4 6"/></g><path d="M9.15 15.4V21m-4.25 0h8.5"/>',
    "toggle": '<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M9 4v16"/>',
    "user": '<circle cx="12" cy="8" r="3.5"/><path d="M4.5 20a7.5 7.5 0 0 1 15 0"/>',
    "logout": '<path d="M10 4H5a1 1 0 0 0-1 1v14a1 1 0 0 0 1 1h5m-1-8h12m-4-4 4 4-4 4"/>',
    "back": '<path d="m10 5-7 7 7 7m-7-7h17"/>',
    "lock": '<rect x="4.5" y="10" width="15" height="11" rx="2"/><path d="M8 10V7a4 4 0 0 1 8 0v3m-4 5v2"/>',
    "chevron": '<path d="m9 5 7 7-7 7"/>',
}


def icon(name: str) -> str:
    return (
        '<svg class="ui-icon" width="20" height="20" viewBox="0 0 24 24" fill="none" '
        'stroke="currentColor" stroke-width="1.8" stroke-linecap="round" '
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


def _primary_nav(ctx: Mapping[str, Any], current: str) -> str:
    links = "".join(_nav_link(ctx, tab, current) for tab in ("catalog", "schedule", "events", "equipment"))
    return f'<nav id="primary-nav" class="primary-nav" aria-label="主导航">{links}</nav>'


def logout_form(csrf: str) -> str:
    return (
        '<form class="topbar__logout" method="post" action="/actions/logout">'
        f'<input type="hidden" name="csrf" value="{esc(csrf)}">'
        f'<button class="session-exit" type="submit">{icon("logout")}退出登录</button></form>'
    )


def layout_toggle() -> str:
    return (
        '<button type="button" class="layout-toggle" id="layout-toggle" aria-controls="primary-nav" '
        f'aria-pressed="false" aria-label="切换为侧栏导航" title="切换为侧栏导航" hidden>{icon("toggle")}'
        '<span>导航布局</span></button>'
    )


def account_controls(user: Mapping[str, Any], csrf: str, *, origin: str = "") -> str:
    username = str(user.get("username") or "")
    label = esc(user.get("display_name") or username)
    target = "/account?" + urlencode({"return_to": origin}) if origin else "/account"
    return (
        f'<a class="topbar__user" href="{esc(target)}" title="账号设置 · {esc(username)}" '
        f'aria-label="{label}，账号设置">{icon("user")}<span>{label}</span></a>{logout_form(csrf)}'
    )


def render_topbar(ctx: Mapping[str, Any]) -> str:
    workspace = ctx.get("workspace") or {}
    workspaces = ctx.get("workspaces") or []
    tab = ctx.get("tab") or DEFAULT_TAB
    user = ctx.get("user") or {}
    current = tab
    if tab == "proposal":
        current = "events" if (ctx.get("proposal") or {}).get("event_id") else DEFAULT_TAB
    origin = ctx.get("account_origin") or "/?" + urlencode({"workspace": workspace.get("id", ""), "tab": tab})
    user_block = account_controls(user, ctx.get("csrf") or "", origin=origin) if user else ""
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
        f'<span>{BRAND_NAME}</span></div>{_primary_nav(ctx, current)}'
        f'<div class="shell-tools">{switcher}{layout_toggle()}{user_block}</div></header>'
    )

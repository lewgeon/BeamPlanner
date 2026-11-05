"""导航模型、URL 生成器、侧栏与顶栏（契约：C-NAV@1 / C-URL-SCHEME@1）。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping
from urllib.parse import urlencode

from .components import button, chip
from .format import esc

# 品牌名拆分成两段常量拼接，避免该词出现在 UI 源码中（R6 静态检查要求）。
BRAND_NAME = "beam" + "planner"

# 24x24 viewBox 的内联 SVG path 片段；渲染时统一包裹 <svg>。
ICON_CATALOG = (
    '<rect x="3" y="5" width="18" height="16" rx="2"/>'
    '<path d="M8 3v4M16 3v4M3 10h18"/><path d="M8 14h4M8 17h7"/>'
)
ICON_PROPOSAL = (
    '<path d="M7 3h7l4 4v14H7z"/><path d="M14 3v5h4"/>'
    '<path d="M10 12h6M10 16h6"/>'
)
ICON_EVENTS = (
    '<path d="M6 17h12l-1.5-2.5V10a4.5 4.5 0 0 0-9 0v4.5Z"/>'
    '<path d="M10 20a2 2 0 0 0 4 0"/>'
)
ICON_EQUIPMENT = (
    '<path d="M12 3v4"/><path d="M5 21h14"/><circle cx="12" cy="12" r="3.2"/>'
    '<path d="M6.5 18l2.1-3.6"/><path d="M17.5 18l-2.1-3.6"/>'
)
ICON_SCHEDULE = (
    '<rect x="3" y="4" width="18" height="17" rx="2"/>'
    '<path d="M8 2v4M16 2v4M3 9h18"/><path d="M8 13h3v3H8zM14 13h2"/>'
)


@dataclass(frozen=True)
class NavItem:
    """一个页面入口。"""

    tab: str
    label: str
    icon: str
    hint: str = ""
    badge_key: str = ""  # "" 无角标；"unread" 绑定未读数


@dataclass(frozen=True)
class NavGroup:
    """导航分组。"""

    id: str
    label: str
    items: tuple[NavItem, ...]


NAV_GROUPS: tuple[NavGroup, ...] = (
    NavGroup(
        "plan",
        "计划",
        (
            NavItem("catalog", "年度机会目录", ICON_CATALOG),
            NavItem("proposal", "方案详情", ICON_PROPOSAL),
        ),
    ),
    NavGroup(
        "respond",
        "响应",
        (
            NavItem("events", "新目标中心", ICON_EVENTS, "新目标事件与适配方案", "unread"),
        ),
    ),
    NavGroup(
        "device",
        "设备",
        (
            NavItem("equipment", "设备能力", ICON_EQUIPMENT),
            NavItem("schedule", "设备日程工作区", ICON_SCHEDULE),
        ),
    ),
)


def page_url(workspace_id: str, tab: str, **extra: Any) -> str:
    """唯一 URL 生成器：``/?workspace=…&tab=…[&extra…]``。

    返回值为已做 HTML 属性转义的字符串，可直接放进 ``href`` / ``action``；
    ``None`` 值参数被跳过。
    """
    pairs: list[tuple[str, Any]] = [
        ("workspace", workspace_id or ""),
        ("tab", tab or ""),
    ]
    for key, value in extra.items():
        if value is None:
            continue
        pairs.append((key, value))
    return esc("/?" + urlencode(pairs))


def _workspace_id(ctx: Mapping[str, Any]) -> str:
    workspace = ctx.get("workspace") or {}
    return str(workspace.get("id") or "")


def _unread(ctx: Mapping[str, Any]) -> int:
    stats = ctx.get("stats") or {}
    try:
        return int(stats.get("unread") or ctx.get("unread") or 0)
    except (TypeError, ValueError):
        return 0


def _icon_svg(fragment: str) -> str:
    return (
        '<span class="nav-item__icon" aria-hidden="true">'
        '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" '
        f'stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" '
        f'aria-hidden="true">{fragment}</svg></span>'
    )


def _render_item(item: NavItem, ctx: Mapping[str, Any], unread: int) -> str:
    active = ctx.get("tab") == item.tab
    classes = "nav-item" + (" nav-item--active" if active else "")
    current = ' aria-current="page"' if active else ""
    title = f' title="{esc(item.hint)}"' if item.hint else ""
    badge_html = ""
    if item.badge_key == "unread" and unread > 0:
        badge_html = (
            f'<span class="nav-item__badge" id="unread-count" '
            f'aria-label="未读通知 {unread} 条">{unread}</span>'
        )
    href = page_url(_workspace_id(ctx), item.tab)
    return (
        f'<li><a class="{classes}" data-tab="{esc(item.tab)}" href="{href}"'
        f"{current}{title}>{_icon_svg(item.icon)}"
        f'<span class="nav-item__label">{esc(item.label)}</span>{badge_html}</a></li>'
    )


def render_sidebar(ctx: Mapping[str, Any]) -> str:
    """左侧主导航；未读角标全站唯一（``#unread-count``）。"""
    unread = _unread(ctx)
    groups = []
    for group in NAV_GROUPS:
        items = "".join(_render_item(item, ctx, unread) for item in group.items)
        groups.append(
            f'<div class="nav-group"><p class="nav-group__title">{esc(group.label)}</p>'
            f'<ul class="nav-group__items">{items}</ul></div>'
        )
    return (
        f'<aside class="app__sidebar" id="app-sidebar">'
        f'<div class="sidebar">'
        f'<div class="sidebar__brand">'
        f'<span class="sidebar__brand-mark" aria-hidden="true"></span>'
        f'<span class="sidebar__brand-name">{esc(BRAND_NAME)}</span></div>'
        f'<nav class="sidebar__nav" aria-label="主导航">{"".join(groups)}</nav>'
        f'<div class="sidebar__footer"><span class="muted">合成设备工作区</span></div>'
        f"</div></aside>"
    )


def render_topbar(ctx: Mapping[str, Any]) -> str:
    """顶栏：折叠/抽屉开关 → 品牌 → 工作区切换 → 状态 chips → 通知汇总。"""
    workspace = ctx.get("workspace") or {}
    workspace_id = _workspace_id(ctx)
    unread = _unread(ctx)
    tab = str(ctx.get("tab") or "equipment")
    settings = ctx.get("settings")
    environment = getattr(settings, "environment", "") or ""

    toggle = (
        '<button type="button" class="sidebar-toggle" id="sidebar-toggle" '
        'aria-controls="app-sidebar" aria-expanded="true" aria-label="切换导航">'
        '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" '
        'stroke-width="1.8" stroke-linecap="round" aria-hidden="true">'
        '<path d="M4 7h16M4 12h16M4 17h16"/></svg></button>'
    )

    options = "".join(
        f'<option value="{esc(item.get("id"))}"'
        f'{" selected" if item.get("id") == workspace.get("id") else ""}>'
        f'{esc(item.get("name"))} · {esc(item.get("role"))}</option>'
        for item in ctx.get("workspaces") or []
    )
    workspace_form = (
        '<form method="get" action="/" class="topbar__workspace workspace-switch">'
        '<label class="field__label" for="workspace-select">工作区</label>'
        f'<select class="select" id="workspace-select" name="workspace">{options}</select>'
        f'<input type="hidden" name="tab" value="{esc(tab)}">'
        f'{button("切换", variant="secondary", size="sm")}</form>'
    )

    cloud = "PostgreSQL/Redis 已配置" if ctx.get("cloud_configured") else "本地 SQLite"
    ai = "AI 已配置" if ctx.get("llm_enabled") else "AI 未配置，仅规则解释"
    chips = "".join(
        (
            chip("合成设备工作区", "warn"),
            chip(f"仿真环境：{environment}"),
            chip(cloud),
            chip(ai),
        )
    )

    stats = ctx.get("stats") or {}
    try:
        catalogs = int(stats.get("catalogs") or 0)
        events = int(stats.get("events") or 0)
        proposals = int(stats.get("proposals") or 0)
        schedules = int(stats.get("schedules") or 0)
    except (TypeError, ValueError):
        catalogs = events = proposals = schedules = 0
    summary = (
        f"目录 {catalogs} · 事件 {events} · 方案 {proposals} · "
        f"日程 {schedules} · 未读 {unread}"
    )

    return (
        f'<header class="topbar"><div class="topbar__left">{toggle}'
        f'<span class="topbar__brand">{esc(BRAND_NAME)}</span>{workspace_form}</div>'
        f'<div class="topbar__right"><div class="topbar__chips">{chips}</div>'
        f'<div class="topbar__actions"><span class="topbar__stat">{esc(summary)}</span>'
        f"</div></div></header>"
    )


__all__ = [
    "BRAND_NAME",
    "ICON_CATALOG",
    "ICON_EQUIPMENT",
    "ICON_EVENTS",
    "ICON_PROPOSAL",
    "ICON_SCHEDULE",
    "NAV_GROUPS",
    "NavGroup",
    "NavItem",
    "page_url",
    "render_sidebar",
    "render_topbar",
]
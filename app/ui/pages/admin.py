"""平台管理员的账号、工作区与操作记录视图。"""

from __future__ import annotations

from datetime import timedelta, timezone
from typing import Any, Mapping
from urllib.parse import quote, urlencode

from ...ownership import active_owners, disable_snapshot, sole_owner_workspaces

from ..components import button, csrf_field, flash, form, hidden_fields
from ..format import MISSING, esc, parse_iso_utc
from ..nav import account_controls, layout_toggle
from ..tokens import DEFAULT_THEME

_VIEWS = {"users": "账号", "workspaces": "工作区", "audit": "操作记录"}
_BEIJING = timezone(timedelta(hours=8))
_ICONS = {
    "users": '<circle cx="10" cy="8" r="3.5"/><path d="M3.5 20v-1.5a6.5 6.5 0 0 1 13 0V20M16.5 5a3.4 3.4 0 0 1 0 6.5M18 14a5 5 0 0 1 2.5 4.5V20"/>',
    "workspaces": '<path d="M3 7a2 2 0 0 1 2-2h5l2 3h7a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2Z"/>',
    "audit": '<rect x="4.5" y="3.5" width="15" height="17" rx="2"/><path d="M8 8h8m-8 4h8m-8 4h5"/>',
    "disable": '<circle cx="12" cy="12" r="8.5"/><path d="m6 6 12 12"/>',
    "enable": '<circle cx="12" cy="12" r="8.5"/><path d="m8 12 2.8 2.8L16 9.5"/>',
    "remove": '<circle cx="8.5" cy="7" r="3.5"/><path d="M2.5 20v-2a6 6 0 0 1 11.8-1.5M16 11.5h6"/>',
    "chevron": '<path d="m9 5 7 7-7 7"/>',
}


def _icon(name: str) -> str:
    return ('<svg class="ui-icon" viewBox="0 0 24 24" width="18" height="18" fill="none" '
            'stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" '
            f'aria-hidden="true">{_ICONS[name]}</svg>')


def _beijing_time(value: str | None) -> str:
    if not value:
        return MISSING
    try:
        utc = parse_iso_utc(value)
        local = utc.astimezone(_BEIJING)
    except (ValueError, TypeError, AttributeError, OverflowError):
        return esc(value)
    return f'<time datetime="{utc.isoformat()}">{local:%Y-%m-%d %H:%M}</time>'


_ACTIONS = {
    "user_created": "创建账号",
    "user_active": "启用账号",
    "user_disabled": "禁用账号",
    "display_name_changed": "修改显示名",
    "password_changed": "修改密码",
    "password_reset": "重置密码",
    "workspace_created": "创建工作区",
    "member_added": "添加成员",
    "member_role_changed": "变更成员角色",
    "member_removed": "移出成员",
}


def _identity(username: str, display_name: str = "") -> str:
    """显示称呼，同时保留用来区分同名者的登录名。"""
    label = display_name or username
    secondary = f'<small>{esc(username)}</small>' if label != username else ""
    return f'<span class="admin-identity"><strong>{esc(label)}</strong>{secondary}</span>'


def _account_label(user: Mapping[str, Any]) -> str:
    username = user.get("username") or user["id"]
    display = user.get("display_name")
    return f"{display}（{username}）" if display and display != username else username


def _options(users: list, selected: str, prompt: str) -> str:
    options = [f'<option value="">{esc(prompt)}</option>']
    for user in users:
        choice = " selected" if user["username"] == selected else ""
        options.append(f'<option value="{esc(user["username"])}"{choice}>{esc(_account_label(user))}</option>')
    return "".join(options)


def _select(name: str, options: str, *, required: bool = False) -> str:
    required_attr = " required" if required else ""
    return f'<span class="admin-select"><select name="{name}"{required_attr}>{options}</select></span>'


def _disclosure(label: str, content: str, expanded: bool) -> str:
    return (
        f'<details class="admin-compose"{" open" if expanded else ""}>'
        f'<summary><span class="when-closed"><b aria-hidden="true">＋</b>{esc(label)}</span>'
        '<span class="when-open">收起表单</span></summary>'
        f'<div class="admin-form-pane"><h2>{esc(label)}</h2>{content}</div></details>'
    )


def _table(headers: tuple, rows: list, kind: str, name: str) -> str:
    cells = "".join(f'<th scope="col">{esc(label)}</th>' for label in headers)
    return (
        f'<table class="admin-table admin-{kind}" aria-label="{esc(name)}">'
        f'<thead><tr>{cells}</tr></thead><tbody>{"".join(rows)}</tbody></table>'
    )


def _confirmation(key: str, *, icon: str, label: str, title: str, identity: str, detail: str,
                  action: str, fields: str, impact: str = "") -> tuple[str, str]:
    """同一份确认内容既支持片段链接，也可由脚本呈现为模态对话框。"""
    panel = f"confirm-{key}"
    trigger = f"ask-{key}"
    link = (f'<a class="admin-action admin-action--danger" data-confirm-link id="{esc(trigger)}" '
            f'href="#{quote(panel, safe="")}" aria-label="{esc(label)} {esc(identity)}">'
            f'{_icon(icon)}{esc(label)}</a>')
    cancel = f'<a class="btn" data-confirm-cancel href="#{quote(trigger, safe="")}">取消</a>'
    submit = form(action, fields + button(f"确认{label}", variant="danger"))
    card = (
        f'<section class="admin-confirm" id="{esc(panel)}" tabindex="-1">'
        f'<h2 id="{esc(panel)}-title">{esc(title)}</h2>'
        f'<p id="{esc(panel)}-detail">{detail}</p>{impact}'
        f'<div class="admin-confirm-actions">{cancel}{submit}</div></section>'
    )
    return link, card


def _toggle_account(user: Mapping[str, Any], csrf: str, status_filter: str, affected: list) -> tuple[str, str]:
    if user["role"] != "member":
        return '<span class="admin-na" title="管理员通过本机命令行维护管理员状态">本机维护</span>', ""
    active = user["status"] == "active"
    hidden = csrf_field(csrf) + hidden_fields({
        "user_id": user["id"], "status": "disabled" if active else "active", "status_filter": status_filter,
    })
    account = _account_label(user)
    if not active:
        return form(
            "/actions/admin_user_status", hidden
            + f'<button class="admin-action" aria-label="启用 {esc(account)}">{_icon("enable")}启用</button>',
        ), ""
    hidden += hidden_fields({"owner_impact": disable_snapshot(user["id"], affected)})
    impact = ""
    if affected:
        items = "".join(f'<li>{esc(name)}</li>' for _, name in affected)
        impact = f'<div class="admin-impact"><h3>需要交接负责人的工作区</h3><ul>{items}</ul></div>'
    return _confirmation(
        f'disable-{user["id"]}', icon="disable", label="禁用", title="禁用账号？", identity=account,
        detail=f'<strong>{esc(account)}</strong> 的所有登录会话将立即结束。重新启用后可再次登录。',
        action="/actions/admin_user_status", fields=hidden, impact=impact,
    )


def _users(ctx: Mapping[str, Any]) -> str:
    users = ctx["users"]
    csrf = ctx["csrf"]
    draft = ctx.get("draft") or {}
    creating = ctx.get("action") == "admin_create_user"
    values = draft if creating else {}
    filters = {"all": "全部", "active": "已启用", "disabled": "已禁用"}
    selected = ctx.get("status_filter") or "all"
    if selected not in filters:
        selected = "all"
    create = form(
        "/actions/admin_create_user", csrf_field(csrf) + hidden_fields({"status_filter": selected})
        + '<div class="admin-inputs">'
        '<label>用户名<input id="new-username" name="username" required '
        f'autocomplete="off" spellcheck="false" value="{esc(values.get("username"))}">'
        '<small>1–32 个字符，可用中文、字母、数字、下划线和连字符。英文字母不区分大小写。</small></label>'
        '<label>显示名<input name="display_name" '
        f'autocomplete="off" value="{esc(values.get("display_name"))}">'
        '<small>留空时使用用户名。</small></label>'
        '<label>初始密码<input type="password" name="password" required minlength="6" '
        'autocomplete="new-password"><small>至少 6 个字符，账号本人首次登录后设置个人密码。</small></label></div>'
        + button("创建账号"),
    )
    tabs = []
    for key, label in filters.items():
        current = ' aria-current="true"' if selected == key else ""
        count = len(users) if key == "all" else sum(user["status"] == key for user in users)
        tabs.append(f'<a href="/admin?view=users&amp;status={key}"{current}>{label}<span>{count}</span></a>')
    rows, confirmations = [], []
    affected = sole_owner_workspaces(ctx["workspaces"])
    for user in users:
        if selected != "all" and user["status"] != selected:
            continue
        active = user["status"] == "active"
        state = "已启用" if active else "已禁用"
        state_class = "active" if active else "disabled"
        role = "平台管理员" if user["role"] == "admin" else "业务用户"
        login = _beijing_time(user["last_login_at"]) if user.get("last_login_at") else "尚未登录"
        action, confirmation = _toggle_account(user, csrf, selected, affected.get(user["id"], []))
        confirmations.append(confirmation)
        rows.append(
            f'<tr><td>{_identity(user["username"], user.get("display_name"))}</td>'
            f'<td>{role}</td><td><span class="admin-state {state_class}">{state}</span></td>'
            f'<td class="admin-time">{login}</td><td>{action}</td></tr>'
        )
    admins = sum(user["role"] == "admin" for user in users)
    listing = _table(("账号", "平台角色", "状态", "最后登录", "操作"), rows, "users", "账号列表") if rows else (
        f'<div class="admin-empty"><h2>没有{filters[selected]}的账号</h2>'
        '<a href="/admin?view=users&amp;status=all">查看全部账号</a></div>'
    )
    return (
        '<h1 class="page__title">账号管理</h1>'
        f'<p class="admin-meta">{len(users) - admins} 个业务账号<span>·</span>{admins} 个平台管理员</p>'
        + _disclosure("创建业务账号", create, creating)
        + f'<div id="admin-accounts"><nav class="admin-filters" aria-label="账号状态">{"".join(tabs)}</nav>{listing}{"".join(confirmations)}</div>'
    )


def _member_actions(member: Mapping[str, Any], workspace: Mapping[str, Any], last_owner: bool,
                    ctx: Mapping[str, Any]) -> tuple[str, str]:
    if not member.get("username"):
        return '<span class="admin-na">历史成员</span>', ""
    if last_owner:
        return '<span class="admin-na">需保留一位已启用的负责人</span>', ""
    name = _account_label(member)
    fields = csrf_field(ctx["csrf"]) + hidden_fields({"workspace": workspace["id"], "username": member["username"]})
    change = ""
    if member["status"] == "active" and member["platform_role"] == "member":
        destination = "member" if member["role"] == "owner" else "owner"
        label = "设为负责人" if destination == "owner" else "改为成员"
        change = form(
            "/actions/admin_change_member", fields + hidden_fields({"role": destination})
            + f'<button class="admin-action" aria-label="{label} {esc(name)}">{label}</button>',
        )
    remove, confirmation = _confirmation(
        f'remove-{workspace["id"]}-{member["id"]}', icon="remove", label="移出", title="移出成员？", identity=name,
        detail=f'<strong>{esc(name)}</strong> 将失去对 <strong>{esc(workspace["name"])}</strong> 的访问权限。',
        action="/actions/admin_remove_member", fields=fields,
    )
    return f'<div class="admin-member-actions">{change}{remove}</div>', confirmation


def _workspace(item: Mapping[str, Any], eligible: list, ctx: Mapping[str, Any]) -> str:
    members = item["members"]
    current_ids = {member["id"] for member in members}
    available = [user for user in eligible if user["id"] not in current_ids]
    draft = ctx.get("draft") or {}
    editing = ctx.get("action") in {"admin_add_member", "admin_change_member", "admin_remove_member"} and draft.get("workspace") == item["id"]
    adding = editing and ctx["action"] == "admin_add_member"
    owners = active_owners(item)
    owner_names = "、".join(_account_label(member) for member in owners) or "待指定负责人"
    rows, confirmations = [], []
    for member in members:
        role = "负责人" if member["role"] == "owner" else "成员"
        status = ' <small class="admin-state disabled">已禁用</small>' if member["status"] == "disabled" else ""
        last_owner = len(owners) == 1 and owners[0]["id"] == member["id"]
        actions, confirmation = _member_actions(member, item, last_owner, ctx)
        confirmations.append(confirmation)
        rows.append(f'<li><span>{esc(_account_label(member))}{status}</span><span>{role}</span>{actions}</li>')
    roster = f'<ul class="admin-roster">{"".join(rows)}</ul>' if rows else '<p class="admin-empty-note">暂无成员。</p>'
    if available:
        choices = _options(available, draft.get("username", "") if adding else "", "选择业务账号")
        owner_selected = " selected" if adding and draft.get("role") == "owner" else ""
        roles = f'<option value="member">成员</option><option value="owner"{owner_selected}>负责人</option>'
        add = form(
            "/actions/admin_add_member", csrf_field(ctx["csrf"]) + hidden_fields({"workspace": item["id"]})
            + f'<label>新成员{_select("username", choices, required=True)}</label>'
            + f'<label>工作区角色{_select("role", roles)}</label>'
            + button("添加成员", variant="secondary", size="sm"), cls="admin-invite",
        )
    else:
        add = '<p class="admin-empty-note">没有可添加的业务账号。</p>'
    expanded = editing or ctx.get("expanded_workspace") == item["id"]
    return (
        f'<details class="admin-workspace"{" open" if expanded else ""}><summary>'
        f'<span class="admin-workspace-name">{_icon("chevron")}<strong>{esc(item["name"])}</strong>'
        '<span class="visually-hidden">，管理成员</span></span>'
        f'<span data-label="负责人">{esc(owner_names)}</span><span data-label="成员">{len(members)} 人</span>'
        f'<span class="admin-time" data-label="创建于">{_beijing_time(item.get("created_at"))}</span></summary>'
        f'<div class="admin-members"><h2>工作区成员</h2>{roster}{add}{"".join(confirmations)}</div></details>'
    )


def _workspaces(ctx: Mapping[str, Any]) -> str:
    workspaces = ctx["workspaces"]
    eligible = [user for user in ctx["users"] if user["status"] == "active" and user["role"] == "member"]
    creating = ctx.get("action") == "admin_create_workspace"
    draft = (ctx.get("draft") or {}) if creating else {}
    choices = _options(eligible, draft.get("owner", ""), "选择负责人")
    if eligible:
        create = form(
            "/actions/admin_create_workspace", csrf_field(ctx["csrf"])
            + '<div class="admin-inputs admin-inputs--pair"><label>工作区名称'
            f'<input name="name" value="{esc(draft.get("name"))}" required></label>'
            f'<label>负责人{_select("owner", choices, required=True)}</label></div>'
            + button("创建工作区"),
        )
    else:
        create = '<p>需要先有一个已启用的业务账号担任负责人。</p><a href="/admin?view=users#new-username">去创建业务账号</a>'
    if workspaces:
        listing = (
            '<div class="admin-workspace-labels" aria-hidden="true"><span>工作区名称</span><span>负责人</span>'
            '<span>成员数</span><span>创建时间</span></div>'
            + "".join(_workspace(item, eligible, ctx) for item in workspaces)
        )
    else:
        listing = '<div class="admin-empty"><h2>尚无工作区</h2><p>创建工作区并指定负责人后，可在这里管理成员。</p></div>'
    return (
        '<h1 class="page__title">工作区管理</h1>'
        f'<p class="admin-meta">共 {len(workspaces)} 个工作区</p>'
        + _disclosure("创建工作区", create, creating) + listing
    )


def _audit(ctx: Mapping[str, Any]) -> str:
    rows = []
    for item in ctx["audit"]:
        actor = item.get("actor_username") or {"cli": "本机命令行", "system": "系统"}.get(item["actor"], item["actor"])
        rows.append(
            f'<tr><td class="admin-time">{_beijing_time(item.get("created_at"))}</td>'
            f'<td>{esc(_ACTIONS.get(item["action"], item["action"]))}</td>'
            f'<td>{_identity(actor, item.get("actor_display_name"))}</td>'
            f'<td>{esc(item.get("note") or item["entity_id"])}</td></tr>'
        )
    listing = _table(("时间", "操作", "操作人", "详情"), rows, "log", "平台操作记录") if rows else (
        '<div class="admin-empty"><h2>暂无操作记录</h2></div>'
    )
    return '<h1 class="page__title admin-log-title">平台操作记录</h1>' + listing


def render_admin_page(ctx: Mapping[str, Any]) -> str:
    view = ctx.get("view", "users")
    if view not in _VIEWS:
        view = "users"
    sections = {"users": _users, "workspaces": _workspaces, "audit": _audit}
    user = ctx["user"]
    nav = []
    for key, label in _VIEWS.items():
        current = ' aria-current="page"' if view == key else ""
        nav.append(f'<a class="nav-item" href="/admin?view={key}"{current}>{_icon(key)}{label}</a>')
    origin = {"view": view}
    if view == "users" and ctx.get("status_filter") in {"active", "disabled"}:
        origin["status"] = ctx["status_filter"]
    if view == "workspaces" and ctx.get("expanded_workspace"):
        origin["expanded"] = ctx["expanded_workspace"]
    session_controls = account_controls(user, ctx["csrf"], origin="/admin?" + urlencode(origin))
    message = flash(ctx["msg"], ctx.get("msg_level", "info")) if ctx.get("msg") else ""
    scripts = '<script src="/static/local-nav.js"></script>' if view == "users" else ""
    if view != "audit":
        scripts += '<script src="/static/admin.js"></script>'
    return f"""<!doctype html>
<html lang="zh-CN" data-theme="{DEFAULT_THEME}" data-density="comfortable">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="theme-color" content="#e9eef2">
<title>{_VIEWS[view]} · 平台管理 · beamplanner</title>
<link rel="icon" href="/static/mark.svg" type="image/svg+xml">
<script src="/static/layout.js"></script>
<link rel="stylesheet" href="/static/theme.css">
<link rel="stylesheet" href="/static/style.css">
<link rel="stylesheet" href="/static/admin.css">
</head>
<body class="app admin">
<a class="skip-link" href="#content">跳到主要内容</a>
<header class="topbar admin-bar"><div class="brand admin-brand"><img src="/static/mark.svg" alt="" width="29" height="29"><div>beamplanner<span class="admin-area">平台管理</span></div></div>
<nav id="primary-nav" class="primary-nav admin-nav" aria-label="平台管理">{''.join(nav)}</nav>
<div class="shell-tools admin-session">{layout_toggle()}{session_controls}</div></header>
<main class="app__main" id="content" tabindex="-1"><div class="content"><div class="admin-inner">
{message}<section class="admin-section">{sections[view](ctx)}</section>
</div></div></main>
{scripts}</body></html>"""

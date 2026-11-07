"""平台管理页：用户、工作区与平台审计。独立于工作台外壳。"""

from __future__ import annotations

from typing import Any, Mapping

from ..components import button, csrf_field, form, hidden_fields
from ..format import esc, fmt_dt
from ..tokens import DEFAULT_THEME


def _user_rows(users: list[Mapping[str, Any]], csrf: str) -> str:
    rows = []
    for user in users:
        active = user.get("status") == "active"
        action = "禁用" if active else "启用"
        status = "active" if active else "disabled"
        rows.append(
            "<tr>"
            f'<td>{esc(user.get("username"))}</td>'
            f'<td>{esc(user.get("display_name"))}</td>'
            f'<td>{esc(user.get("role"))}</td>'
            f'<td>{esc(user.get("status"))}</td>'
            f'<td>{esc(fmt_dt(user.get("last_login_at")) if user.get("last_login_at") else "—")}</td>'
            "<td>"
            + form(
                "/actions/admin_user_status",
                csrf_field(csrf)
                + hidden_fields({"user_id": user.get("id"), "status": "disabled" if active else "active"})
                + button(action, variant="secondary", size="sm"),
                cls="admin__inline",
            )
            + "</td></tr>"
        )
    return "".join(rows)


def _workspace_rows(workspaces: list[Mapping[str, Any]]) -> str:
    rows = []
    for item in workspaces:
        rows.append(
            "<tr>"
            f'<td>{esc(item.get("name"))}</td>'
            f'<td>{esc(item.get("owners") or "—")}</td>'
            f'<td>{esc(item.get("member_count") or 0)}</td>'
            f'<td>{esc(fmt_dt(item.get("created_at")) if item.get("created_at") else "—")}</td>'
            "</tr>"
        )
    return "".join(rows)


def _audit_rows(items: list[Mapping[str, Any]]) -> str:
    if not items:
        return '<li class="admin__muted">暂无平台操作记录</li>'
    return "".join(
        f'<li><span>{esc(fmt_dt(item.get("created_at")) if item.get("created_at") else "—")}</span>'
        f'<strong>{esc(item.get("action"))}</strong>'
        f'<span>{esc(item.get("actor"))}</span>'
        f'<span class="admin__muted">{esc(item.get("note") or "")}</span></li>'
        for item in items
    )


def render_admin_page(ctx: Mapping[str, Any]) -> str:
    user = ctx.get("user") or {}
    csrf = str(ctx.get("csrf") or "")
    message = str(ctx.get("msg") or "")
    level = str(ctx.get("msg_level") or "info")
    flash = (
        f'<p class="admin__flash admin__flash--{esc(level)}" role="status">{esc(message)}</p>'
        if message
        else ""
    )
    create_user_form = form(
        "/actions/admin_create_user",
        csrf_field(csrf)
        + '<div class="admin__grid">'
        '<label class="admin__field"><span>用户名</span><input name="username" required autocomplete="off"></label>'
        '<label class="admin__field"><span>显示名</span><input name="display_name" autocomplete="off"></label>'
        '<label class="admin__field"><span>初始密码</span><input type="password" name="password" minlength="6" required autocomplete="new-password"></label>'
        '<label class="admin__field"><span>平台角色</span><select name="role">'
        '<option value="member">member</option><option value="admin">admin</option></select></label>'
        "</div>"
        f'<div class="admin__actions">{button("创建用户")}</div>',
    )
    create_workspace_form = form(
        "/actions/admin_create_workspace",
        csrf_field(csrf)
        + '<div class="admin__grid">'
        '<label class="admin__field"><span>工作区名称</span><input name="name" maxlength="60" required autocomplete="off"></label>'
        '<label class="admin__field"><span>owner 用户名</span><input name="owner" required autocomplete="off"></label>'
        "</div>"
        f'<div class="admin__actions">{button("创建工作区")}</div>',
    )
    logout = form(
        "/actions/logout",
        csrf_field(csrf) + button("退出", variant="secondary", size="sm"),
        cls="admin__inline",
    )
    return f"""<!doctype html>
<html lang="zh-CN" data-theme="{DEFAULT_THEME}" data-density="comfortable">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="theme-color" content="#e9eef2">
<title>平台管理 · beamplanner</title>
<link rel="icon" href="/static/mark.svg" type="image/svg+xml">
<link rel="stylesheet" href="/static/theme.css">
<link rel="stylesheet" href="/static/style.css">
<link rel="stylesheet" href="/static/admin.css">
</head>
<body class="admin">
<main class="admin__shell">
<header class="admin__head">
<div><p class="admin__brand">beamplanner</p><h1 class="admin__title">平台管理</h1>
<p class="admin__lede">管理账号与工作区。平台管理不读取各工作区的科研数据。</p></div>
<div class="admin__account"><span>{esc(user.get("display_name") or user.get("username") or "")}</span>{logout}</div>
</header>
{flash}
<section class="admin__section" aria-labelledby="sec-users">
<h2 id="sec-users">用户</h2>
<table class="admin__table"><thead><tr><th>用户名</th><th>显示名</th><th>角色</th><th>状态</th><th>最后登录</th><th>操作</th></tr></thead>
<tbody>{_user_rows(ctx.get("users") or [], csrf)}</tbody></table>
<h3>创建用户</h3>
{create_user_form}
</section>
<section class="admin__section" aria-labelledby="sec-workspaces">
<h2 id="sec-workspaces">工作区</h2>
<table class="admin__table"><thead><tr><th>名称</th><th>owner</th><th>成员数</th><th>创建时间</th></tr></thead>
<tbody>{_workspace_rows(ctx.get("workspaces") or [])}</tbody></table>
<h3>创建工作区</h3>
<p class="admin__note">owner 必须是已创建的业务账号；管理员默认不加入工作区。</p>
{create_workspace_form}
</section>
<section class="admin__section" aria-labelledby="sec-audit">
<h2 id="sec-audit">平台操作记录</h2>
<ul class="admin__audit">{_audit_rows(ctx.get("audit") or [])}</ul>
</section>
</main>
</body>
</html>"""
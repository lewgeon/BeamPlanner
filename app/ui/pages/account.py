"""个人账号资料和密码设置。"""

from __future__ import annotations

from typing import Any, Mapping

from ..components import button, csrf_field, page_head
from ..format import esc
from ..nav import BRAND_NAME, account_controls
from ..tokens import DEFAULT_THEME


def _password_field(name: str, label: str, *, current: bool = False) -> str:
    autocomplete = "current-password" if current else "new-password"
    limit = "" if current else ' minlength="6"'
    return (
        f'<label class="account-field"><span>{label}</span>'
        f'<input class="input" type="password" name="{name}" autocomplete="{autocomplete}"{limit} required></label>'
    )


def render_account(
    user: Mapping[str, Any],
    csrf: str,
    *,
    back: str = "/",
    error: str = "",
    draft_name: str | None = None,
    section: str = "",
    message: str = "",
) -> str:
    username = str(user.get("username") or "")
    forced = bool(user.get("must_change_password"))
    csrf_input = csrf_field(csrf)
    alert = f'<p role="alert" class="flash flash--error">{esc(error)}</p>' if error else ""
    notice = f'<p role="status" class="flash">{esc(message)}</p>' if message else ""
    title = "设置新密码" if forced else "账号设置"
    back_label = {"/admin": "返回平台管理", "/onboarding": "返回工作区入口"}.get(back, "返回工作台")
    back_link = "" if forced else f'<a class="btn btn--secondary btn--sm" href="{esc(back)}">{back_label}</a>'
    lede = f"已用临时密码登录 {username}。请设置个人密码后继续。" if forced else ""
    header = page_head(kicker="", title=title, lede=lede, actions=back_link)
    profile = ""
    if not forced:
        display_name = str(user.get("display_name") or "")
        value = draft_name if draft_name is not None else (display_name if display_name != username else "")
        profile = (
            '<section class="account-section" aria-labelledby="profile-heading"><h2 id="profile-heading">账号资料</h2>'
            '<form class="account-form" method="post" action="/actions/account_name">'
            f'{csrf_input}<dl class="account-record"><dt>用户名</dt><dd>{esc(username)}</dd></dl>'
            '<label class="account-field"><span>显示名 <small>选填</small></span>'
            f'<input class="input" name="display_name" value="{esc(value)}" '
            'autocomplete="nickname" aria-describedby="name-hint"></label>'
            '<p class="account-hint" id="name-hint">用于工作台和成员列表。留空时显示用户名。</p>'
            + (alert if section == "name" else "") + button("保存显示名", variant="secondary") + '</form></section>'
        )
    password_title = "" if forced else '<h2 id="password-heading">更改密码</h2>'
    password_form = (
        '<form class="account-form" method="post" id="password-form" action="/actions/account_password">'
        + csrf_input
        + ("" if forced else _password_field("current_password", "当前密码", current=True))
        + _password_field("new_password", "新密码")
        + '<p class="account-hint">至少 6 个字符，且与当前密码不同。</p>'
        + _password_field("confirm_password", "确认新密码")
        + '<label id="account-reveal" class="account-check" hidden><input type="checkbox">显示密码</label>'
        + (alert if forced or section == "password" else "")
        + button("保存并继续" if forced else "保存新密码")
        + ("" if forced else '<p class="account-hint">保存后，其他设备需要重新登录。</p>') + '</form>'
    )
    password = password_form if forced else f'<section class="account-section" aria-labelledby="password-heading">{password_title}{password_form}</section>'
    classes = "account-body account-body--first" if forced else "account-body"
    account = account_controls(user, csrf, current=True)
    return f"""<!doctype html>
<html lang="zh-CN" data-theme="{DEFAULT_THEME}">
<head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="theme-color" content="#e9eef2">
<title>{title} · beamplanner</title>
<link rel="icon" href="/static/mark.svg" type="image/svg+xml">
<link rel="stylesheet" href="/static/theme.css"><link rel="stylesheet" href="/static/style.css">
<link rel="stylesheet" href="/static/login.css">
</head>
<body class="app">
<a class="skip-link" href="#content">跳到主要内容</a>
<header class="topbar"><div class="brand"><img src="/static/mark.svg" alt="" width="24" height="24">{BRAND_NAME}</div>
<div class="shell-tools">{account}</div></header>
<main class="app__main" id="content" tabindex="-1"><div class="content"><div class="{classes}">
{header}{notice}{alert if not forced and section not in ("name", "password") else ""}{profile}{password}
</div></div></main>
<script src="/static/entry.js"></script></body></html>"""

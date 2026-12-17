"""个人账号资料和密码设置。"""

from __future__ import annotations

from typing import Any, Mapping

from ..components import button, csrf_field, page_head
from ..format import esc
from ..nav import BRAND_NAME, icon, logout_form
from ..tokens import DEFAULT_THEME


def _password_field(name: str, label: str, *, current: bool = False) -> str:
    autocomplete = "current-password" if current else "new-password"
    limit = "" if current else ' minlength="6"'
    hint = ' aria-describedby="password-hint"' if name == "new_password" else ""
    return (
        f'<label class="account-field" for="{name}">{label}</label>'
        f'<input class="input" id="{name}" type="password" name="{name}" autocomplete="{autocomplete}"'
        f'{limit}{hint} required>'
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
    form_context = csrf_field(csrf)
    if not forced:
        form_context += f'<input type="hidden" name="return_to" value="{esc(back)}">'
    alert = f'<p role="alert" tabindex="-1" autofocus class="account-error">{esc(error)}</p>' if error else ""
    notice = f'<p role="status" class="flash">{esc(message)}</p>' if message else ""
    title = "设置新密码" if forced else "账号设置"
    back_label = {"/admin": "返回平台管理", "/onboarding": "返回工作区入口"}.get(back.split("?")[0], "返回工作台")
    session_action = logout_form(csrf) if forced else (
        f'<a class="btn btn--sm account-back" href="{esc(back)}">{icon("back")}{back_label}</a>'
    )
    lede = f"已用临时密码登录 {username}。请设置个人密码后继续。" if forced else ""
    header = page_head(kicker="", title=title, lede=lede)
    profile = ""
    if not forced:
        display_name = str(user.get("display_name") or "")
        value = draft_name if draft_name is not None else (display_name if display_name != username else "")
        profile = (
            '<dl class="account-record"><dt>用户名</dt>'
            f'<dd dir="auto">{esc(username)}</dd></dl>'
            '<form class="account-form account-profile" method="post" action="/actions/account_name">'
            f'{form_context}<label class="account-field" for="display-name">显示名</label>'
            f'<input class="input" id="display-name" name="display_name" value="{esc(value)}" '
            'autocomplete="nickname" aria-describedby="name-hint">'
            '<p class="account-hint" id="name-hint">留空时，工作台和成员列表显示用户名。</p>'
            + (alert if section == "name" else "") + button("保存显示名") + '</form>'
        )
    password_form = (
        '<form class="account-form" method="post" id="password-form" action="/actions/account_password" novalidate>'
        + form_context
        + ("" if forced else _password_field("current_password", "当前密码", current=True))
        + _password_field("new_password", "新密码")
        + '<p class="account-hint" id="password-hint">至少 6 个字符，且与当前密码不同。</p>'
        + _password_field("confirm_password", "确认新密码")
        + '<label id="account-reveal" class="account-check" hidden><input type="checkbox">显示密码</label>'
        + (alert if forced or section == "password" else "")
        + ("" if forced else '<p class="account-note">更改密码后，其他会话需要重新登录。</p>')
        + button("保存并继续" if forced else "保存新密码") + '</form>'
    )
    opened = " open" if section == "password" and error else ""
    password = password_form if forced else (
        f'<details class="account-security"{opened}><summary>{icon("lock")}更改密码{icon("chevron")}</summary>'
        f'{password_form}</details>'
    )
    classes = "account-sheet account-sheet--first" if forced else "account-sheet"
    return f"""<!doctype html>
<html lang="zh-CN" data-theme="{DEFAULT_THEME}">
<head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="theme-color" content="#e9eef2">
<title>{title} · {BRAND_NAME}</title>
<link rel="icon" href="/static/mark.svg" type="image/svg+xml">
<link rel="stylesheet" href="/static/theme.css"><link rel="stylesheet" href="/static/style.css">
<link rel="stylesheet" href="/static/account.css">
</head>
<body class="app">
<a class="skip-link" href="#content">跳到主要内容</a>
<header class="topbar"><div class="brand"><img src="/static/mark.svg" alt="" width="24" height="24">{BRAND_NAME}</div>
<div class="shell-tools">{session_action}</div></header>
<main class="app__main {classes}" id="content" tabindex="-1"><div class="content">
{header}{notice}{alert if not forced and section not in ("name", "password") else ""}{profile}{password}
</div></main>
<script src="/static/entry.js"></script></body></html>"""

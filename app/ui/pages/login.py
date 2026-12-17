"""登录页：独立于工作台外壳，不渲染导航。"""

from __future__ import annotations

from urllib.parse import quote

from ..components import button, csrf_field
from ..format import esc
from ..nav import BRAND_NAME
from ..tokens import DEFAULT_THEME


def render_login(csrf: str, username: str = "", *, username_error: str = "", password_error: str = "",
                 notice: str = "", account_contact: str = "", recovery_contact: str = "") -> str:
    def field_attributes(error: str, focus: bool) -> str:
        return (' aria-invalid="true"' if error else "") + (" autofocus" if focus else "")

    def contact_link(address: str, subject: str) -> str:
        if not address:
            return ""
        href = f"mailto:{quote(address, safe='@')}?subject={quote(subject, safe='')}"
        return f'<p class="login-help__contact"><a href="{esc(href)}">{esc(address)}</a></p>'

    focus_password = not username_error and bool(password_error or notice)
    return f"""<!doctype html>
<html lang="zh-CN" data-theme="{DEFAULT_THEME}" data-density="comfortable">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="theme-color" content="#e9eef2">
<title>{"登录未完成" if username_error or password_error or notice else "登录"} · {BRAND_NAME}</title>
<link rel="icon" href="/static/mark.svg" type="image/svg+xml">
<link rel="manifest" href="/static/desktop.webmanifest">
<link rel="stylesheet" href="/static/theme.css">
<link rel="stylesheet" href="/static/style.css">
<link rel="stylesheet" href="/static/login.css">
</head>
<body class="login">
<main class="login__panel" aria-labelledby="login-title">
<header class="login__heading">
<h1 id="login-title">账号登录</h1>
<span class="brand"><img src="/static/mark.svg" alt="" width="18" height="18">{BRAND_NAME}</span>
</header>
<form class="login__form" method="post" action="/actions/login" novalidate>
{csrf_field(csrf)}
<div class="login__field"><label for="login-user">用户名</label>
<input id="login-user" class="input" type="text" name="username" value="{esc(username)}" autocomplete="username" autocapitalize="none" spellcheck="false" required aria-describedby="login-user-error"{field_attributes(username_error, bool(username_error))}>
<p class="login__error" aria-live="polite" id="login-user-error">{esc(username_error)}</p></div>
<div class="login__field">
<div class="login__label"><label for="login-password">密码</label>
<a class="login__link" id="recover-link" href="#recover-account">忘记密码？</a></div>
<div class="login__password"><input id="login-password" class="input" type="password" name="password" autocomplete="current-password" spellcheck="false" autocapitalize="none" required aria-describedby="login-password-error"{field_attributes(password_error, focus_password)}>
<button type="button" id="password-toggle" aria-controls="login-password" aria-label="显示密码" title="显示密码" hidden>
<svg width="19" height="19" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linejoin="round" stroke-linecap="round" aria-hidden="true">
<g class="eye-open"><path d="M2 12s3.7-7 10-7 10 7 10 7-3.7 7-10 7S2 12 2 12Z"/><circle cx="12" cy="12" r="3"/></g>
<g class="eye-closed"><path d="M3 3l18 18M10.6 5.1 12 5c6.3 0 10 7 10 7a20.7 20.7 0 0 1-3.1 3.9m-3.2 2.2A8.7 8.7 0 0 1 12 19C5.7 19 2 12 2 12a20.5 20.5 0 0 1 4.3-5M9.9 9.9a3 3 0 0 0 4.2 4.2"/></g>
</svg></button></div>
<p class="login__error" aria-live="polite" id="login-password-error">{esc(password_error or notice)}</p></div>
{button("登录")}
</form>
<footer><a class="login__link" id="open-link" href="#open-account">如何开通账号？</a></footer>
</main>
<section class="login-help" id="recover-account" tabindex="-1" aria-labelledby="recover-heading">
<h2 id="recover-heading">找回密码</h2>
<p>联系台站运维人员并提供用户名。核实身份后，你会收到临时密码，登录时可设置新密码。</p>
{contact_link(recovery_contact, f"{BRAND_NAME} 密码恢复")}
<a class="login__link" href="#recover-link">返回登录</a>
</section>
<section class="login-help" id="open-account" tabindex="-1" aria-labelledby="open-heading">
<h2 id="open-heading">开通台站账号</h2>
<p>联系平台管理员，说明需要加入的观测站。收到用户名和临时密码后，即可在此登录。</p>
{contact_link(account_contact, f"{BRAND_NAME} 账号开通")}
<a class="login__link" href="#open-link">返回登录</a>
</section>
<script src="/static/entry.js"></script>
</body>
</html>"""

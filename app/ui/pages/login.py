"""登录页：独立于工作台外壳，不渲染导航。"""

from __future__ import annotations

from ..components import button, csrf_field
from ..format import esc
from ..nav import BRAND_NAME
from ..tokens import DEFAULT_THEME


def render_login(csrf: str, username: str = "", *, username_error: str = "", password_error: str = "",
                 notice: str = "") -> str:
    def field_attributes(error: str, focus: bool) -> str:
        return (' aria-invalid="true"' if error else "") + (" autofocus" if focus else "")

    def field_error(field_id: str, message: str) -> str:
        hidden = "" if message else " hidden"
        return f'<p class="login__error" id="{field_id}-error"{hidden}>{esc(message)}</p>'

    focus_password = not username_error and bool(password_error or notice)
    notice_html = f'<p class="login__error" id="login-notice" role="alert">{esc(notice)}</p>' if notice else ""
    password_description = "login-password-error login-notice" if notice else "login-password-error"
    return f"""<!doctype html>
<html lang="zh-CN" data-theme="{DEFAULT_THEME}" data-density="comfortable">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="theme-color" content="#e9eef2">
<title>{"登录未完成" if username_error or password_error or notice else "登录"} · beamplanner</title>
<link rel="icon" href="/static/mark.svg" type="image/svg+xml">
<link rel="manifest" href="/static/desktop.webmanifest">
<link rel="stylesheet" href="/static/theme.css">
<link rel="stylesheet" href="/static/style.css">
<link rel="stylesheet" href="/static/login.css">
</head>
<body class="login">
<main class="login__panel">
<header class="login__identity">
<div class="brand"><img src="/static/mark.svg" alt="" width="32" height="32">{BRAND_NAME}</div>
<span>行星雷达观测规划</span>
</header>
<div class="login__content">
<h1 class="page__title">账号登录</h1>
<form class="login__form" method="post" action="/actions/login" novalidate>
{csrf_field(csrf)}
<div class="login__field"><label for="login-user">用户名</label>
<input id="login-user" class="input" type="text" name="username" value="{esc(username)}" autocomplete="username" autocapitalize="none" spellcheck="false" required aria-describedby="login-user-error"{field_attributes(username_error, not focus_password)}>
{field_error("login-user", username_error)}</div>
<div class="login__field"><label for="login-password">密码</label>
<div class="login__password"><input id="login-password" class="input" type="password" name="password" autocomplete="current-password" spellcheck="false" autocapitalize="none" required aria-describedby="{password_description}"{field_attributes(password_error, focus_password)}>
<button type="button" id="password-toggle" aria-controls="login-password" aria-label="显示密码" hidden>显示</button></div>
{field_error("login-password", password_error)}{notice_html}</div>
{button("登录")}
</form>
<p class="login__note">开通账号请联系平台管理员。<br>忘记密码请联系台站运维人员。</p>
</div>
</main>
<script src="/static/entry.js"></script>
</body>
</html>"""

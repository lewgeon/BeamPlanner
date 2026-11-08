"""登录页：独立于工作台外壳，不渲染导航。"""

from __future__ import annotations

from ..components import button, csrf_field
from ..format import esc
from ..nav import BRAND_NAME
from ..tokens import DEFAULT_THEME


def render_login(csrf: str, username: str = "", error: str = "") -> str:
    error_block = (
        f'<p class="flash flash--error" id="login-error" role="alert">{esc(error)}</p>' if error else ""
    )
    username_focus = "" if error and username else " autofocus"
    password_focus = " autofocus" if error and username else ""
    error_reference = ' aria-describedby="login-error"' if error else ""
    return f"""<!doctype html>
<html lang="zh-CN" data-theme="{DEFAULT_THEME}" data-density="comfortable">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="theme-color" content="#e9eef2">
<title>登录 · beamplanner</title>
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
{error_block}
<form class="login__form" method="post" action="/actions/login">
{csrf_field(csrf)}
<div class="login__field"><label for="login-user">用户名</label>
<input id="login-user" class="input" type="text" name="username" value="{esc(username)}" autocomplete="username" autocapitalize="none" spellcheck="false" required{username_focus}></div>
<div class="login__field"><label for="login-password">密码</label>
<div class="login__password"><input id="login-password" class="input" type="password" name="password" autocomplete="current-password" required{password_focus}{error_reference}>
<button type="button" id="password-toggle" aria-controls="login-password" aria-label="显示密码" hidden>显示</button></div></div>
{button("登录")}
</form>
<details class="login__note"><summary>开通账号或找回密码</summary>
<p>开通账号请联系平台管理员。忘记密码时，请联系台站管理员协助运维人员重置密码。</p></details>
</div>
</main>
<script src="/static/entry.js"></script>
</body>
</html>"""

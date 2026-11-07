"""登录页：独立于工作台外壳，不渲染导航。"""

from __future__ import annotations

from ..format import esc
from ..tokens import DEFAULT_THEME


def render_login(csrf: str, username: str = "", error: str = "") -> str:
    error_block = (
        f'<p class="login__error" role="alert">{esc(error)}</p>' if error else ""
    )
    return f"""<!doctype html>
<html lang="zh-CN" data-theme="{DEFAULT_THEME}" data-density="comfortable">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="theme-color" content="#e9eef2">
<title>登录 · beamplanner</title>
<link rel="icon" href="/static/mark.svg" type="image/svg+xml">
<link rel="stylesheet" href="/static/theme.css">
<link rel="stylesheet" href="/static/style.css">
<link rel="stylesheet" href="/static/login.css">
</head>
<body class="login">
<main class="login__panel">
<div class="login__brand">beamplanner</div>
<h1 class="login__title">登录</h1>
<p class="login__lede">使用观测站账号进入工作台。</p>
{error_block}
<form class="login__form" method="post" action="/actions/login">
<input type="hidden" name="csrf" value="{esc(csrf)}">
<label class="login__field"><span>用户名</span><input name="username" value="{esc(username)}" autocomplete="username" required autofocus></label>
<label class="login__field"><span>密码</span><input type="password" name="password" autocomplete="current-password" required></label>
<button class="login__submit" type="submit">登录</button>
</form>
<p class="login__note">账号由管理员创建，不开放自助注册。</p>
</main>
</body>
</html>"""
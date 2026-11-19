"""工作台共用的 HTML 文档与静态资源入口。"""

from __future__ import annotations

from typing import Any, Mapping

from .components import flash
from .format import esc
from .nav import BRAND_NAME, PAGE_LABELS, render_topbar
from .tokens import DEFAULT_THEME, THEMES


def document(ctx: Mapping[str, Any], body: str) -> str:
    tab = ctx["tab"]
    spec = THEMES[ctx["theme"]]
    message = flash(ctx["msg"], ctx["msg_level"]) if ctx["msg"] else ""
    page_css = {"catalog": "catalog", "equipment": "equipment"}.get(tab, "operations")
    needs_creation_form = tab == "equipment" and not ctx.get("profile")
    creation_css = '<link rel="stylesheet" href="/static/onboarding.css">' if needs_creation_form else ""
    release = esc(getattr(ctx.get("settings"), "release_id", ""))
    page_script = {"catalog": "catalog", "events": "operations", "schedule": "operations"}.get(tab)
    local_scripts = (
        '<script src="/static/local-nav.js"></script>'
        f'<script src="/static/{page_script}.js"></script>' if page_script else ""
    )
    if needs_creation_form or (tab == "equipment" and ctx.get("edit_equipment")):
        local_scripts = '<script src="/static/entry.js"></script>'
    return f"""<!doctype html>
<html lang="zh-CN" data-theme="{spec.key}" data-density="{spec.density}">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="theme-color" content="#e9eef2">
<title>{esc(PAGE_LABELS[tab])} · {BRAND_NAME}</title>
<link rel="icon" href="/static/mark.svg" type="image/svg+xml">
<link rel="manifest" href="/static/desktop.webmanifest">
<script src="/static/layout.js"></script>
<link rel="stylesheet" href="/static/theme.css">
<link rel="stylesheet" href="/static/style.css">
<link rel="stylesheet" href="/static/{page_css}.css">
{creation_css}
</head>
<body class="app" data-workspace="{esc(ctx["workspace"]["id"])}" data-notification-cursor="{esc(ctx["notification_cursor"])}" data-themes="{' '.join(THEMES)}" data-theme-default="{DEFAULT_THEME}" data-page="{esc(tab)}" data-account-view-fields="{esc(' '.join(ctx['account_view_fields']))}">
<a class="skip-link" href="#content">跳到主要内容</a>
{render_topbar(ctx)}
<div class="app__main">
<main class="content" id="content" tabindex="-1"><div class="content__inner">
{message}{body}
</div></main>
<footer class="footer"><span>合成观测数据 · SQLite · 规则解释</span><span>{release}</span></footer>
</div>
<script src="/static/app.js"></script>
{local_scripts}
</body></html>"""

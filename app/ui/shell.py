"""工作台共用的 HTML 文档与静态资源入口。"""

from __future__ import annotations

from typing import Any, Mapping

from .components import flash
from .format import esc
from .nav import BRAND_NAME, PAGE_LABELS, render_topbar
from .tokens import DEFAULT_THEME, THEMES


def document(ctx: Mapping[str, Any], body: str, *, planning: bool = False) -> str:
    """输入页面上下文和主体 HTML，输出完整的 HTML 文档。
    唯一一次调用就是在 app/ui/__init__.py。

    按当前 tab 选择页面样式与脚本，按主题令牌设置 html 的主题与密度，
    并输出顶栏、消息条、页脚和静态资源引用；设备首次配置与编辑时改用
    entry.js 与 onboarding.css。

    Args:
        ctx: 页面上下文，需含 tab、theme、workspace、notification_cursor、
            msg、msg_level、account_view_fields；可选 profile、settings、
            edit_equipment。
        body: 页面主体 HTML，插入 main 内容区。

    Returns:
        带 doctype、head、body 的完整 HTML 文档。
    """
    tab = ctx["tab"]
    spec = THEMES[ctx["theme"]]
    message = flash(ctx["msg"], ctx["msg_level"]) if ctx["msg"] and not planning else ""
    page_css = {"catalog": "catalog", "equipment": "equipment"}.get(tab, "operations")
    needs_creation_form = tab == "equipment" and not ctx.get("profile")
    creation_css = '<link rel="stylesheet" href="/static/onboarding.css">' if needs_creation_form else ""
    planning_css = ('<link rel="stylesheet" href="/static/operations.css">' if tab == "catalog" else
                    '<link rel="stylesheet" href="/static/catalog.css">' if ctx.get("planning_catalog") else "")
    planning_script = '<script src="/static/planning.js"></script>' if tab in {"catalog", "proposal"} else ""
    release = esc(getattr(ctx.get("settings"), "release_id", ""))
    source = getattr(ctx.get("settings"), "target_source", "demo")
    data_label = "真实目标库 · 本站模型估算" if source == "real" else "合成观测数据"
    page_script = ("catalog" if ctx.get("planning_catalog") else
                   {"catalog": "catalog", "events": "operations", "schedule": "operations"}.get(tab))
    local_scripts = (
        '<script src="/static/local-nav.js"></script>'
        + ('<script src="/static/time-tooltip.js"></script>' if page_script == "catalog" or tab == "schedule" else "")
        + f'<script src="/static/{page_script}.js"></script>' if page_script else ""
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
{planning_css}
</head>
<body class="app" data-workspace="{esc(ctx["workspace"]["id"])}" data-view-scope="{esc(ctx["user"]["id"])}" data-notification-cursor="{esc(ctx["notification_cursor"])}" data-themes="{' '.join(THEMES)}" data-theme-default="{DEFAULT_THEME}" data-page="{esc(tab)}" data-account-view-fields="{esc(' '.join(ctx['account_view_fields']))}">
<a class="skip-link" href="#content">跳到主要内容</a>
{render_topbar(ctx)}
<div class="app__main">
<main class="content" id="content" tabindex="-1"><div class="content__inner">
{message}{body}
</div></main>
<footer class="footer"><span>{data_label} · SQLite · 规则解释</span><span>{release}</span></footer>
</div>
<script src="/static/app.js"></script>
{planning_script}
{local_scripts}
</body></html>"""

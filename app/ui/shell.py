"""整站骨架（契约：C-SHELL@1）。

``document()`` 是唯一输出 ``<html>`` / ``<head>`` / ``<body>`` 的地方，
页面函数只输出内容片段。
"""

from __future__ import annotations

from typing import Any, Mapping

from .components import flash
from .format import esc
from .nav import BRAND_NAME, render_sidebar, render_topbar
from .tokens import DEFAULT_THEME, THEMES


def _theme_key(ctx: Mapping[str, Any]) -> str:
    raw = ctx.get("theme")
    if isinstance(raw, str) and raw in THEMES:
        return raw
    return DEFAULT_THEME


def document(ctx: Mapping[str, Any], body: str) -> str:
    """把页面内容片段包裹为目标骨架：侧栏 + 顶栏 + 内容 + 页脚。"""
    theme_key = _theme_key(ctx)
    spec = THEMES[theme_key]

    workspace = ctx.get("workspace") or {}
    workspace_id = esc(workspace.get("id"))
    cursor = ctx.get("notification_cursor")
    cursor_value = esc(0 if cursor is None else cursor)

    settings = ctx.get("settings")
    release_id = esc(getattr(settings, "release_id", "") or "")

    message = ctx.get("msg") or ""
    flash_html = ""
    if message:
        level = str(ctx.get("msg_level") or "info")
        flash_html = flash(str(message), level)

    themes = " ".join(THEMES)
    return f"""<!doctype html>
<html lang="zh-CN" data-theme="{esc(theme_key)}" data-density="{esc(spec.density)}">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="light dark">
<title>{esc(BRAND_NAME)} · 雷达观测规划与目标响应</title>
<link rel="stylesheet" href="/static/theme.css">
<link rel="stylesheet" href="/static/style.css">
</head>
<body class="app" data-workspace="{workspace_id}" data-notification-cursor="{cursor_value}" data-themes="{esc(themes)}" data-theme-default="{esc(DEFAULT_THEME)}" data-sidebar="expanded">
{render_sidebar(ctx)}
<div class="scrim" id="sidebar-scrim" hidden></div>
<div class="app__main">
{render_topbar(ctx)}
<main class="content"><div class="content__inner">
{flash_html}
{body}
</div></main>
<footer class="footer">
<span>{esc(BRAND_NAME)} v0.2 · release {release_id}</span>
<span>当前为合成工作区；年度目录仅为生成时已知目标，不代表设备空闲或获准使用。</span>
</footer>
</div>
<script src="/static/app.js"></script>
</body>
</html>"""


__all__ = ["document"]
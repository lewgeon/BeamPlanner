"""可复用 HTML 组件。

所有函数都返回可安全嵌入的 HTML 片段，不读取全局状态、不做 I/O、不依赖
``ctx``。以 ``_html`` 结尾或文档注明“安全 HTML 片段”的参数由调用方负责
构造；其余外部数据一律经 ``esc`` 转义。
"""

from __future__ import annotations

from typing import Any, Literal, Mapping, Sequence

from beamplanner_status import (
    ACTIVE,
    BLOCKED,
    CONFIRMED,
    DUPLICATE,
    FEASIBILITY_URGENCY,
    INFORMATION_NEEDED,
    INSUFFICIENT,
    INSERTED,
    NOMINAL,
    PUBLISHED,
    QUALIFIED,
    READY,
    REJECTED,
    UNKNOWN,
    UNSUPPORTED,
    UTILITY,
)
from .format import esc, label_of

Tone = Literal["ok", "pending", "info", "warn", "danger", "muted", "plain"]

# 新语义类 + 旧类名别名（C-CLASSES@1“只增不删”）双写，保证样式任务并行时
# 既有样式规则仍然命中。
_BADGE_ALIAS: dict[str, str] = {
    "ok": "approved",
    "pending": "pending",
    "info": "info",
    "warn": "warn",
    "danger": "rejected",
    "muted": "expired",
    "plain": "plain",
}

_STATUS_TONE: dict[str, str] = {
    QUALIFIED: "ok",
    NOMINAL: "info",
    UNKNOWN: "muted",
    UNSUPPORTED: "muted",
    INSUFFICIENT: "danger",
    PUBLISHED: "ok",
    BLOCKED: "danger",
    READY: "pending",
    REJECTED: "danger",
    CONFIRMED: "ok",
    ACTIVE: "ok",
    DUPLICATE: "muted",
    INSERTED: "ok",
}

_RANKING_TONE: dict[str, str] = {
    UTILITY: "ok",
    FEASIBILITY_URGENCY: "pending",
    INFORMATION_NEEDED: "info",
}

def quality_label(value: str | None, *, short: bool = False) -> str:
    label = {QUALIFIED: "达标", INSUFFICIENT: "未达标"}.get(value, "待确认")
    return label if short else "预测质量" + label


def badge(label: str, tone: Tone = "plain") -> str:
    """状态徽章：颜色 + 文本双通道，文本永不为空。"""
    tone = tone if tone in _BADGE_ALIAS else "plain"
    alias = _BADGE_ALIAS[tone]
    text = esc(label) or "—"
    return f'<span class="badge badge--{tone} {alias}">{text}</span>'


def status_badge(
    value: str,
    *,
    kind: str = "feasibility",
    labels: Mapping[str, Mapping[str, str]] | None = None,
) -> str:
    """把业务状态枚举渲染为徽章；标签来自 ``ctx["labels"]``。"""
    group = "ranking" if kind == "ranking" else "feasibility"
    text = quality_label(value) if kind == "quality" else label_of(labels, group, value)
    table = _RANKING_TONE if kind == "ranking" else _STATUS_TONE
    tone = table.get(value, "plain")
    return badge(text, tone)  # type: ignore[arg-type]


def button(
    label: str,
    *,
    variant: Literal["primary", "secondary", "danger", "ghost"] = "primary",
    size: Literal["md", "sm"] = "md",
    type_: str = "submit",
    disabled: bool = False,
    attrs: str = "",
) -> str:
    """按钮组件；``attrs`` 为调用方构造的额外属性片段。"""
    classes = [f"btn btn--{variant}"]
    if variant == "secondary":
        classes.append("secondary")
    elif variant == "danger":
        classes.append("danger")
    if size == "sm":
        classes.extend(["btn--sm", "small"])
    disabled_attr = " disabled" if disabled else ""
    extra = f" {attrs}" if attrs else ""
    joined = " ".join(classes)
    return (
        f'<button type="{esc(type_)}" class="{joined}"{disabled_attr}{extra}>'
        f"{esc(label)}</button>"
    )


def form(action: str, inner: str, *, method: str = "post", cls: str = "") -> str:
    """表单外壳；``inner`` 为安全 HTML 片段。"""
    cls_attr = f' class="{esc(cls)}"' if cls else ""
    return f'<form method="{esc(method)}" action="{esc(action)}"{cls_attr}>{inner}</form>'


def csrf_field(token: str) -> str:
    """CSRF 隐藏字段，字段名固定为 ``csrf``。"""
    return f'<input type="hidden" name="csrf" value="{esc(token)}">'


def hidden_field(name: str, value: Any) -> str:
    """单个隐藏字段；``None`` 归一为空串，避免输出字面量空值。"""
    return f'<input type="hidden" name="{esc(name)}" value="{esc(value)}">'


def hidden_fields(values: Mapping[str, Any]) -> str:
    """按映射插入顺序输出多个隐藏字段。"""
    return "".join(hidden_field(name, value) for name, value in values.items())


def notice(title: str, text: str, *, tone: Literal["info", "warn"] = "warn") -> str:
    """提示块；``title`` 为加粗引导语。"""
    classes = "notice" if tone == "info" else f"notice notice--{tone}"
    head = f"<strong>{esc(title)}</strong>" if title else ""
    return f'<div class="{classes}">{head}{esc(text)}</div>'


def flash(message: str, level: str = "info") -> str:
    """页面级 flash 提示。"""
    level = level if level in {"info", "warn", "error"} else "info"
    classes = f"flash flash--{level}"
    if level in {"warn", "error"}:
        classes += f" {level}"
    return f'<div class="{classes}" role="status">{esc(message)}</div>'


def panel(
    title: str,
    body: str,
    *,
    id: str | None = None,
    level: int = 2,
    lead: str = "",
    actions: str = "",
    cls: str = "",
) -> str:
    """卡片/面板；标题层级默认 ``h2``，``level=3`` 时输出 ``h3``。"""
    tag = "h3" if level == 3 else "h2"
    id_attr = f' id="{esc(id)}"' if id else ""
    classes = "panel" if not cls else f"panel {esc(cls)}"
    lead_html = f'<p class="panel__lead muted">{esc(lead)}</p>' if lead else ""
    actions_html = f'<div class="panel__actions">{actions}</div>' if actions else ""
    return (
        f'<section class="{classes}"{id_attr}>'
        f'<div class="panel__head"><div><{tag} class="panel__title">{esc(title)}</{tag}>'
        f"{lead_html}</div>{actions_html}</div>"
        f'<div class="panel__body">{body}</div></section>'
    )


def page_head(
    *,
    kicker: str,
    title: str,
    lede: str = "",
    actions: str = "",
    chips: str = "",
) -> str:
    """页面标题区；全站唯一 ``<h1>`` 由此输出。"""
    kicker_html = f'<p class="page__kicker kicker">{esc(kicker)}</p>' if kicker else ""
    lede_html = f'<p class="page__lede muted">{esc(lede)}</p>' if lede else ""
    actions_html = f'<div class="page__actions">{actions}</div>' if actions else ""
    chips_html = f'<div class="chips">{chips}</div>' if chips else ""
    return (
        f'<header class="page__head"><div>{kicker_html}'
        f'<h1 class="page__title">{esc(title)}</h1>{lede_html}</div>'
        f"{actions_html}{chips_html}</header>"
    )


def subnav(
    items: Sequence[tuple[str, str]],
    *,
    active: str | None = None,
    label: str = "本页区块",
) -> str:
    """页内锚点式二级导航；不改变 URL 查询参数。"""
    links = []
    for anchor_id, text in items:
        is_active = active is not None and anchor_id == active
        classes = "subnav__item"
        current = ""
        if is_active:
            classes += " subnav__item--active"
            current = ' aria-current="true"'
        links.append(
            f'<a class="{classes}" href="#{esc(anchor_id)}"{current}>{esc(text)}</a>'
        )
    return f'<nav class="subnav" aria-label="{esc(label)}">{"".join(links)}</nav>'


def section(
    section_id: str,
    *,
    title: str,
    lead: str = "",
    actions: str = "",
    body: str,
) -> str:
    """带锚点的页面区块；外层标题固定为 ``h2``。"""
    lead_html = f'<p class="muted">{esc(lead)}</p>' if lead else ""
    actions_html = f'<div class="section__actions">{actions}</div>' if actions else ""
    return (
        f'<section class="section" id="{esc(section_id)}">'
        f'<div class="section-head"><div><h2>{esc(title)}</h2>{lead_html}</div>'
        f"{actions_html}</div>{body}</section>"
    )


def table(
    headers: Sequence[tuple[str, str]],
    rows: str,
    *,
    caption: str = "",
    empty_title: str = "暂无数据",
    empty_hint: str = "",
    compact: bool = False,
    zebra: bool = False,
) -> str:
    """数据表格；``rows`` 为已构造的 ``<tr>`` 片段，空时输出空状态行。"""
    classes = ["table"]
    if compact:
        classes.append("table--compact")
    if zebra:
        classes.append("table--zebra")
    head_cells = "".join(
        f'<th scope="col" class="table__num">{esc(label)}</th>'
        if align == "right"
        else f'<th scope="col">{esc(label)}</th>'
        for label, align in headers
    )
    caption_html = (
        f'<caption class="table__caption visually-hidden">{esc(caption)}</caption>'
        if caption
        else ""
    )
    if rows:
        body = rows
    else:
        colspan = max(1, len(headers))
        empty_parts = [f'<p class="empty-state__title">{esc(empty_title)}</p>']
        if empty_hint:
            empty_parts.append(f'<p class="empty-state__hint">{esc(empty_hint)}</p>')
        body = (
            f'<tr><td colspan="{colspan}">'
            f'<div class="empty-state empty">{"".join(empty_parts)}</div>'
            f"</td></tr>"
        )
    joined = " ".join(classes)
    return (
        f'<div class="table-wrap"><table class="{joined}">{caption_html}'
        f'<thead class="table__head"><tr>{head_cells}</tr></thead>'
        f"<tbody>{body}</tbody></table></div>"
    )


def td(
    value: Any,
    *,
    numeric: bool = False,
    mono: bool = False,
    first: bool = False,
) -> str:
    """普通文本单元格；值会先做 HTML 转义。含链接的单元格由调用方直接构造。"""
    classes = []
    if numeric:
        classes.append("table__num")
    if mono:
        classes.append("table__mono")
    if first:
        classes.append("table__first")
    attr = f' class="{" ".join(classes)}"' if classes else ""
    return f"<td{attr}>{esc(value)}</td>"


def field_list(rows: Sequence[tuple[str, str]], *, columns: int = 2) -> str:
    """``<dl>`` 字段列表；值参数为安全 HTML 片段（调用方须自行转义文本）。"""
    inner = "".join(
        f'<div class="fields__row"><dt class="fields__term">{esc(term)}</dt>'
        f'<dd class="fields__value">{value}</dd></div>'
        for term, value in rows
    )
    return f'<dl class="fields" data-columns="{int(columns)}">{inner}</dl>'


def rules(items: Sequence[str], *, empty: str = "未记录") -> str:
    """规则/条目列表；空集合时给出可读占位文本。"""
    rendered = "".join(f"<li>{esc(item)}</li>" for item in items)
    if not rendered:
        return f'<ul class="rules"><li class="muted">{esc(empty)}</li></ul>'
    return f'<ul class="rules">{rendered}</ul>'


def empty_state(title: str, hint: str, *, action: str = "") -> str:
    """空状态：说明“当前发生了什么”与“下一步可做什么”。"""
    action_html = f'<div class="empty-state__action">{action}</div>' if action else ""
    return (
        f'<div class="empty-state empty">'
        f'<p class="empty-state__title">{esc(title)}</p>'
        f'<p class="empty-state__hint">{esc(hint)}</p>{action_html}</div>'
    )


__all__ = [
    "Tone",
    "badge",
    "button",
    "csrf_field",
    "empty_state",
    "esc",
    "field_list",
    "flash",
    "form",
    "hidden_field",
    "hidden_fields",
    "notice",
    "page_head",
    "panel",
    "rules",
    "section",
    "status_badge",
    "subnav",
    "table",
    "td",
]

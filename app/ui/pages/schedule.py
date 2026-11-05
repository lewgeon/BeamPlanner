"""设备日程工作区页（契约：C-PAGE-CONTENT@1 的 schedule 清单）。

页面结构（R5.1：页面标题 → 页内二级导航 → 主要区块 → 次要区块）：

- 页头：``simulation=true`` 标记 + 「用户确认方案不等于取得真实台站许可」说明；
- 主列：``sec-preview``（仅 ``ctx["preview"]`` 存在时）→ ``sec-version``
  → ``sec-items``；
- 右栏：``sec-history`` → ``sec-boundary``。

硬约束：

- 确认按钮的 ``disabled`` 语义保持不变：``preview.status != "ready"`` 或独立
  校验未通过时禁用，但按钮始终可见（C-FORM-CONTRACT@1、R4.7）；
- ``note`` 为可选文本输入并带关联 ``<label>``，字段名仍为 ``note``；
- 时间轴 ``kind`` 只允许 ``reservation`` / ``outage`` / ``task`` /
  ``proposal``，``locked`` 为叠加态；5 项图例由 :func:`timeline` 固定输出；
- 页内链接一律经 :func:`page_url` 生成（C-URL-SCHEME@1）；
- 只消费 ``ctx`` 与 ``app/ui`` 组件，不导入任何业务实现（C-CTX@1、R6.1）。
"""

from __future__ import annotations

from typing import Any, Mapping, Sequence

from ..components import (
    button,
    chip,
    csrf_field,
    empty_state,
    field_list,
    form,
    hidden_fields,
    legend_items,
    page_head,
    panel,
    rules,
    section,
    subnav,
    table,
    td,
    timeline,
)
from ..format import MISSING, esc, fmt_dt, fmt_text
from ..nav import page_url

# 时间轴图例中可独立作为 ``kind`` 的类别；``locked`` 是叠加态而非独立 kind。
_TIMELINE_KINDS = frozenset({"reservation", "outage", "task", "proposal"})

# 类型列的中文显示复用时间轴图例（唯一来源，避免在页面内复制枚举字典）。
_KIND_LABELS: dict[str, str] = dict(legend_items())

# 边界规则四条原文（R5.4、C-PAGE-CONTENT@1）：不得改写、不得删减。
_BOUNDARY_RULES = (
    "用户拒绝或暂缓不改变正式日程。",
    "确认时基准版本变化必须重新预览。",
    "重复确认使用同一幂等键返回已有结果。",
    "科学评分低不阻止用户选择；真实资源冲突仍需解决。",
)

# 其余四个锚点；``sec-preview`` 只在预览存在时插入 subnav 首位。
_BASE_SUBNAV = (
    ("sec-version", "当前发布版本"),
    ("sec-items", "日程项"),
    ("sec-history", "版本历史"),
    ("sec-boundary", "边界"),
)


# ---------------------------------------------------------------- 基础格式化


def _workspace_id(ctx: Mapping[str, Any]) -> str:
    return str((ctx.get("workspace") or {}).get("id") or "")


def _plain(value: Any) -> str:
    """单元格/列表用的未转义文本；缺值统一回退占位符，避免字面量空值。"""
    if value is None:
        return MISSING
    text = str(value)
    return text if text else MISSING


def _dt_cell(value: Any, *, first: bool = False) -> str:
    """时间单元格：``fmt_dt`` 已自行转义，直接嵌入避免二次转义。"""
    classes = ["table__first"] if first else []
    attr = f' class="{" ".join(classes)}"' if classes else ""
    return f"<td{attr}>{fmt_dt(value)}</td>"


def _yes_no(value: Any) -> str:
    """布尔字段的展示：``True`` → 「是」、``False`` → 「否」、缺值 → 占位符。"""
    if value is None:
        return MISSING
    return "是" if bool(value) else "否"


def _kind_text(value: Any) -> str:
    """日程项类型：命中图例时显示中文类别，未知值回退原值（不丢失字段）。"""
    if value is None:
        return MISSING
    kind = str(value)
    if not kind:
        return MISSING
    return _KIND_LABELS.get(kind, kind)


def _rule_list(fragments: Sequence[str], *, empty: str) -> str:
    """由已转义片段组成的条目列表；空集合给可读占位，不输出裸「无」。"""
    rendered = "".join(f"<li>{fragment}</li>" for fragment in fragments)
    if not rendered:
        return f'<ul class="rules"><li class="muted">{esc(empty)}</li></ul>'
    return f'<ul class="rules">{rendered}</ul>'


# ---------------------------------------------------------------- 变更预览


def _validation_block(preview: Mapping[str, Any]) -> str:
    """独立校验结论 + 校验器信息 + 违规明细（未通过时）。"""
    validation = preview.get("validation") or {}
    ok = bool(validation.get("ok"))
    classes = (
        "validation validation--ok ok" if ok else "validation validation--bad bad"
    )
    conclusion = "通过" if ok else "未通过"

    meta: list[str] = []
    if validation.get("validator"):
        meta.append("校验器 " + fmt_text(validation.get("validator")))
    if validation.get("checked") is not None:
        meta.append("检查项 " + fmt_text(validation.get("checked")))
    meta_html = f'<span class="muted">{" · ".join(meta)}</span>' if meta else ""

    block = (
        f'<div class="{classes}">'
        f"<strong>{fmt_text(preview.get('status'))} · 独立校验 {conclusion}</strong>"
        f"{meta_html}</div>"
    )

    violations = []
    for entry in validation.get("violations") or []:
        if not isinstance(entry, Mapping):
            continue
        violations.append(
            fmt_text(entry.get("message") or entry.get("code") or MISSING)
        )
    if violations:
        block += _rule_list(violations, empty="未记录违规项")
    return block


def _added_fragment(item: Mapping[str, Any]) -> str:
    """新增项：标签 + 起止时间。"""
    window = f"{fmt_dt(item.get('start_utc'))}–{fmt_dt(item.get('end_utc'))}"
    return f"{fmt_text(item.get('label'))} · {window}"


def _removed_fragment(entry: Mapping[str, Any]) -> str:
    """移除项：被移除任务的标签 + 移除原因。"""
    inner = entry.get("item")
    label = inner.get("label") if isinstance(inner, Mapping) else None
    return f"{fmt_text(label)}：{fmt_text(entry.get('reason'))}"


def _unschedulable_fragment(entry: Mapping[str, Any]) -> str:
    """无法安排项：业务给出的原因原文。"""
    return fmt_text(entry.get("reason"))


def _preview_section(ctx: Mapping[str, Any], preview: Mapping[str, Any]) -> str:
    """变更预览：状态、独立校验、三组差异、确认与拒绝表单。

    仅在 ``preview`` 存在时调用；确认按钮的可用性判定与基线一致。
    """
    diff = preview.get("diff") or {}
    workspace_id = _workspace_id(ctx)
    preview_id = preview.get("id")
    status = str(preview.get("status") or "")
    validation = preview.get("validation") or {}
    can_confirm = bool(validation.get("ok")) and status == "ready"

    added = [
        _added_fragment(item)
        for item in diff.get("added") or []
        if isinstance(item, Mapping)
    ]
    removed = [
        _removed_fragment(item)
        for item in diff.get("removed") or []
        if isinstance(item, Mapping)
    ]
    unschedulable = [
        _unschedulable_fragment(item)
        for item in diff.get("unschedulable") or []
        if isinstance(item, Mapping)
    ]

    fields = field_list(
        (
            ("预览 ID", fmt_text(preview_id)),
            ("过期时间", fmt_dt(preview.get("expires_at"))),
            ("基准版本", fmt_text(preview.get("base_version_id"))),
        )
    )
    groups = "".join(
        (
            panel(
                f"新增（{len(added)}）",
                _rule_list(added, empty="本次无新增"),
                level=3,
            ),
            panel(
                f"移除（{len(removed)}，需用户明确确认）",
                _rule_list(removed, empty="本次无移除"),
                level=3,
            ),
            panel(
                f"无法安排（{len(unschedulable)}）",
                _rule_list(unschedulable, empty="本次无无法安排项"),
                level=3,
            ),
        )
    )

    # 可选备注输入：字段名为 note，带关联 <label>（R4.7、C-A11Y@1）。
    note_field = (
        '<div class="field">'
        '<label class="field__label" for="confirm-note">确认备注（可选）</label>'
        '<div class="field__control">'
        '<input class="input note" id="confirm-note" name="note" type="text" '
        'placeholder="确认备注（可选）" autocomplete="off">'
        "</div></div>"
    )
    confirm_form = form(
        "/actions/confirm",
        csrf_field(ctx.get("csrf") or "")
        + hidden_fields(
            {
                "workspace": workspace_id,
                "preview_id": preview_id,
                "idempotency_key": "confirm-" + str(preview_id or ""),
            }
        )
        + note_field
        + button("确认并发布新版本", disabled=not can_confirm),
    )
    reject_form = form(
        "/actions/reject",
        csrf_field(ctx.get("csrf") or "")
        + hidden_fields({"workspace": workspace_id, "preview_id": preview_id})
        + button("拒绝/暂缓", variant="danger"),
    )

    body = (
        _validation_block(preview)
        + fields
        + groups
        + f'<div class="actions">{confirm_form}{reject_form}</div>'
    )
    return section("sec-preview", title="变更预览", body=body)


# ---------------------------------------------------------------- 日程数据


def _timeline_items(items: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """把日程项复制为时间轴输入，并把非法 ``kind`` 归一为 ``task``。

    只在展示层做兜底，保证时间轴横条类名始终落在 5 项图例集合内；
    日程项表仍显示原始类型字段。
    """
    prepared: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, Mapping):
            continue
        kind = str(item.get("kind") or "")
        if kind not in _TIMELINE_KINDS:
            kind = "task"
        prepared.append({**dict(item), "kind": kind})
    return prepared


def _item_rows(items: Sequence[Mapping[str, Any]]) -> str:
    """日程项行：类型 / 标签 / 开始 / 结束 / 锁定 五列。"""
    rows = []
    for item in items:
        if not isinstance(item, Mapping):
            continue
        rows.append(
            f"<tr>{td(_kind_text(item.get('kind')), first=True)}"
            f"{td(_plain(item.get('label')))}"
            f"{_dt_cell(item.get('start_utc'))}"
            f"{_dt_cell(item.get('end_utc'))}"
            f"{td(_yes_no(item.get('locked')))}</tr>"
        )
    return "".join(rows)


def _history_rows(
    schedules: Sequence[Mapping[str, Any]],
    workspace_id: str,
) -> str:
    """版本历史行：版本（链接）/ 时间 / 状态 / 操作者。"""
    rows = []
    for item in schedules:
        if not isinstance(item, Mapping):
            continue
        version_id = item.get("id")
        if version_id:
            href = page_url(workspace_id, "schedule", version=version_id)
            first = (
                f'<td class="table__first"><a href="{href}">'
                f"{esc(version_id)}</a></td>"
            )
        else:
            first = td(MISSING, first=True)
        rows.append(
            f"<tr>{first}"
            f"{_dt_cell(item.get('created_at'))}"
            f"{td(_plain(item.get('status')))}"
            f"{td(_plain(item.get('actor')))}</tr>"
        )
    return "".join(rows)


# ---------------------------------------------------------------- 页面入口


def render(ctx: Mapping[str, Any]) -> str:
    schedule = ctx.get("schedule")
    preview = ctx.get("preview")
    items = (schedule.get("items") if isinstance(schedule, Mapping) else None) or []
    workspace_id = _workspace_id(ctx)

    page = page_head(
        kicker="USER CONFIRMATION",
        title="设备日程工作区",
        lede="用户确认方案不等于取得真实台站许可；当前全部为合成日程，不提供真实排班导入入口。",
        chips=chip("simulation=true", "warn"),
    )

    subnav_items: list[tuple[str, str]] = []
    preview_section = ""
    if isinstance(preview, Mapping) and preview:
        subnav_items.append(("sec-preview", "变更预览"))
        preview_section = _preview_section(ctx, preview)
    subnav_items.extend(_BASE_SUBNAV)

    if isinstance(schedule, Mapping) and schedule:
        version_body = (
            f'<p class="mono">{fmt_text(schedule.get("id"))}</p>'
            + timeline(_timeline_items(items))
            + '<p class="muted">预约/停机为锁定块；绿色为可调整任务或候选方案。'
            "移除既有任务必须经用户确认。</p>"
        )
    else:
        version_body = empty_state(
            "尚无日程版本",
            "确认任一方案的变更预览后会创建首个日程版本，并在时间轴上显示日程项。",
        )
    version_section = section("sec-version", title="当前发布版本", body=version_body)

    items_section = section(
        "sec-items",
        title="日程项",
        body=table(
            (
                ("类型", "left"),
                ("标签", "left"),
                ("开始", "left"),
                ("结束", "left"),
                ("锁定", "left"),
            ),
            _item_rows(items),
            caption="当前发布版本的日程项",
            empty_title="当前版本没有日程项",
            empty_hint="确认候选方案后会生成日程项并显示在时间轴上。",
        ),
    )

    history_section = section(
        "sec-history",
        title="版本历史",
        body=table(
            (
                ("版本", "left"),
                ("时间", "left"),
                ("状态", "left"),
                ("操作者", "left"),
            ),
            _history_rows(ctx.get("schedules") or [], workspace_id),
            caption="设备日程版本历史",
            compact=True,
            empty_title="无日程版本",
            empty_hint="首次确认变更预览后会创建版本记录。",
        ),
    )

    boundary_section = section(
        "sec-boundary",
        title="边界",
        body=rules(_BOUNDARY_RULES),
    )

    main_col = preview_section + version_section + items_section
    side_col = history_section + boundary_section
    return (
        page
        + subnav(tuple(subnav_items))
        + f'<div class="layout"><div class="main-col">{main_col}</div>'
        f'<aside class="side-col">{side_col}</aside></div>'
    )


__all__ = ["render"]
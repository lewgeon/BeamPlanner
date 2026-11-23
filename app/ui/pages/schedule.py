"""已发布日程、按 UTC 日期编排的任务，以及待确认的日程变更。"""

from __future__ import annotations

import calendar
from datetime import date, datetime, timedelta
from itertools import groupby
from typing import Any, Mapping, Sequence

from beamplanner_status import (
    BLOCKED,
    CONFIRMED,
    KIND_OUTAGE,
    KIND_PROPOSAL,
    KIND_RESERVATION,
    KIND_TASK,
    PROFILE_CHANGED,
    PUBLISHED,
    READY,
    REJECTED,
    SUPERSEDED,
)
from ..components import button, csrf_field, empty_state, field_list, form, hidden_fields, page_head
from ..format import MISSING, esc, fmt_text, fmt_utc, mapping_value, parse_iso_utc, record_list
from ..nav import page_url

_KINDS = {
    KIND_RESERVATION: "预约",
    KIND_OUTAGE: "停机",
    KIND_TASK: "任务",
    KIND_PROPOSAL: "已采纳方案",
}


def _utc(value: Any) -> datetime | None:
    try:
        return parse_iso_utc(value)
    except (ValueError, AttributeError, TypeError):
        return None


def _window_text(item: Mapping[str, Any]) -> str:
    start = _utc(item.get("start_utc"))
    end = _utc(item.get("end_utc"))
    same_day = start and end and start.date() == end.date()
    end_format = "%H:%M:%S" if same_day else "%Y-%m-%d %H:%M:%S"
    return f'{fmt_utc(item.get("start_utc"), "%H:%M:%S")} – {fmt_utc(item.get("end_utc"), end_format)}'


def _task_name(item: Mapping[str, Any]) -> str:
    return fmt_text(item.get("label"), "未命名任务")


def _agenda_item(item: Mapping[str, Any], workspace: str) -> str:
    kind = item.get("kind")
    title = _task_name(item)
    if item.get("proposal_id"):
        href = page_url(workspace, "proposal", proposal=item["proposal_id"])
        title = f'<a href="{href}">{title}</a>'
    locked = item.get("locked")
    if locked is None:
        state = MISSING
    else:
        state = "已锁定" if locked else "未锁定"
    style = " op-locked" if locked else ""
    return (
        f'<li class="op-agenda-row{style}"><span class="op-time">{_window_text(item)}</span>'
        f'<div class="op-task"><strong>{title}</strong><small>{esc(_KINDS.get(kind, MISSING))}</small></div>'
        f'<span class="op-lock-state">{state}</span></li>'
    )


def _agenda(items: Sequence[Mapping[str, Any]], workspace: str) -> str:
    if not items:
        return empty_state("当前版本没有日程项", "确认候选观测方案后，可在此查看已安排的时段。")
    dated = [(_utc(item.get("start_utc")), item) for item in items]
    dated.sort(key=lambda pair: (pair[0] is None, pair[0]))
    groups = []
    for day, entries in groupby(dated, lambda pair: pair[0].date() if pair[0] else None):
        day_label = (
            f'<time datetime="{day.isoformat()}" aria-label="{day.isoformat()}"><small>{day:%Y.%m}</small>'
            f'<strong>{day:%d}</strong></time>'
            if day else '<span>日期未知</span>'
        )
        anchor = f' id="day-{day.isoformat()}" tabindex="-1"' if day else ""
        groups.append(
            f'<div class="op-agenda-day"{anchor}>{day_label}<ul>'
            + "".join(_agenda_item(item, workspace) for _, item in entries) + "</ul></div>"
        )
    return "".join(groups)


def _month(requested: Any, starts: Sequence[date]) -> date | None:
    if requested:
        try:
            return datetime.strptime(str(requested), "%Y-%m").date()
        except ValueError:
            pass
    return min(starts).replace(day=1) if starts else None


def render_calendar(ctx: Mapping[str, Any]) -> str:
    schedule = mapping_value(ctx.get("schedule"))
    workspace = ctx["workspace"]["id"]
    intervals = []
    for item in record_list(schedule.get("items")):
        start = _utc(item.get("start_utc"))
        if not start:
            continue
        end = _utc(item.get("end_utc"))
        last = (end - timedelta(microseconds=1)).date() if end and end > start else start.date()
        intervals.append((start.date(), last))
    month = _month(ctx.get("agenda_month"), [start for start, _ in intervals])
    if not month:
        return ""
    year, number = month.year, month.month
    _, length = calendar.monthrange(year, number)
    navigation = []
    for previous, label, arrow in ((True, "上个月", "‹"), (False, "下个月", "›")):
        try:
            adjacent = month + timedelta(days=-1 if previous else length)
        except OverflowError:
            navigation.append('<span class="op-month-disabled" aria-hidden="true">' + arrow + '</span>')
            continue
        href = page_url(
            workspace, "schedule", version=schedule.get("id"), preview=mapping_value(ctx.get("preview")).get("id"),
            agenda_month=f"{adjacent.year:04d}-{adjacent.month:02d}",
        )
        navigation.append(f'<a class="op-month-step" data-focus-key="month-{"prev" if previous else "next"}" '
                          f'href="{href}#sec-calendar" aria-label="{label}">{arrow}</a>')
    cells = [f'<span class="op-weekday">{day}</span>' for day in "一二三四五六日"]
    cells.extend('<span></span>' for _ in range(month.weekday()))
    has_tasks = False
    for index in range(1, length + 1):
        day = date(year, number, index)
        matching = [start for start, last in intervals if start <= day <= last]
        if matching:
            has_tasks = True
            anchor = max(matching).isoformat()
            cells.append(
                f'<a class="op-booked" href="#day-{anchor}" '
                f'aria-label="{day.isoformat()}，{len(matching)} 项日程">{index}</a>'
            )
        else:
            cells.append(f'<span class="op-free">{index}</span>')
    legend = '<i aria-hidden="true"></i>有日程的日期' if has_tasks else "本月没有已安排的任务"
    return (
        '<section class="op-calendar" id="sec-calendar" aria-label="按月定位日程">'
        f'<div class="op-month-head"><h2>{year} 年 {number} 月</h2><nav aria-label="选择月份">{"".join(navigation)}</nav></div>'
        f'<div class="op-month-days">{"".join(cells)}</div>'
        f'<p class="op-calendar-key">{legend}</p></section>'
    )


def _history(versions: Sequence[Mapping[str, Any]], chosen_id: str, workspace: str) -> str:
    entries = []
    for version in versions:
        key = version.get("id")
        if not key:
            continue
        current = ' aria-current="true"' if key == chosen_id else ""
        href = page_url(workspace, "schedule", version=key)
        entries.append(
            f'<li><a href="{href}"{current}><span>{fmt_utc(version.get("created_at"))} UTC</span>'
            f'<strong>{esc(key)}</strong><small>{fmt_text(version.get("actor"))}</small></a></li>'
        )
    return (
        '<aside class="op-history" id="sec-history"><h2>版本记录</h2>'
        + ('<ol>' + "".join(entries) + '</ol>' if entries else '<p class="op-note">尚无已发布版本。</p>')
        + '</aside>'
    )


def _diff(preview: Mapping[str, Any]) -> str:
    diff = mapping_value(preview.get("diff"))
    rows = []
    for item in record_list(diff.get("added")):
        rows.append(
            f'<li><b>新增</b><div>{_task_name(item)}<small>'
            f'{fmt_utc(item.get("start_utc"), "%Y-%m-%d")} · {_window_text(item)} UTC</small></div></li>'
        )
    for entry in record_list(diff.get("removed")):
        item = entry["item"]
        rows.append(
            f'<li><b>拟移除</b><div>{_task_name(item)}'
            f'<small>{fmt_utc(item["start_utc"], None)} – {fmt_utc(item["end_utc"], None)} UTC</small>'
            f'<small>{fmt_text(entry.get("reason"))}</small></div></li>'
        )
    blocked = set()
    for entry in record_list(diff.get("unschedulable")):
        reason = fmt_text(entry.get("reason"))
        rows.append(f'<li><b>无法安排</b><div>{reason}</div></li>')
        blocked.add(reason)
    for entry in record_list(mapping_value(preview.get("validation")).get("violations")):
        reason = fmt_text(entry.get("message") or entry.get("code"))
        if reason not in blocked:
            rows.append(f'<li><b>校验提示</b><div>{reason}</div></li>')
    if not rows:
        return '<p class="op-note">此次预览没有任务变更。</p>'
    return '<ul class="op-diff">' + "".join(rows) + '</ul>'


def _preview(preview: Mapping[str, Any], ctx: Mapping[str, Any], latest: Mapping[str, Any]) -> str:
    workspace = ctx["workspace"]["id"]
    csrf = ctx["csrf"]
    key = preview.get("id")
    fields = csrf_field(csrf) + hidden_fields({"workspace": workspace, "preview_id": key})
    validation = mapping_value(preview.get("validation"))
    readable_diff = preview["diff"] is not None
    status = preview.get("status")
    time_error = ctx.get("preview_time_error")
    base_id = preview.get("base_version_id")
    stale = base_id != latest.get("id")
    proposal_status = ctx.get("preview_proposal_status")
    outdated = proposal_status in {SUPERSEDED, PROFILE_CHANGED}
    scheduled = ctx.get("preview_proposal_scheduled")
    can_confirm = status == READY and validation.get("ok") is True and readable_diff and not (scheduled or time_error or stale or outdated)
    if status == CONFIRMED:
        reason = "该预览已发布。"
    elif status == REJECTED:
        reason = "已拒绝此次变更，未发布新的日程版本。"
    elif scheduled:
        reason = "方案已在当前日程中。"
    elif proposal_status == SUPERSEDED:
        reason = "轨道更新已替代本次预览的观测方案。请回到新目标中心选择最新方案。"
    elif proposal_status == PROFILE_CHANGED:
        reason = "设备参数已更新，本次预览使用的是历史配置。请使用当前参数重新规划。"
    elif time_error:
        reason = time_error
    elif stale:
        reason = "基准日程已变化，请重新生成预览。"
    elif not readable_diff:
        detail = preview.get("diff_error")
        reason = "变更明细无法读取，请重新生成预览。"
        if detail is not None:
            reason += f" {detail}"
    elif not can_confirm:
        reason = "独立校验未通过，请检查资源冲突或运行约束。"
    elif base_id is None:
        reason = "当前日程为空。确认后发布首版日程。"
    else:
        reason = "独立校验已通过，确认后发布为新的日程版本。"
    confirm = form(
        "/actions/confirm", fields + hidden_fields({"idempotency_key": "confirm-" + str(key or "")})
        + '<label for="confirm-note">发布备注 <small>（选填）</small></label>'
        + '<input id="confirm-note" name="note" class="input" type="text" autocomplete="off">'
        + button("确认并发布新版本", disabled=not can_confirm), cls="op-confirm",
    )
    reject = form(
        "/actions/reject", fields + button("拒绝此次变更", variant="secondary",
                                           disabled=bool(scheduled) or status not in {READY, BLOCKED}),
    )
    proposal_link = ""
    if proposal_status == PROFILE_CHANGED:
        proposal_link = f'<a class="op-text-link" href="{page_url(workspace, "catalog")}">前往年度目录</a>'
    elif proposal_status == SUPERSEDED:
        proposal_link = f'<a class="op-text-link" href="{page_url(workspace, "events")}">查看最新事件</a>'
    elif preview.get("proposal_id"):
        href = page_url(workspace, "proposal", proposal=preview["proposal_id"])
        proposal_link = f'<a class="op-text-link" href="{href}">返回方案</a>'
    return (
        '<section class="op-preview" id="sec-preview"><div class="op-section-head">'
        f'<h2>日程变更预览</h2>{proposal_link}</div><p class="op-outcome">{esc(reason)}</p>'
        + field_list((
            ("发布截止（UTC）", fmt_utc(ctx.get("preview_publish_deadline"), None)),
            ("观测窗口结束（UTC）", fmt_utc(ctx.get("preview_window_end"), None)),
            ("预览有效至（UTC）", fmt_utc(preview.get("expires_at"), None)),
        ))
        + _diff(preview)
        + (f'<div class="op-review-actions">{confirm}{reject}</div>' if status != REJECTED else "")
        + f'<details class="op-details"><summary>预览记录</summary><dl class="op-record">'
        + f'<div><dt>预览标识</dt><dd>{fmt_text(key)}</dd></div>'
        + f'<div><dt>基准版本</dt><dd>{fmt_text(base_id, "空日程")}</dd></div>'
        + f'<div><dt>校验器</dt><dd>{fmt_text(validation.get("validator"))}</dd></div>'
        + '</dl></details></section>'
    )


def render_schedule_view(ctx: Mapping[str, Any]) -> str:
    workspace = ctx["workspace"]["id"]
    schedule = mapping_value(ctx.get("schedule"))
    versions = record_list(ctx.get("schedules"))
    latest = next((item for item in versions if item.get("status") == PUBLISHED), {})
    chosen_id = schedule.get("id") or ""
    historical = bool(latest and chosen_id and chosen_id != latest.get("id"))
    items = record_list(schedule.get("items"))
    if schedule:
        title = "历史日程" if historical else "已发布日程"
        current_link = (
            f'<a class="op-text-link" href="{page_url(workspace, "schedule")}">返回当前版本</a>'
            if historical else ""
        )
        agenda = (
            '<section class="op-runbook" id="sec-items">'
            f'<div class="op-section-head"><h2>{title} <small>{len(items)} 项</small></h2>{current_link}</div>'
            f'<div class="op-version-line"><span>{esc(chosen_id)}</span><span>UTC</span></div>'
            + _agenda(items, workspace) + '</section>'
        )
    else:
        action = f'<a class="btn btn--secondary" href="{page_url(workspace, "catalog")}">浏览年度目录</a>'
        agenda = empty_state("尚无已发布日程", "选择候选方案并确认预览后，即可发布首版日程。", action=action)
    return (
        f'<div class="op-runbook-grid" id="schedule-view" data-version="{esc(chosen_id)}">'
        + agenda + render_calendar(ctx) + _history(versions, chosen_id, workspace) + '</div>'
    )


def render(ctx: Mapping[str, Any]) -> str:
    head = page_head(kicker="", title="设备日程", lede="按观测开始时间查看任务、锁定预约和维护时段。")
    preview = mapping_value(ctx.get("preview"))
    latest = next((item for item in record_list(ctx.get("schedules")) if item.get("status") == PUBLISHED), {})
    return (
        head + '<div class="ops op-schedule">'
        + (_preview(preview, ctx, latest) if preview else "")
        + render_schedule_view(ctx) + '</div>'
    )

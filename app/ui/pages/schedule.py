"""已发布日程、按 UTC 日期编排的任务，以及待确认的日程变更。"""

from __future__ import annotations

import calendar
from collections import Counter
from datetime import date, datetime, timedelta, timezone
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
from ..components import button, csrf_field, field_list, form, hidden_fields, page_head, table, td
from ..format import MISSING, esc, fmt_text, fmt_utc, fmt_utc_interval, mapping_value, parse_iso_utc, record_list, utc_interval
from ..nav import page_url
from ..planning import proposal_source

_KINDS = {
    KIND_RESERVATION: "预约",
    KIND_OUTAGE: "停机",
    KIND_TASK: "观测",
    KIND_PROPOSAL: "观测",
}
_OBSERVATION_KINDS = {KIND_TASK, KIND_PROPOSAL}
_SCHEDULE_LAYOUTS = {"numbered": "带日期年历", "matrix": "按月矩阵"}
_STAR = '<span class="op-today-star" aria-hidden="true"></span>'


def _task_name(item: Mapping[str, Any]) -> str:
    return fmt_text(item.get("label"), "未命名任务")


def _agenda_item(item: Mapping[str, Any], workspace: str, start: datetime, end: datetime,
                 origin: Mapping[str, Any]) -> str:
    kind = item.get("kind")
    title = _task_name(item)
    if item.get("proposal_id"):
        href = page_url(workspace, "proposal", proposal=item["proposal_id"], **origin)
        title = f'<a href="{href}">{title}</a>'
    locked = item.get("locked")
    if locked is None:
        state = MISSING
    else:
        state = "已锁定" if locked else "未锁定"
    style = " op-locked" if locked else ""
    return (
        f'<tr class="op-agenda-row{style}"><td class="op-task"><strong>{title}</strong></td>'
        + td(utc_interval(start, end, display_day=start.date().isoformat()), mono=True)
        + f'<td class="op-agenda-kind">{esc(_KINDS.get(kind, MISSING))}</td>'
        f'<td class="op-agenda-lock"><span class="op-lock-state">{state}</span></td></tr>'
    )


def _selection(ctx: Mapping[str, Any]) -> tuple[date, date, int, str]:
    today = ctx.get("today") or datetime.now(timezone.utc).date()
    selected = ctx.get("agenda_day") or today
    return today, selected, ctx.get("agenda_year") or selected.year, ctx.get("agenda_layout") or "numbered"


def _schedule_link(ctx: Mapping[str, Any], **changes: Any) -> str:
    _, selected, year, layout = _selection(ctx)
    params = {"version": mapping_value(ctx.get("schedule")).get("id"),
              "preview": mapping_value(ctx.get("preview")).get("id"),
              "agenda_year": year, "agenda_day": selected, "agenda_layout": layout}
    origin = ctx.get("proposal_return", {})
    if origin.get("from_tab") or (params["preview"] and changes.get("preview", params["preview"])):
        params.update(origin)
    return page_url(ctx["workspace"]["id"], "schedule", **{**params, **changes})


def _intervals(items: Sequence[Mapping[str, Any]]) -> list:
    intervals = [(parse_iso_utc(item["start_utc"]), parse_iso_utc(item["end_utc"]), item) for item in items]
    return sorted(intervals, key=lambda entry: entry[0])


def proposal_agenda(items: Sequence[tuple[tuple[datetime, datetime], Mapping[str, Any]]], has_schedule: bool,
                    proposal_id: str | None, start: datetime, end: datetime) -> str:
    first, last = start.date(), (end - timedelta(microseconds=1)).date()
    days = str(first) if first == last else f"{first} 至 {last}"
    rows = []
    for (item_start, item_end), item in sorted(items, key=lambda entry: entry[0]):
        if item_start.date() > last or (item_end - timedelta(microseconds=1)).date() < first:
            continue
        kind = _KINDS[item["kind"]]
        if item.get("locked"):
            kind += " · 已锁定"
        if proposal_id and item.get("proposal_id") == proposal_id:
            relation = "本方案"
        elif proposal_id and item_start < end and start < item_end:
            relation = "与所需占用重叠"
        else:
            relation = ""
        rows.append(
            f'<li><div><strong>{_task_name(item)}</strong><span>{esc(kind)}</span></div>'
            f'<time>{fmt_utc_interval(item_start.isoformat(), item_end.isoformat())}</time>'
            + (f'<span class="op-agenda-relation">{relation}</span>' if relation else "") + '</li>'
        )
    if rows:
        agenda = '<ul class="op-proposal-agenda">' + "".join(rows) + '</ul>'
    else:
        text = "这段日期没有已发布任务。" if has_schedule else "尚无已发布日程。"
        agenda = f'<p class="op-note">{text}</p>'
    label = "查看设备日程" if proposal_id else f"当天设备日程 · {len(rows)} 项占用"
    return (f'<details class="op-details op-agenda-disclosure"><summary>{label}</summary>'
            f'<p class="op-note">{days} UTC · 已发布日程 · 设备占用含准备</p>{agenda}</details>')


def _agenda(ctx: Mapping[str, Any], intervals: Sequence, historical: bool) -> str:
    today, selected, year, layout = _selection(ctx)
    workspace = ctx["workspace"]["id"]
    entries = [(start, end, item) for start, end, item in intervals
               if start.date() <= selected <= (end - timedelta(microseconds=1)).date()]
    current_link = (f'<a class="op-text-link" href="{_schedule_link(ctx, version=None)}">返回当前版本</a>'
                    if historical else "")
    heading = f'{selected} UTC' + (' · 今天' if selected == today else '')
    content = f'<h2 id="day-{selected}">{heading}</h2>'
    if historical:
        content += f'<p class="op-note">历史日程 · {current_link}</p>'
    if entries:
        count = sum(item["kind"] in _OBSERVATION_KINDS for _, _, item in entries)
        origin = {"from_tab": "schedule", "from_version": mapping_value(ctx.get("schedule")).get("id"),
                  "from_day": selected, "from_year": year, "from_layout": layout}
        rows = "".join(_agenda_item(item, workspace, start, end, origin) for start, end, item in entries)
        content += f'<p class="op-note">{count} 项观测 · {len(entries)} 项日程</p>'
        content += table((("任务", "left"), ("起止（UTC）", "left"), ("类型", "right"), ("锁定状态", "right")), rows)
    elif ctx.get("schedule"):
        content += '<p class="op-note">这一天没有已发布日程。</p>'
    else:
        href = page_url(workspace, "catalog")
        content += f'<p class="op-note">尚无已发布日程。<a href="{href}">浏览年度目录</a></p>'
    return f'<section class="op-runbook workbench-readout" id="sec-items" tabindex="-1">{content}</section>'


def _calendar_month(ctx: Mapping[str, Any], month: int, observations: Counter, constraints: set[date]) -> str:
    today, selected, year, layout = _selection(ctx)
    matrix = layout == "matrix"
    actual = date(year, month, 1)
    offset, length = calendar.monthrange(year, month)
    focus_day = selected if selected.year == year else date(year, 1, 1)
    cells = [] if matrix else [f'<span class="op-weekday" aria-hidden="true">{value}</span>' for value in "一二三四五六日"]
    cells.extend('<span></span>' for _ in range(offset))
    for number in range(1, length + 1):
        day = actual.replace(day=number)
        count = observations[day]
        constraint = day in constraints
        details = f'{day} UTC，{count} 项观测' + ('，含预约或停机' if constraint else '') + ('，今天' if day == today else '')
        name = "" if matrix else (f'<span class="op-today-number">{number}</span>' if day == today else str(number))
        if day == today:
            name += _STAR
        modifier = ' op-constraint' if constraint else ''
        current = ' aria-current="date"' if day == selected else ''
        today_id = ' id="calendar-today"' if day == today else ''
        href = _schedule_link(ctx, agenda_day=day, remember="day")
        cells.append(f'<a class="op-day op-level-{min(count, 3)}{modifier}" href="{href}#sec-items" '
                     f'data-day="{day}" data-focus-key="day-{day}" tabindex="{0 if day == focus_day else -1}" '
                     f'aria-label="{details}"{current}{today_id}>{name}</a>')
    if matrix:
        cells.extend('<span></span>' for _ in range(42 - length - offset))
    return f'<section class="op-mini-month"><h3>{month} 月</h3><div class="op-days">{"".join(cells)}</div></section>'


def render_calendar(ctx: Mapping[str, Any], intervals: Sequence | None = None) -> str:
    today, _, year, layout = _selection(ctx)
    intervals = _intervals(record_list(mapping_value(ctx.get("schedule")).get("items"))) if intervals is None else intervals
    observations: Counter = Counter()
    constraints: set[date] = set()
    first, last = date(year, 1, 1).toordinal(), date(year, 12, 31).toordinal()
    for start, end, item in intervals:
        low = max(first, start.date().toordinal())
        high = min(last, (end - timedelta(microseconds=1)).date().toordinal())
        days = (date.fromordinal(value) for value in range(low, high + 1))
        if item["kind"] in _OBSERVATION_KINDS:
            observations.update(days)
        else:
            constraints.update(days)
    steps = []
    for step, label, key in ((-1, "上一年", "prev"), (1, "下一年", "next")):
        modifier = ' time-step--prev' if step < 0 else ''
        if 1 <= year + step <= 9999:
            href = _schedule_link(ctx, agenda_year=year + step)
            steps.append(f'<a class="time-step{modifier}" href="{href}#sec-calendar" '
                         f'aria-label="{label}" data-focus-key="year-{key}"></a>')
        else:
            steps.append(f'<span class="time-step{modifier}" aria-hidden="true"></span>')
    position, label = ("current", "今年") if year == today.year else (("future", "未来") if year > today.year else ("past", "往年"))
    today_url = _schedule_link(ctx, agenda_year=today.year, agenda_day=today, remember="day")
    layouts = []
    for key, text in _SCHEDULE_LAYOUTS.items():
        current = ' aria-current="true"' if key == layout else ''
        href = _schedule_link(ctx, agenda_layout=key, remember="layout")
        layouts.append(f'<a href="{href}#sec-calendar" data-focus-key="layout-{key}"{current}>{text}</a>')
    variant = " op-matrix" if layout == "matrix" else ""
    months = "".join(_calendar_month(ctx, month, observations, constraints) for month in range(1, 13))
    return (
        f'<section id="sec-calendar" class="op-calendar{variant}" aria-labelledby="op-year-title">'
        '<div class="op-calendar-toolbar"><div class="op-year-tools"><nav aria-label="浏览年份" class="op-year-controls">'
        f'{steps[0]}<span>{year} 年</span>{steps[1]}</nav><span class="op-year-position is-{position}">{label}</span>'
        f'<a class="op-text-link" href="{today_url}#calendar-today" data-focus-key="today">回到今天</a></div>'
        f'<nav class="view-tabs" aria-label="全年布局">{"".join(layouts)}</nav></div>'
        f'<div class="op-year-panel"><h2 id="op-year-title">全年观测密度</h2><div class="op-year-grid">{months}</div>'
        f'{_legend(layout, year == today.year)}</div></section>'
    )


def _legend(layout: str, current: bool) -> str:
    matrix = layout == "matrix"
    counts = "".join(
        f'<span class="op-legend-item">{label}<i class="op-swatch op-level-{level}" aria-hidden="true"></i></span>'
        if matrix else f'<span class="op-swatch op-level-{level}">{label}</span>'
        for level, label in enumerate(("0", "1", "2", "3+"))
    )
    star = f'<span class="op-legend-item">今天<i class="op-swatch" aria-hidden="true">{_STAR}</i></span>' if current else ''
    return ('<div class="op-legend"><span>每日观测任务数</span>' + counts
            + '<span class="op-legend-item">含预约或停机<i class="op-swatch op-constraint" aria-hidden="true"></i></span>'
            + star + '</div>')


def _history(versions: Sequence[Mapping[str, Any]], chosen_id: str, latest_id: str, ctx: Mapping[str, Any]) -> str:
    entries = []
    historical_index = 0
    for version in versions:
        key = version.get("id")
        if not key:
            continue
        current = ' aria-current="true"' if key == chosen_id else ""
        href = _schedule_link(ctx, version=key)
        if key == latest_id:
            label = "当前版本"
        else:
            historical_index += 1
            label = f"历史版本 {historical_index}"
        entries.append(
            f'<li><a href="{href}"{current}><span class="op-version-summary"><strong>{label}</strong>'
            f'<time>{fmt_utc(version.get("created_at"), "%Y-%m-%d %H:%M:%S")}</time></span></a></li>'
        )
    return (
        '<aside class="op-history" id="sec-history">'
        + ('<h2>日程版本（UTC）</h2><ol>' + "".join(entries) + '</ol>' if entries
           else '<h2>日程版本</h2><p class="op-note">尚无已发布版本。</p>')
        + '</aside>'
    )


def _diff(preview: Mapping[str, Any]) -> str:
    diff = mapping_value(preview.get("diff"))
    rows = []
    for item in record_list(diff.get("added")):
        window = fmt_utc_interval(item.get("start_utc"), item.get("end_utc"))
        rows.append(
            f'<li><b>新增</b><div>{_task_name(item)}<small>'
            f'{window} UTC</small></div></li>'
        )
    for entry in record_list(diff.get("removed")):
        item = entry["item"]
        rows.append(
            f'<li><b>拟移除</b><div>{_task_name(item)}'
            f'<small>{fmt_utc_interval(item["start_utc"], item["end_utc"])} UTC</small>'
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


def render_preview(preview: Mapping[str, Any], ctx: Mapping[str, Any], latest: Mapping[str, Any]) -> str:
    workspace = ctx["workspace"]["id"]
    csrf = ctx["csrf"]
    key = preview.get("id")
    origin = ctx.get("proposal_return", {})
    fields = csrf_field(csrf) + hidden_fields({"workspace": workspace, "preview_id": key, **origin})
    validation = mapping_value(preview.get("validation"))
    readable_diff = preview["diff"] is not None
    status = preview.get("status")
    time_error = ctx.get("preview_time_error")
    planning_error = ctx.get("proposal_planning_error")
    base_id = preview.get("base_version_id")
    stale = base_id != latest.get("id")
    proposal_status = ctx.get("preview_proposal_status")
    outdated = proposal_status in {SUPERSEDED, PROFILE_CHANGED}
    scheduled = ctx.get("preview_proposal_scheduled")
    can_confirm = (status == READY and validation.get("ok") is True and readable_diff
                   and not (scheduled or planning_error or time_error or stale or outdated))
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
    elif planning_error:
        reason = planning_error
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
    return (
        f'<section class="op-preview" id="sec-preview"><p class="op-outcome">{esc(reason)}</p>'
        + _diff(preview)
        + field_list((
            ("发布截止（UTC）", fmt_utc(ctx.get("preview_publish_deadline"), None)),
            ("观测窗口结束（UTC）", fmt_utc(ctx.get("preview_window_end"), None)),
            ("预览有效至（UTC）", fmt_utc(preview.get("expires_at"), None)),
        ))
        + (f'<div class="op-review-actions">{confirm}{reject}</div>' if status != REJECTED else "")
        + f'<details class="op-details"><summary>预览记录</summary><dl class="op-record">'
        + f'<div><dt>预览标识</dt><dd>{fmt_text(key)}</dd></div>'
        + f'<div><dt>基准版本</dt><dd>{fmt_text(base_id, "空日程")}</dd></div>'
        + f'<div><dt>校验器</dt><dd>{fmt_text(validation.get("validator"))}</dd></div>'
        + '</dl></details></section>'
    )


def render_schedule_view(ctx: Mapping[str, Any]) -> str:
    schedule = mapping_value(ctx.get("schedule"))
    versions = record_list(ctx.get("schedules"))
    latest = next((item for item in versions if item.get("status") == PUBLISHED), {})
    chosen_id = schedule.get("id") or ""
    historical = bool(latest and chosen_id and chosen_id != latest.get("id"))
    intervals = _intervals(record_list(schedule.get("items")))
    return_link = _schedule_link(ctx, version=chosen_id if historical else None, preview=None)
    return (
        f'<div class="op-runbook-grid" id="schedule-view" data-version="{esc(chosen_id)}" data-schedule-return="{return_link}">'
        + render_calendar(ctx, intervals) + '<div class="op-schedule-details">'
        + _agenda(ctx, intervals, historical) + _history(versions, chosen_id, latest.get("id", ""), ctx) + '</div></div>'
    )


def render(ctx: Mapping[str, Any]) -> str:
    source = proposal_source(ctx["workspace"]["id"], ctx.get("proposal_return", {}), None)
    action = f'<a class="btn btn--secondary" href="{source[1]}">{esc(source[0])}</a>' if source else ""
    head = page_head(kicker="", title="设备日程", actions=action)
    return head + '<div class="ops op-schedule">' + render_schedule_view(ctx) + '</div>'

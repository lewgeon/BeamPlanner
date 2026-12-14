"""年度目录读视图。图、筛选和翻页始终绑定到同一个目录版本。"""

from __future__ import annotations

import calendar
import json
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
from typing import Any, Mapping, Sequence

from beamplanner_status import KIND_PROPOSAL, KIND_TASK, KNOWN
from ..components import button, csrf_field, empty_state, form, hidden_fields, page_head, table, td
from ..format import MISSING, esc, fmt_num, fmt_text, fmt_utc, mapping_value, parse_iso_utc, target_label, utc_interval
from ..nav import page_url
from ..planning import panel, query_url, with_background
from .recommendations import render_recommendations
from .schedule import proposal_agenda
from .target_library import render as render_target_library

_PROPOSAL_HEADERS = tuple((label, "left") for label in (
    "观测时段（UTC）", "时长 / s", "日程", "预测信噪比 / dB", "G / nats", "效用 U", "窗口排序依据",
))
_PAGE_SIZE = 10
_WINDOW_PAGE_SIZE = 40
_DAYS_IN_COMMON_YEAR = 365


def _time(value: Any) -> datetime | None:
    try:
        return parse_iso_utc(value)
    except (ValueError, TypeError, AttributeError):
        return None


def _calendar_span(coverage: Mapping[str, Any]) -> tuple[date, date] | None:
    start, end = _time(coverage.get("range_start")), _time(coverage.get("range_end"))
    if not start or not end or end <= start:
        return None
    # 半开时间段的末端落在次年 1 月 1 日零时，年历只显示上一年的 12 月。
    return start.date(), (end - timedelta(microseconds=1)).date()


def _months(span: tuple[date, date] | None) -> list[date]:
    if not span:
        return []
    first, last = span
    index = first.year * 12 + first.month - 1
    stop = last.year * 12 + last.month
    return [date(i // 12, i % 12 + 1, 1) for i in range(index, stop)]


def _window_period(item: Mapping[str, Any], *, display_day: str = "") -> str:
    start, end = _time(item.get("start_utc")), _time(item.get("end_utc"))
    if not start or not end:
        return MISSING
    return utc_interval(start, end, timespec="minutes", display_day=display_day)


def _catalog_link(params: Mapping[str, Any], **changes: Any) -> str:
    query = {**params, **changes}
    workspace = query.pop("workspace")
    return page_url(workspace, "catalog", **{k: v for k, v in query.items() if v not in (None, "")})


def _month_link(month: date, span: tuple[date, date], params: Mapping[str, Any]) -> str:
    key = month.strftime("%Y-%m")
    current = ' aria-current="true"' if params.get("month") == key else ""
    year = f'<small class="cat-month-year">{month.year}</small>' if span[0].year != span[1].year else ""
    href = _catalog_link(params, month=key, day=None, view="windows")
    return (f'<a class="cat-month" data-month="{key}" href="{href}#window-year" aria-label="{month.year} 年 '
            f'{month.month} 月，按月查看窗口"{current}>'
            f'<span class="cat-month-label">{year}{month.month:02d}<small>月</small></span></a>')


def _date_options(span: tuple[date, date], months: Sequence[date], selected: date | None) -> str:
    groups = ['<option value="">不限日期</option>']
    for month in months:
        last = month.replace(day=calendar.monthrange(month.year, month.month)[1])
        first, last = max(span[0], month), min(span[1], last)
        options = []
        for number in range(first.day, last.day + 1):
            day = month.replace(day=number)
            active = " selected" if day == selected else ""
            options.append(f'<option value="{day}"{active}>{day}</option>')
        groups.append(f'<optgroup label="{month:%Y-%m}">{"".join(options)}</optgroup>')
    return "".join(groups)


def _coverage_summary(dates: set[date], total_days: int) -> str:
    status = ""
    if len(dates) == total_days:
        text = "全年可用" if total_days >= _DAYS_IN_COMMON_YEAR else "扫描期内每天都有可见窗口"
        status = f'<span class="cat-coverage-note">{text}</span>'
    ranges: list[tuple[date, date]] = []
    for day in sorted(dates):
        if ranges and (day - ranges[-1][1]).days == 1:
            ranges[-1] = ranges[-1][0], day
        else:
            ranges.append((day, day))
    intervals = "".join(f'<li>{start}' + (f' 至 {end}' if start != end else "") + '</li>'
                        for start, end in ranges)
    return (f'<div class="cat-coverage-periods"><div class="cat-coverage-heading">'
            f'<strong>{len(dates)} 个可见日</strong>{status}</div>'
            f'<ul>{intervals}</ul></div>')


def _clock(seconds: float) -> str:
    hour, remainder = divmod(int(seconds), 3600)
    minute, second = divmod(remainder, 60)
    return f"{hour:02d}:{minute:02d}" + (f":{second:02d}" if second else "")


def _segments(windows: Sequence[Mapping[str, Any]], first: date, last: date) -> dict[date, list]:
    days: dict[date, list] = defaultdict(list)
    for window in windows:
        start, end = parse_iso_utc(window["start_utc"]), parse_iso_utc(window["end_utc"])
        low, high = max(first, start.date()), min(last, (end - timedelta(microseconds=1)).date())
        for offset in range((high - low).days + 1):
            day = low + timedelta(days=offset)
            midnight = datetime.combine(day, datetime.min.time(), timezone.utc)
            tomorrow = midnight + timedelta(days=1)
            days[day].append(((max(midnight, start) - midnight).total_seconds(),
                              (min(tomorrow, end) - midnight).total_seconds()))
    return days


def _chart(params: Mapping[str, Any], span: tuple[date, date],
           months: Sequence[date], windows: Sequence[Mapping[str, Any]], dates: set[date],
           scheduled: Mapping[date, int]) -> str:
    target = params["target"]
    month_by_key = {value.strftime("%Y-%m"): value for value in months}
    month = month_by_key.get(params["chart_month"])
    first, last = span
    links = {"target": target, "mode": "target", "day": None, "view": None}
    year_href = _catalog_link(params, **links, chart_month=None)
    open_month = min(dates).strftime("%Y-%m") if dates else first.strftime("%Y-%m")
    month_href = _catalog_link(params, **links, chart_month=month.strftime("%Y-%m") if month else open_month)
    steps = ""
    if month:
        first = max(first, month)
        last = min(last, month.replace(day=calendar.monthrange(month.year, month.month)[1]))
        index = months.index(month)
        arrows = []
        for step, label, variant in ((-1, "上个月", " time-step--prev"), (1, "下个月", "")):
            if 0 <= index + step < len(months):
                href = _catalog_link(params, **links, chart_month=months[index + step].strftime("%Y-%m"))
                arrows.append(f'<a class="time-step{variant}" href="{href}" aria-label="{label}"></a>')
            else:
                arrows.append(f'<span class="time-step{variant}" aria-hidden="true"></span>')
        steps = f'<nav class="cat-chart-navigation" aria-label="浏览月份">{arrows[0]}<time>{month:%Y-%m}</time>{arrows[1]}</nav>'
        bands = []
        for offset in range(0, (last - first).days + 1, 7):
            low = first + timedelta(days=offset)
            high = min(last, low + timedelta(days=6))
            bands.append((low, high, str(low.day) if low == high else f"{low.day}–{high.day}", str(low.day)))
    else:
        bands = [(max(first, value), min(last, value.replace(day=calendar.monthrange(value.year, value.month)[1])),
                  f"{value.month}月" if first.year == last.year else f"{value:%y}.{value.month:02d}", str(value.month))
                 for value in months]
    columns = " ".join(f"minmax(0,{(high - low).days + 1}fr)" for low, high, _, _ in bands)
    labels = "".join(
        f'<span class="cat-chart-band{" has-windows" if any(low <= day <= high for day in dates) else ""}" '
        f'title="{low} 至 {high}"><span class="cat-band-full">{text}</span>'
        f'<span class="cat-band-short">{short}</span></span>'
        for low, high, text, short in bands
    )
    ticks = "".join(f'<div class="cat-hour-tick" style="--at:{hour / 24:.5%}"><span>{hour:02d}:00</span></div>'
                    for hour in (0, 6, 12, 18, 24))
    series = _segments(windows, first, last)
    data = [series.get(first + timedelta(days=offset), []) for offset in range((last - first).days + 1)]
    counts = [(day, count) for day, count in sorted(scheduled.items()) if first <= day <= last]
    occupied = "[" + ",".join(str((day - first).days) for day, _ in counts) + "]"
    agenda = ""
    if counts:
        markers = "".join(
            f'<i style="--at:{((day - first).days + .5) / len(data):.6%}"></i>' for day, _ in counts
        )
        links = "".join(
            f'<a href="{_catalog_link(params, mode="day", day=day, target=None, chart_month=None, view=None, q=None)}"'
            f' aria-label="{day}，{count} 项已排观测">{day:%m-%d}</a>' for day, count in counts
        )
        agenda = (f'<div class="cat-scheduled-marker-row" aria-hidden="true">{markers}</div>'
                  '<details class="cat-scheduled-dates"><summary>已排观测日期'
                  f' · {len(counts)} 天</summary><div>{links}</div></details>')
    active_year = ' aria-current="true"' if month is None else ''
    active_month = ' aria-current="true"' if month else ''
    return (
        '<div class="cat-hours" id="window-year"><div class="cat-hours-head"><h3>日内窗口（UTC）</h3>'
        f'<div class="cat-chart-tools">{steps}<nav class="view-tabs" aria-label="窗口图时间尺度">'
        f'<a href="{year_href}"{active_year}>全年</a><a href="{month_href}"{active_month}>按月</a></nav></div></div>'
        f'<div class="cat-chart-field" style="--bands:{columns}"><div class="cat-chart-bands cat-band-labels" aria-hidden="true">{labels}</div>'
        '<div class="cat-plot"><div class="cat-chart-bands cat-chart-backdrop" aria-hidden="true">'
        + '<span class="cat-chart-band"></span>' * len(bands)
        + f'</div><canvas id="catalog-chart" data-focus-key="window-chart" width="1095" height="192" tabindex="0" role="img" '
        f'aria-label="{first} 至 {last} 日内可见窗口图" aria-describedby="cat-chart-keys" '
        f'data-start="{first}" data-month-url="{month_href if month is None else ""}" '
        f'data-series="{esc(json.dumps(data, separators=(",", ":")))}" data-scheduled="{occupied}"></canvas>'
        f'<div aria-hidden="true">{ticks}</div><div class="cat-chart-highlight" hidden></div></div></div>'
        '<p class="visually-hidden" id="cat-chart-keys">用左右方向键查看日期与时段。全年视图按 Enter 查看对应月份。</p>'
        '<p class="visually-hidden" id="cat-chart-live" aria-live="polite"></p>' + agenda + '</div>'
    )


def _plan_button(target: str, day: date, text: str, label: str) -> str:
    return (f'<button class="cat-plan-link" type="submit" form="catalog-day-plan" name="plan"'
            f' value="{esc(f"{day}:{target}")}" aria-label="{esc(label)}">{text}</button>')


def _planning_allowed(ctx: Mapping[str, Any], target: str, day: date) -> bool:
    if ctx.get("catalog_planning_error"):
        return False
    coverage = ctx["catalog"]["coverage"]
    if coverage.get("target_source") != "real":
        return True
    assessment = coverage["target_assessments"].get(target)
    return assessment is not None and day.isoformat() in assessment["days"]


def _target_browser(ctx: Mapping[str, Any], params: Mapping[str, Any], span: tuple[date, date],
                    months: Sequence[date], windows: Sequence[Mapping[str, Any]]) -> str:
    targets = ctx["catalog_targets"]
    if not targets:
        return empty_state("扫描期内没有可见目标", "")
    names = {key: target_label(info["name"], key) for key, info in targets.items()}
    labels = Counter(names.values())
    ordered = sorted(targets, key=lambda key: (names[key].casefold(), key))
    shown = [key for key in ordered if params["q"].casefold() in f"{names[key]} {key}".casefold()]
    target = (params["target"] if params["target"] in shown else (shown[0] if shown else ""))
    query = hidden_fields({"workspace": params["workspace"], "tab": "catalog", "catalog": params["catalog"],
                           "mode": "target"})
    picker = (f'<form class="cat-target-search" action="/" method="get">{query}'
              f'<label>名称或编号<input class="input" type="search" name="q" value="{esc(params["q"])}"></label>'
              '<button type="submit" class="visually-hidden">搜索目标</button></form>')
    entries = []
    for key in ordered:
        active = ' aria-current="true"' if key == target else ''
        hidden = '' if key in shown else ' hidden'
        href = _catalog_link(params, target=key, chart_month=None, day=None, view=None, q=None)
        name = names[key] if labels[names[key]] == 1 else f"{names[key]}（{key}）"
        entries.append(f'<a class="cat-target-link" href="{href}" data-search="{esc(names[key] + " " + key)}"{active}{hidden}><strong>{esc(name)}</strong>'
                       f'<span>{len(targets[key]["dates"])} 个可见日</span></a>')
    no_match = ' hidden' if shown else ''
    sidebar = ('<aside class="cat-panel"><h2>目标</h2>' + picker + '<nav aria-label="选择目标">'
               + "".join(entries) + f'</nav><p class="cat-target-empty"{no_match}>没有匹配的目标。</p></aside>')
    if not target:
        return f'<div class="cat-target-layout">{sidebar}</div>'
    params = {**params, "target": target}
    dates = targets[target]["dates"]
    selected = sorted((item for item in windows if item["target_id"] == target),
                      key=lambda item: parse_iso_utc(item["start_utc"]))
    chart_windows = selected
    day = ctx.get("day")
    day_windows = ctx.get("catalog_day_windows", {}).get(target)
    if day is not None and day_windows is not None:
        day_start = datetime.combine(day, datetime.min.time(), timezone.utc)
        day_end = day_start + timedelta(days=1)
        chart_windows = []
        for item in selected:
            start = parse_iso_utc(item["start_utc"])
            end = parse_iso_utc(item["end_utc"])
            if end <= day_start or start >= day_end:
                chart_windows.append(item)
                continue
            if start < day_start:
                chart_windows.append({**item, "end_utc": day_start.isoformat()})
            if end > day_end:
                chart_windows.append({**item, "start_utc": day_end.isoformat()})
        chart_windows += day_windows
    duration = (span[1] - span[0]).days + 1
    scheduled: Counter = Counter()
    for (start, end), _, entry in ctx.get("catalog_agenda", ()):
        if entry["kind"] not in {KIND_TASK, KIND_PROPOSAL}:
            continue
        first = max(start.date(), span[0])
        last = min((end - timedelta(microseconds=1)).date(), span[1])
        scheduled.update(first + timedelta(days=offset) for offset in range((last - first).days + 1))
    rows = []
    rows_for_date = day is not None and day_windows is not None
    for item in day_windows if rows_for_date else selected:
        covered = _segments([item], *span)
        actions = "<br>".join(_plan_button(target, day, "规划该日" if len(covered) == 1 else f"规划 {day:%m-%d}",
                                           f"规划 {day} 的 {names[target]}") for day in covered
                              if _planning_allowed(ctx, target, day))
        rows.append(f'<tr>{td(_window_period(item), mono=True)}<td>{actions}</td></tr>')
    listing = table((("可见窗口（UTC）", "left"), ("方案", "right")), "".join(rows))
    listing = f'<div class="workbench-readout cat-window-table">{listing}</div>'
    if len(rows) > 15 and len(dates) == duration:
        opened = ' open' if params["day"] else ''
        listing = (f'<details class="cat-window-list" data-window-target="{esc(target)}"{opened}>'
                   '<summary><span class="cat-window-expand">展开日内窗口</span>'
                   f'<span class="cat-window-collapse">收起日内窗口</span></summary>{listing}</details>')
    no_window = ('<p class="cat-coverage-note">所选日期没有可见窗口。</p>'
                 if day and (day not in dates or rows_for_date and not day_windows) else '')
    return (
        f'<div class="cat-target-layout">{sidebar}<section class="cat-panel"><h2>{esc(names[target])}</h2>'
        f'<div class="cat-target-coverage">{_coverage_summary(dates, duration)}{no_window}</div>'
        + _chart(params, span, months, chart_windows, dates, scheduled) + listing + '</section></div>'
    )


def _date_browser(ctx: Mapping[str, Any], params: Mapping[str, Any], span: tuple[date, date],
                  windows: Sequence[Mapping[str, Any]]) -> str:
    day = ctx["day"]
    error = ctx.get("catalog_date_error")
    draft = ctx.get("catalog_date_draft") if error else day or span[0]
    fields = hidden_fields({"workspace": params["workspace"], "tab": "catalog", "catalog": params["catalog"],
                            "mode": "day", "lookup": "1"})
    invalid = ' aria-invalid="true" aria-describedby="cat-date-error"' if error else ''
    feedback = f'<p id="cat-date-error" class="cat-coverage-error">{esc(error)}</p>' if error else ''
    picker = (f'<form class="cat-date-picker" action="/" method="get">{fields}'
              f'<label>观测日期（UTC）<input class="input" name="day" value="{esc(draft)}"{invalid}></label>'
              f'{button("查看当天窗口", type_="submit")}{feedback}</form>')
    if day is None:
        return picker
    targets = ctx["catalog_targets"]
    day_windows = ctx.get("catalog_day_windows", {})
    visible = {
        key for key, info in targets.items()
        if day in info["dates"] and (key not in day_windows or bool(day_windows[key]))
    }
    by_target: dict[str, list] = defaultdict(list)
    for window in windows:
        if window["target_id"] in visible:
            by_target[window["target_id"]].append(window)
    rows = []
    for key in sorted(visible, key=lambda key: (str(targets[key]["name"]).casefold(), key)):
        name = target_label(targets[key]["name"], key)
        bars = []
        for start, end in sorted(_segments(day_windows.get(key, by_target[key]), day, day)[day]):
            bars.append(
                f'<span class="cat-daily-time" style="--at:{start / 86400:.8%}">{_clock(start)}</span>'
                f'<span class="cat-daily-time" style="--at:{end / 86400:.8%}">{_clock(end)}</span>'
                f'<span class="cat-daily-segment" style="--from:{start / 86400:.8%};--span:{(end - start) / 86400:.8%}" aria-hidden="true"></span>'
            )
        plan = _plan_button(key, day, "规划该目标 →", f"规划 {name}") if _planning_allowed(ctx, key, day) else ""
        rows.append(f'<div class="cat-timeline-row"><strong>{esc(name)}</strong><div class="cat-daily-axis">'
                    '<div class="cat-daily-track" aria-hidden="true"></div>' + "".join(bars) + f'</div>{plan}</div>')
    ticks = "".join(f'<span>{value:02d}:00</span>' for value in (0, 6, 12, 18, 24))
    timeline = ('<div class="cat-timeline"><div class="cat-timeline-row cat-axis-guide" aria-hidden="true"><span></span>'
                f'<div class="cat-axis-labels">{ticks}</div><span></span></div>' + "".join(rows) + '</div>') if rows else ''
    start = datetime.combine(day, datetime.min.time(), timezone.utc)
    agenda = proposal_agenda([(occupied, item) for _, occupied, item in ctx.get("catalog_agenda", ())],
                             bool(ctx.get("catalog_has_schedule")), None, start, start + timedelta(days=1))
    return (picker + f'<section class="cat-panel" id="cat-date-results" data-day="{day}">'
            f'<div class="ops cat-day-agenda">{agenda}</div><h2>{len(rows)} 个可见目标</h2>{timeline}</section>')


def _coverage_picker(ctx: Mapping[str, Any], params: Mapping[str, Any], span: tuple[date, date],
                     months: Sequence[date]) -> str:
    targets = ctx["catalog_targets"]
    target = params["target"]
    day = ctx["day"]
    length = (span[1] - span[0]).days + 1
    options = ['<option value="">选择目标</option>']
    names = {key: target_label(info["name"], key) for key, info in targets.items()}
    name_count = Counter(names.values())
    for key, info in targets.items():
        count = len(info["dates"])
        name = names[key] if name_count[names[key]] == 1 else f"{names[key]}（{key}）"
        label = f"{name} · {count}/{length} 日"
        selected = " selected" if key == target else ""
        options.append(f'<option value="{esc(key)}"{selected}>{esc(label)}</option>')
    query = hidden_fields({"workspace": params["workspace"], "tab": "catalog",
                           "catalog": params["catalog"], "view": "windows", "coverage": "1"})
    error = ctx.get("catalog_target_error")
    invalid = ' aria-invalid="true" aria-describedby="catalog-target-error" autofocus' if error else ""
    feedback = '<p class="cat-coverage-error" id="catalog-target-error">请选择目标。</p>' if error else ""
    note = ""
    if target and day:
        if day not in targets[target]["dates"]:
            note = "所选日期没有可见窗口。"
        elif ctx["catalog_wait_days"] is None:
            note = f"等待时间未知。目录搜索截至 {span[1].isoformat()} UTC。"
        else:
            note = f"错过所选日，需等待 {ctx['catalog_wait_days']} 天。"
    return (
        f'<form class="cat-coverage-picker" action="/" method="get" novalidate>{query}'
        f'<label>目标<select class="input" name="target" required{invalid}>' + "".join(options) + '</select></label>'
        '<label>日期（UTC）<select class="input" name="day">'
        + _date_options(span, months, day or ctx.get("catalog_day_draft"))
        + f'</select></label>{feedback}{button("查看覆盖", type_="submit")}</form>'
        + (_coverage_summary(targets[target]["dates"], length) if target else "")
        + (f'<p class="cat-coverage-note">{esc(note)}</p>' if note else "")
    )


def _year_panel(ctx: Mapping[str, Any], span: tuple[date, date] | None, months: Sequence[date],
                params: Mapping[str, Any]) -> str:
    catalog = ctx["catalog"]
    targets = ctx.get("catalog_targets", {})
    if span:
        date_label = f"{span[0]} 至 {span[1]}"
        months_html = "".join(_month_link(month, span, params) for month in months)
        calendar_html = (f'<nav class="cat-months" aria-label="按月查看窗口" '
                         f'style="--month-columns:{min(13, len(months))}">{months_html}</nav>')
    else:
        date_label = "时段未记录"
        calendar_html = '<p>该目录未记录起止日期，可通过下方列表浏览方案与窗口。</p>'
    picker = _coverage_picker(ctx, params, span, months) if span and targets else ""
    return (
        '<section class="cat-year" id="window-year" aria-labelledby="cat-year-title">'
        '<header class="cat-chart-head"><h2 id="cat-year-title">站址可见日期</h2>'
        f'<span class="cat-date-range">{date_label} <b>UTC</b></span></header>'
        '<div class="cat-stats">'
        f'<div><strong>{fmt_text(catalog.get("opportunity_count"))}</strong><span>目录窗口</span></div>'
        f'<div><strong>{fmt_text(catalog.get("n_visible"))}</strong><span>可见目标</span></div>'
        f'</div>{picker}{calendar_html}</section>'
    )


def _proposal_row(item: Mapping[str, Any], href: str, availability: Mapping, *,
                  day: str, name: str = "", in_panel: bool = False, real: bool = False) -> str:
    snr = mapping_value(item.get("quality")).get("snr_db")
    if real:
        window_utility = item.get("window_utility")
        basis = f"窗口最高 U {fmt_num(window_utility, 4)}" if window_utility is not None else "距离、仰角"
    elif "reference_duration_s" in item:
        reference = item["reference_duration_s"]
        basis = f"{reference} 秒档的 U、G" if reference is not None else "距离、仰角"
    else:
        basis = "效用 U" if item.get("u_value") is not None else "目标、时长"
    metrics = (td(fmt_num(item.get("g_nats") if item.get("g_status") == KNOWN else None, 4))
               + td(fmt_num(item.get("u_value"), 4)))
    duration = item.get("duration_s", MISSING)
    status, reason = availability.get(item["id"], ("", ""))
    schedule_label = {"scheduled": "已排", "blocked": "冲突", "adjustment": "需调整", "clear": "无重叠"}.get(status, MISSING)
    period = esc(_window_period(item, display_day=day))
    target = f'<span class="cat-proposal-name">{esc(name)}</span> ' if name else ""
    label = f"查看 {esc(name)} 的方案，{period}" if name else f"查看 {duration} 秒方案，{period}"
    step = ' data-planning-step' if in_panel else ""
    return (
        f'<tr><td class="cat-open"><a{step} href="{href}" aria-label="{label}">'
        f'{target}{period} <span aria-hidden="true">→</span></a></td>'
        + td(duration)
        + f'<td><span class="day-plan-status" data-status="{status}" title="{esc(reason)}">{esc(schedule_label)}</span></td>'
        + td(fmt_num(snr, 2)) + metrics + td(basis) + '</tr>'
    )


def _window_rows(items: Sequence[Mapping[str, Any]]) -> str:
    rows = []
    for item in items:
        rows.append(
            '<tr>' + td(target_label(item.get("target_name"), item.get("target_id")))
            + td(_window_period(item), mono=True)
            + td(fmt_num(item.get("min_range_au"), 4), numeric=True)
            + td(fmt_num(item.get("max_elevation_deg"), 1), numeric=True)
            + td(item.get("refined_step_s") or item.get("coarse_step_s"), numeric=True) + '</tr>'
        )
    return "".join(rows)


def _page_number(raw: Any, n_pages: int) -> int:
    try:
        return min(n_pages, max(1, int(raw)))
    except (ValueError, TypeError):
        return 1


def _pager(params: Mapping[str, Any], page: int, n_pages: int, size: int) -> str:
    prev_link = (f'<a data-focus-key="previous" href="{_catalog_link(params, page=page-1)}#catalog-results">上一页</a>'
                 if page > 1 else '<span aria-disabled="true">上一页</span>')
    next_link = (f'<a data-focus-key="next" href="{_catalog_link(params, page=page+1)}#catalog-results">下一页</a>'
                 if page < n_pages else '<span aria-disabled="true">下一页</span>')
    return (f'<footer class="cat-pager"><span>共 {size} 条</span><nav aria-label="结果翻页">'
            f'{prev_link}<b>{page} / {n_pages}</b>{next_link}</nav></footer>')


def _matches(item: Mapping[str, Any], month: str, q: str, names: Mapping[str, str]) -> bool:
    start = _time(item.get("start_utc"))
    if month and (not start or start.strftime("%Y-%m") != month):
        return False
    target_id = item.get("target_id") or ""
    name = item.get("target_name") or names.get(target_id) or ""
    return q.casefold() in f"{name} {target_id}".casefold()


def _chronological(value: Any) -> float:
    stamp = _time(value)
    return stamp.timestamp() if stamp else float("inf")


def _results(ctx: Mapping[str, Any], proposals: list, windows: list, params: dict[str, Any]) -> str:
    month_link = _catalog_link(params, month=None, day=None, view="windows")
    names = {item.get("target_id"): item.get("target_name") for item in windows}
    q = params["q"]
    month = params["month"]
    target = params["target"]
    day = params["day"]
    if day:
        first_day = date.fromisoformat(day)
        last_day = first_day
        day_windows = ctx.get("catalog_day_windows", {})
        windows = [item for item in windows if item["target_id"] not in day_windows]
        windows.extend(item for group in day_windows.values() for item in group)
    elif month:
        first_day = date.fromisoformat(month + "-01")
        last_day = first_day.replace(day=calendar.monthrange(first_day.year, first_day.month)[1])
    else:
        first_day = last_day = None
    filtered_proposals = [item for item in proposals
                          if (not target or item["target_id"] == target) and _matches(item, month, q, names)]
    filtered_count = len(filtered_proposals)
    filtered_windows = [w for w in windows
                        if (not target or w["target_id"] == target) and _matches(w, "", q, names)]
    if first_day:
        start = datetime.combine(first_day, datetime.min.time(), timezone.utc)
        end = datetime.combine(last_day, datetime.max.time(), timezone.utc)
        filtered_windows = [w for w in filtered_windows
                            if parse_iso_utc(w["start_utc"]) <= end and start < parse_iso_utc(w["end_utc"])]
    viewing_windows = params["view"] == "windows"
    tabs = []
    for key, label, count in (("proposals", "候选方案", filtered_count),
                              ("windows", "机会窗口", len(filtered_windows))):
        current = ' aria-current="true"' if key == params["view"] else ""
        count_label = "" if key == "proposals" and not day else f" <span>{count}</span>"
        tabs.append(f'<a data-focus-key="view-{key}" href="{_catalog_link(params, view=key)}#catalog-results"{current}>'
                    f'{label}{count_label}</a>')
    search_fields = {"workspace": params["workspace"], "tab": "catalog", "catalog": params["catalog"],
                     "mode": params["mode"], "chart_month": params["chart_month"], "month": month,
                     "view": params["view"], "target": target, "day": day}
    search = (f'<form class="cat-search" action="/#catalog-results" method="get">'
              f'{hidden_fields(search_fields)}<input type="search" name="q" value="{esc(q)}" '
              'placeholder="目标名称或编号" aria-label="目标名称或编号"><button data-focus-key="search" type="submit">'
              '<svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.6" aria-hidden="true">'
              '<circle cx="8.5" cy="8.5" r="5.5"/><path d="m13 13 4 4"/></svg>'
              '<span class="visually-hidden">搜索目标</span></button></form>')
    clear = ""
    if month or q or day or target:
        suffix = day or month
        clear = (f'<a class="cat-clear" href="{_catalog_link(params, q=None, month=None, day=None, target=None)}#catalog-results">'
                 f'清除筛选{(" · " + esc(suffix)) if suffix else ""}</a>')
    selected = ctx.get("catalog_targets", {}).get(target)
    can_generate = (day and selected and ctx["day"] in selected["dates"] and not proposals
                    and _planning_allowed(ctx, target, ctx["day"]))
    generate = ""
    if can_generate:
        generate = form("/actions/generate_day_proposals", csrf_field(ctx.get("csrf") or "")
                        + hidden_fields({key: params[key] for key in ("workspace", "catalog", "target", "day", "mode", "chart_month")})
                        + button("生成当天候选方案"))
    if viewing_windows:
        items = sorted(filtered_windows, key=lambda p: _chronological(p.get("start_utc")))
    else:
        items = filtered_proposals
    page_size = _WINDOW_PAGE_SIZE if viewing_windows else _PAGE_SIZE
    n_pages = max(1, (len(items) + page_size - 1) // page_size)
    page = _page_number(ctx.get("page"), n_pages)
    shown = items[(page - 1) * page_size:page * page_size]
    browsing_year = viewing_windows and not first_day and bool(items)
    if browsing_year:
        body = empty_state("按月或按日查看窗口", "点击上方月份查看窗口时段，或选择目标和 UTC 日期。")
    elif viewing_windows:
        headers = (("目标", "left"), ("窗口（UTC）", "left"), ("最近距离 / AU", "right"),
                   ("最大仰角 / °", "right"), ("边界步长 / s", "right"))
        body = table(headers, _window_rows(shown), empty_title="没有符合条件的记录",
                     empty_hint="可更换月份、日期或目标。")
    else:
        real = ctx["catalog"]["coverage"].get("target_source") == "real"
        empty_title, empty_hint = "没有符合条件的记录", "可更换月份或目标名称。"
        if not proposals:
            empty_title = "尚无当天候选方案"
            if can_generate:
                empty_hint = "可按所选日期的可见窗口生成候选方案。"
            elif day and selected and ctx["day"] in selected["dates"]:
                empty_hint = ctx.get("catalog_planning_error") or "所选日期没有达到质量门限的参考候选。"
            elif day:
                empty_hint = "所选日期没有可见窗口。请选择其他日期。"
            else:
                empty_hint = "选择目标和 UTC 日期后，可在此生成目录方案。事件方案在新目标中心查看。"
        return_query = {key: params[key] for key in ("catalog", "mode", "chart_month", "month", "q", "target", "day")
                        if params.get(key)}
        if page > 1:
            return_query["page"] = page
        rows = "".join(
            _proposal_row(item, page_url(params["workspace"], "proposal", proposal=item["id"], **return_query),
                          ctx.get("candidate_schedule", {}), day=day,
                          name=target_label(names.get(item["target_id"]), item["target_id"]), real=real)
            for item in shown
        )
        body = '<div class="day-plan-table">' + table(_PROPOSAL_HEADERS, rows,
                    empty_title=empty_title, empty_hint=empty_hint) + '</div>'
    pager = _pager(params, page, n_pages, len(items)) if items and not browsing_year else ""
    heading = '<div class="cat-result-head"><nav class="cat-views" aria-label="记录类别">' + "".join(tabs) + f'</nav>{search}</div>'
    return_url = _catalog_link(params, page=page if page > 1 else None)
    return (
        f'<section class="cat-results" id="catalog-results" tabindex="-1" aria-label="目录记录" '
        f'data-catalog="{esc(params["catalog"])}" data-month-link="{month_link}" data-month="{esc(month)}" '
        f'data-target="{esc(target)}" data-day="{esc(day)}" data-catalog-return="{return_url}">'
        + heading + f'<div class="cat-filters">{generate}{clear}</div>'
        + body + pager + '</section>'
    )


def _records(ctx: Mapping[str, Any], current: Mapping[str, Any], workspace: str) -> str:
    coverage = current["coverage"]
    rows = []
    for index, catalog in enumerate(ctx.get("catalogs") or []):
        href = page_url(workspace, "catalog", catalog=catalog.get("id"))
        active = ' aria-current="true"' if catalog.get("id") == current.get("id") else ""
        stamp = fmt_utc(catalog.get("generated_at"), "%Y-%m-%d %H:%M:%S")
        label = "最新目录" if index == 0 else f"历史目录 {index}"
        rows.append('<tr>' + f'<td><a href="{href}"{active}>{label}</a></td>'
                    + td(stamp, mono=True)
                    + td(catalog.get("target_count"), numeric=True)
                    + td(catalog.get("opportunity_count"), numeric=True) + '</tr>')
    versions = table((("版本", "left"), ("生成时间（UTC）", "left"), ("目标", "right"), ("窗口", "right")),
                     "".join(rows), empty_title="暂无目录版本")
    parent_id = current.get("parent_id")
    change = "无目录比较基准。"
    if parent_id is not None:
        counts = coverage["diff_counts"]
        change = (f'与生成时的上一版比较，新增 {counts["added"]}，'
                  f'移除 {counts["removed"]}，已变化 {counts["changed"]} 个窗口。')
    failures = coverage.get("failures") or []
    fail_rows = "".join('<tr>' + td(target_label(f.get("target_name"), f.get("target_id"))) + td(f.get("reason")) + '</tr>' for f in failures)
    fail_table = (table((("目标名称", "left"), ("原因", "left")), fail_rows)
                  if failures else '<p>没有窗口搜索失败记录。</p>')
    window_summary = ("年度目录保存粗筛后细化的窗口边界，按日查询会重新检查连续可见区段。"
                      if coverage.get("window_rule") == "refined_boundaries" else "本目录版本保存粗筛窗口。")
    return (
        f'<div class="cat-records" data-catalog="{esc(current.get("id"))}"><details id="catalog-versions"><summary>目录版本'
        f'<span>{fmt_utc(current.get("generated_at"), "%Y-%m-%d %H:%M:%S")} UTC</span></summary><p>{change}</p>{versions}</details>'
        '<details id="catalog-coverage"><summary>覆盖与计算记录'
        f'<span>{fmt_text(current.get("n_visible"))} / {fmt_text(current.get("target_count"))} 个目标可见</span>'
        '</summary><div class="cat-record-note">'
        f'<p>设备配置版本 {fmt_text(current.get("profile_version"))}</p>'
        f'<p>{window_summary}</p>'
        f'<p>粗筛步长 {fmt_text(coverage.get("coarse_step_s"))} s · '
        f'细化步长 {fmt_text(coverage.get("refine_step_s"))} s · 计算耗时 {fmt_text(coverage.get("elapsed_ms"))} ms'
        f'</p></div>{fail_table}</details></div>'
    )


def _filter_params(ctx: Mapping[str, Any], months: Sequence[date], workspace: str) -> dict[str, Any]:
    month = ctx.get("month")
    day = ctx.get("day")
    view = ctx.get("view")
    return {"workspace": workspace, "catalog": ctx["catalog"]["id"],
            "month": month if not day and month in {m.strftime("%Y-%m") for m in months} else "",
            "view": view if view in {"windows", "proposals"} else "windows", "q": str(ctx.get("q") or "").strip(),
            "mode": ctx.get("mode") if ctx.get("mode") in {"target", "day"} else "",
            "chart_month": ctx.get("chart_month") or "",
            "target": ctx.get("target") or "", "day": day.isoformat() if day else ""}


def render_results(ctx: Mapping[str, Any]) -> str:
    """Render only the mutable region of a versioned catalogue."""
    catalog = ctx["catalog"]
    months = _months(_calendar_span(catalog["coverage"]))
    params = _filter_params(ctx, months, ctx["workspace"]["id"])
    return _results(ctx, ctx.get("proposals") or [], catalog["opportunities"], params)


def render_browser(ctx: Mapping[str, Any], span: tuple[date, date]) -> str:
    catalog = ctx["catalog"]
    months = _months(span)
    params = _filter_params(ctx, months, ctx["workspace"]["id"])
    mode = params["mode"] or "target"
    params["mode"] = mode
    windows = catalog["opportunities"]
    target_href = _catalog_link(params, mode="target", day=None, view=None, page=None, month=None)
    day_href = _catalog_link(params, mode="day", day=params["day"] if mode == "day" else None,
                             target=None, chart_month=None, view=None, page=None, month=None, q=None)
    active = ' aria-current="true"'
    modes = (f'<nav class="view-tabs cat-modes" aria-label="查询方式"><a href="{target_href}" data-focus-key="mode-target" data-catalog-mode="target"'
             f'{active if mode == "target" else ""}>按目标查窗口</a>'
             f'<a href="{day_href}" data-focus-key="mode-day" data-catalog-mode="day"{active if mode == "day" else ""}>按日期查窗口</a></nav>')
    content = modes + (_date_browser(ctx, params, span, windows) if mode == "day"
                       else _target_browser(ctx, params, span, months, windows))
    plan_form = ('<form action="/actions/generate_day_proposals" method="post" id="catalog-day-plan">'
                 + csrf_field(ctx.get("csrf", ""))
                 + hidden_fields({key: params[key] for key in ("workspace", "catalog", "mode", "chart_month", "q")})
                 + '</form><p id="catalog-plan-feedback" role="status" class="flash" hidden></p>')
    return_url = "" if ctx.get("catalog_date_error") else _catalog_link(params)
    return (f'<div id="catalog-browser" data-catalog="{esc(params["catalog"])}" '
            f'data-catalog-return="{return_url}" tabindex="-1">{plan_form}{content}</div>')


def render_browser_fragment(ctx: Mapping[str, Any]) -> str:
    coverage = ctx["catalog"]["coverage"]
    span = _calendar_span(coverage)
    return render_browser(ctx, span) if span else ""


def day_plan(ctx: Mapping[str, Any]) -> bool:
    return bool(ctx.get("catalog_targets") and ctx.get("target") and ctx.get("day")
                and ctx.get("mode") in {"target", "day"} and ctx.get("view") == "proposals")


def render_day_plan(ctx: Mapping[str, Any]) -> str:
    workspace = ctx["workspace"]["id"]
    version = ctx["catalog"]["id"]
    target, day, mode = ctx["target"], ctx["day"], ctx["mode"]
    month, q = ctx["chart_month"], ctx["q"]
    name = target_label(ctx["catalog_targets"][target]["name"], target)
    close = query_url(workspace, version, mode, target, day.isoformat(), chart_month=month, q=q) + "#catalog-browser"
    plans = ctx["proposals"]
    if plans:
        real = ctx["catalog"]["coverage"].get("target_source") == "real"
        rows = "".join(
            _proposal_row(item, page_url(workspace, "proposal", proposal=item["id"], mode=mode,
                                        chart_month=month or None, q=q or None) + "#catalog-browser",
                          ctx.get("candidate_schedule", {}), day=day.isoformat(), in_panel=True, real=real)
            for item in plans
        )
        threshold = mapping_value(plans[0].get("quality")).get("min_snr_db")
        note = f'本站信噪比门限 {threshold:g} dB。' if threshold is not None else ''
        body = (f'<p class="planning-note">{note}表中时长为积分时间，日程核对包含设备准备。</p>'
                '<p class="day-plan-scroll-note">横向滑动查看预测信噪比与排序依据。</p>'
                '<div class="day-plan-table" role="region" aria-label="候选方案表格" tabindex="0">'
                + table(_PROPOSAL_HEADERS, rows, caption="当天候选方案")
                + '</div>')
        definition = ('G 和 U 采用统一参考先验估算，用于比较本站候选方案。'
                      if real else '信息增益 G 以 nats 计。效用 U 综合收益、紧迫性和设备成本。')
        body += ('<details class="planning-table-notes"><summary>指标说明</summary>'
                 f'<p>{definition}'
                 '信噪比缺少估算依据时显示「—」。与锁定预约或停机时段重叠时不能排入。'
                 '「需调整」表示预览会列出拟移除的未锁定任务，确认发布后才会移除。</p></details>')
    elif ctx.get("msg") and ctx.get("msg_level") != "info":
        body = empty_state("没有可用候选方案", "")
    elif day in ctx["catalog_targets"][target]["dates"] and _planning_allowed(ctx, target, day):
        body = form("/actions/generate_day_proposals", csrf_field(ctx["csrf"])
                    + hidden_fields({"workspace": workspace, "catalog": version, "target": target,
                                     "day": day, "mode": mode, "chart_month": month, "q": q})
                    + button("生成当天候选方案"))
    elif day in ctx["catalog_targets"][target]["dates"]:
        body = empty_state("当天无法规划", ctx.get("catalog_planning_error") or "没有达到质量门限的参考候选。")
    else:
        body = empty_state("所选日期没有可见窗口", "返回目录选择其他日期。")
    if day in ctx["catalog_targets"][target]["dates"]:
        wait = ctx["catalog_wait_days"]
        note = f"下一次可见日期在 {wait} 天后。" if wait is not None else "在此目录的覆盖范围内，当天是最后一个可见日。"
        body += f'<p class="planning-note">{note}</p>'
    return panel('<section id="catalog-results">' + body + '</section>',
                 stage="当天候选方案", context=f"{name} · {day} UTC", close=close,
                 message=ctx.get("msg", "") if not plans or ctx.get("msg_level") != "info" else "",
                 level=ctx.get("msg_level", "info"))


def render(ctx: Mapping[str, Any]) -> str:
    """渲染「年度机会目录」整页。

    无目录时只输出生成入口与空状态；已有目录时依次输出年历统计、候选方案与
    机会窗口结果、目录版本记录。若目录所用的设备配置版本与当前配置不一致，
    额外提示需要重新生成。

    Args:
        ctx: 页面上下文，需含 workspace；可选 catalog（当前目录版本）、
            profile（当前设备配置）、proposals（该目录的候选方案）、csrf。

    Returns:
        页面主体的 HTML 片段。
    """
    if "library" in ctx:
        return render_target_library(ctx)
    if day_plan(ctx):
        by_date = ctx["mode"] == "day"
        background = render({**ctx, "view": "", "target": "" if by_date else ctx["target"],
                             "day": ctx["day"] if by_date else None})
        return with_background(background, render_day_plan(ctx))
    catalog = ctx.get("catalog") or {}
    workspace = ctx["workspace"]["id"]
    profile = ctx.get("profile") or {}
    identity = profile.get("identity") or {}
    generate = form("/actions/survey", csrf_field(ctx.get("csrf") or "") + hidden_fields({"workspace": workspace})
                    + button("生成新目录" if catalog else "生成年度目录", disabled=not bool(profile)))
    version_link = '<a class="btn btn--secondary" href="#catalog-versions">目录版本</a>' if catalog else ""
    library_link = f'<a class="btn btn--secondary" href="{page_url(workspace, "catalog", library=1)}">全部目标</a>'
    head = page_head(kicker="", title="年度机会目录", actions=library_link + version_link + generate)
    if not catalog:
        action = f'<a class="btn btn--secondary" href="{page_url(workspace, "equipment")}">查看设备能力</a>'
        hint = "使用上方按钮按当前设备配置计算观测机会。" if profile else "请先配置设备能力，再生成年度目录。"
        return head + empty_state("尚未生成年度目录", hint, action=action)
    saved_version = catalog.get("profile_version")
    current_version = identity.get("version")
    snapshot_note = ""
    if saved_version and current_version and (
        saved_version != current_version or catalog.get("equipment_profile_id") != identity.get("id")
    ):
        snapshot_note = (
            f'<p class="notice">此目录按历史设备配置 {esc(saved_version)} 生成。'
            f'请生成新目录，使用当前配置 {esc(current_version)} 规划观测。</p>'
        )
    elif ctx.get("catalog_planning_error"):
        snapshot_note = f'<p class="notice">{esc(ctx["catalog_planning_error"])}</p>'
    windows = catalog["opportunities"]
    proposals = list(ctx.get("proposals") or [])
    span = _calendar_span(catalog["coverage"])
    months = _months(span)
    params = _filter_params(ctx, months, workspace)
    recommendation = render_recommendations(ctx)
    if span and (params["mode"] or not (ctx.get("view") or params["month"])):
        return head + snapshot_note + recommendation + render_browser(ctx, span) + _records(ctx, catalog, workspace)
    return (head + snapshot_note + recommendation + _year_panel(ctx, span, months, params)
            + _results(ctx, proposals, windows, params) + _records(ctx, catalog, workspace))

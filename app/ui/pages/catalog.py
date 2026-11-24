"""年度目录读视图。图、筛选和翻页始终绑定到同一个目录版本。"""

from __future__ import annotations

import calendar
import json
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
from typing import Any, Mapping, Sequence

from beamplanner_status import FEASIBILITY_URGENCY, INFORMATION_NEEDED, KNOWN, UTILITY
from ..components import button, csrf_field, empty_state, form, hidden_fields, page_head, table, td
from ..format import MISSING, esc, fmt_num, fmt_text, fmt_utc, label_of, parse_iso_utc, target_label, utc_interval
from ..nav import page_url

_TRACKS = {
    UTILITY: "收益量化",
    FEASIBILITY_URGENCY: "可行性与紧迫性",
    INFORMATION_NEEDED: "待补信息",
}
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
           months: Sequence[date], windows: Sequence[Mapping[str, Any]], dates: set[date]) -> str:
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
        f'data-series="{esc(json.dumps(data, separators=(",", ":")))}"></canvas>'
        f'<div aria-hidden="true">{ticks}</div><div class="cat-chart-highlight" hidden></div></div></div>'
        '<p class="visually-hidden" id="cat-chart-keys">用左右方向键查看日期与时段。全年视图按 Enter 查看对应月份。</p>'
        '<p class="visually-hidden" id="cat-chart-live" aria-live="polite"></p></div>'
    )


def _plan_link(params: Mapping[str, Any], target: str, day: date, text: str, label: str) -> str:
    href = _catalog_link(params, target=target, day=day, view="proposals", page=None, track=None)
    return f'<a class="cat-plan-link" href="{href}#catalog-results" aria-label="{esc(label)}">{text}</a>'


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
    duration = (span[1] - span[0]).days + 1
    rows = []
    for item in selected:
        covered = _segments([item], *span)
        actions = "<br>".join(_plan_link(params, target, day, "规划该日" if len(covered) == 1 else f"规划 {day:%m-%d}",
                                         f"规划 {day} 的 {names[target]}") for day in covered)
        rows.append(f'<tr>{td(_window_period(item), mono=True)}<td>{actions}</td></tr>')
    listing = table((("粗筛窗口（UTC）", "left"), ("方案", "right")), "".join(rows))
    listing = f'<div class="workbench-readout cat-window-table">{listing}</div>'
    if len(rows) > 15 and len(dates) == duration:
        opened = ' open' if params["day"] else ''
        listing = (f'<details class="cat-window-list" data-window-target="{esc(target)}"{opened}>'
                   '<summary><span class="cat-window-expand">展开日内窗口</span>'
                   f'<span class="cat-window-collapse">收起日内窗口</span></summary>{listing}</details>')
    no_window = ('<p class="cat-coverage-note">所选日期没有可见窗口。</p>'
                 if ctx.get("day") and ctx["day"] not in dates else '')
    return (
        f'<div class="cat-target-layout">{sidebar}<section class="cat-panel"><h2>{esc(names[target])}</h2>'
        f'<div class="cat-target-coverage">{_coverage_summary(dates, duration)}{no_window}</div>'
        + _chart(params, span, months, selected, dates) + listing + '</section></div>'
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
    visible = {key for key, info in targets.items() if day in info["dates"]}
    by_target: dict[str, list] = defaultdict(list)
    for window in windows:
        if window["target_id"] in visible:
            by_target[window["target_id"]].append(window)
    rows = []
    for key in sorted(visible, key=lambda key: (str(targets[key]["name"]).casefold(), key)):
        name = target_label(targets[key]["name"], key)
        bars = []
        for start, end in sorted(_segments(by_target[key], day, day)[day]):
            bars.append(
                f'<span class="cat-daily-time" style="--at:{start / 86400:.8%}">{_clock(start)}</span>'
                f'<span class="cat-daily-time" style="--at:{end / 86400:.8%}">{_clock(end)}</span>'
                f'<span class="cat-daily-segment" style="--from:{start / 86400:.8%};--span:{(end - start) / 86400:.8%}" aria-hidden="true"></span>'
            )
        plan = _plan_link(params, key, day, "规划该目标 →", f"规划 {name}")
        rows.append(f'<div class="cat-timeline-row"><strong>{esc(name)}</strong><div class="cat-daily-axis">'
                    '<div class="cat-daily-track" aria-hidden="true"></div>' + "".join(bars) + f'</div>{plan}</div>')
    ticks = "".join(f'<span>{value:02d}:00</span>' for value in (0, 6, 12, 18, 24))
    timeline = ('<div class="cat-timeline"><div class="cat-timeline-row cat-axis-guide" aria-hidden="true"><span></span>'
                f'<div class="cat-axis-labels">{ticks}</div><span></span></div>' + "".join(rows) + '</div>') if rows else ''
    return (picker + f'<section class="cat-panel" id="cat-date-results" data-day="{day}">'
            f'<h2>{len(rows)} 个可见目标</h2>{timeline}</section>')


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
    full_windows = bool(catalog.get("coverage", {}).get("full_windows"))
    targets = ctx.get("catalog_targets", {})
    if span:
        date_label = f"{span[0]} 至 {span[1]}"
        months_html = "".join(_month_link(month, span, params) for month in months)
        calendar_html = (f'<nav class="cat-months" aria-label="按月查看窗口" '
                         f'style="--month-columns:{min(13, len(months))}">{months_html}</nav>')
    else:
        date_label = "时段未记录"
        calendar_html = '<p>该目录未记录起止日期，可通过下方列表浏览方案与窗口。</p>'
    picker = _coverage_picker(ctx, params, span, months) if full_windows and span and targets else ""
    title = "站址可见日期" if full_windows else "观测窗口"
    window_label = "粗筛窗口" if full_windows else "机会窗口"
    return (
        '<section class="cat-year" id="window-year" aria-labelledby="cat-year-title">'
        f'<header class="cat-chart-head"><h2 id="cat-year-title">{title}</h2>'
        f'<span class="cat-date-range">{date_label} <b>UTC</b></span></header>'
        '<div class="cat-stats">'
        f'<div><strong>{fmt_text(catalog.get("opportunity_count"))}</strong><span>{window_label}</span></div>'
        f'<div><strong>{fmt_text(catalog.get("n_visible"))}</strong><span>可见目标</span></div>'
        f'</div>{picker}{calendar_html}</section>'
    )


def _proposal_rows(items: Sequence[Mapping[str, Any]], names: Mapping[str, str],
                   ctx: Mapping[str, Any], params: Mapping[str, Any], page: int) -> str:
    rows = []
    return_query = {key: params[key] for key in ("catalog", "mode", "chart_month", "month", "q", "track", "target", "day")
                    if params.get(key)}
    if page > 1:
        return_query["page"] = page
    for item in items:
        target_id = item.get("target_id") or ""
        href = page_url(params["workspace"], "proposal", proposal=item.get("id"), **return_query)
        name = target_label(names.get(target_id), target_id)
        target = f'<td class="cat-target"><a href="{href}">{esc(name)}</a></td>'
        feasibility = label_of(ctx.get("labels"), "feasibility", item.get("feasibility_status"))
        if params["track"] in {UTILITY, "all"}:
            comparison = td(fmt_num(item.get("g_nats"), 4), numeric=True) + td(fmt_num(item.get("u_value"), 4), numeric=True)
        else:
            comparison = td(fmt_utc(item.get("expires_at")), mono=True)
        if params["day"]:
            reference = item["reference_duration_s"]
            basis = "几何排序" if reference is None else f"{reference} 秒 U/G"
            if item["g_status"] != KNOWN:
                basis += " · G 不可用"
            elif item["u_value"] is None:
                basis += " · U 不可用"
            comparison += td(basis)
        rows.append(
            '<tr>' + target + td(_window_period(item, display_day=params["day"]), mono=True)
            + td(item.get("duration_s"), numeric=True) + comparison + td(feasibility)
            + f'<td class="cat-open"><a href="{href}" aria-label="查看 {esc(name)} 的方案">查看 →</a></td></tr>'
        )
    return "".join(rows)


def _window_rows(items: Sequence[Mapping[str, Any]]) -> str:
    rows = []
    for item in items:
        rows.append(
            '<tr>' + td(target_label(item.get("target_name"), item.get("target_id")))
            + td(_window_period(item), mono=True)
            + td(fmt_num(item.get("min_range_au"), 4), numeric=True)
            + td(fmt_num(item.get("max_elevation_deg"), 1), numeric=True)
            + td(item.get("coarse_step_s"), numeric=True) + '</tr>'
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
    # Month links preserve the requested track, including automatic track choice.
    month_link = _catalog_link(params, month=None, day=None, view="windows")
    names = {item.get("target_id"): item.get("target_name") for item in windows}
    q = params["q"]
    month = params["month"]
    target = params["target"]
    day = params["day"]
    if day:
        first_day = date.fromisoformat(day)
        last_day = first_day
    elif month:
        first_day = date.fromisoformat(month + "-01")
        last_day = first_day.replace(day=calendar.monthrange(first_day.year, first_day.month)[1])
    else:
        first_day = last_day = None
    full_windows = bool(ctx["catalog"].get("coverage", {}).get("full_windows"))
    tracks: dict[str, list] = {key: [] for key in _TRACKS}
    filtered_proposals = [item for item in proposals
                          if (not target or item["target_id"] == target) and _matches(item, month, q, names)]
    for item in filtered_proposals:
        if item.get("ranking_mode") in tracks:
            tracks[item["ranking_mode"]].append(item)
    filtered_count = len(filtered_proposals)
    filtered_windows = [w for w in windows
                        if (not target or w["target_id"] == target) and _matches(w, "" if full_windows else month, q, names)]
    if full_windows and first_day:
        start = datetime.combine(first_day, datetime.min.time(), timezone.utc)
        end = datetime.combine(last_day, datetime.max.time(), timezone.utc)
        filtered_windows = [w for w in filtered_windows
                            if parse_iso_utc(w["start_utc"]) <= end and start < parse_iso_utc(w["end_utc"])]
    requested = params["track"]
    track = requested if requested in _TRACKS else ("all" if day else next((k for k, v in tracks.items() if v), UTILITY))
    viewing_windows = params["view"] == "windows"
    params = {**params, "track": track}
    tabs = []
    for key, label, count in (("proposals", "当天候选方案" if full_windows else "候选方案", filtered_count),
                              ("windows", "机会窗口", len(filtered_windows))):
        current = ' aria-current="true"' if key == params["view"] else ""
        count_label = "" if key == "proposals" and full_windows and not day else f" <span>{count}</span>"
        tabs.append(f'<a data-focus-key="view-{key}" href="{_catalog_link(params, view=key)}#catalog-results"{current}>'
                    f'{label}{count_label}</a>')
    search_fields = {"workspace": params["workspace"], "tab": "catalog", "catalog": params["catalog"],
                     "mode": params["mode"], "chart_month": params["chart_month"], "month": month,
                     "view": params["view"], "track": track, "target": target, "day": day}
    search = (f'<form class="cat-search" action="/#catalog-results" method="get">'
              f'{hidden_fields(search_fields)}<input type="search" name="q" value="{esc(q)}" '
              'placeholder="目标名称或编号" aria-label="目标名称或编号"><button data-focus-key="search" type="submit">'
              '<svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.6" aria-hidden="true">'
              '<circle cx="8.5" cy="8.5" r="5.5"/><path d="m13 13 4 4"/></svg>'
              '<span class="visually-hidden">搜索目标</span></button></form>')
    filters = ""
    if not viewing_windows:
        choices = []
        choices_by_track = {"all": "全部", **_TRACKS} if day else _TRACKS
        for key, label in choices_by_track.items():
            current = ' aria-current="true"' if track == key else ""
            count = filtered_count if key == "all" else len(tracks[key])
            choices.append(f'<a data-focus-key="track-{key}" href="{_catalog_link(params, track=key)}#catalog-results"{current}>'
                           f'{label} <span>{count}</span></a>')
        filters = f'<nav class="cat-tracks" aria-label="方案分轨">{"".join(choices)}</nav>'
    clear = ""
    if month or q or day or target:
        suffix = day or month
        clear = (f'<a class="cat-clear" href="{_catalog_link(params, q=None, month=None, day=None, target=None)}#catalog-results">'
                 f'清除筛选{(" · " + esc(suffix)) if suffix else ""}</a>')
    selected = ctx.get("catalog_targets", {}).get(target)
    can_generate = day and selected and ctx["day"] in selected["dates"] and not proposals
    generate = ""
    if can_generate:
        generate = form("/actions/generate_day_proposals", csrf_field(ctx.get("csrf") or "")
                        + hidden_fields({key: params[key] for key in ("workspace", "catalog", "target", "day", "mode", "chart_month")})
                        + button("生成当天候选方案"))
    if viewing_windows:
        items = sorted(filtered_windows, key=lambda p: _chronological(p.get("start_utc")))
    elif track == "all":
        items = filtered_proposals
    else:
        items = tracks[track]
    page_size = _WINDOW_PAGE_SIZE if viewing_windows and full_windows else _PAGE_SIZE
    n_pages = max(1, (len(items) + page_size - 1) // page_size)
    page = _page_number(ctx.get("page"), n_pages)
    shown = items[(page - 1) * page_size:page * page_size]
    browsing_year = viewing_windows and full_windows and not first_day and bool(items)
    if browsing_year:
        body = empty_state("按月或按日查看窗口", "点击上方月份查看窗口时段，或选择目标和 UTC 日期。")
    elif viewing_windows:
        headers = (("目标", "left"), ("窗口（UTC）", "left"), ("最近距离 / AU", "right"),
                   ("最大仰角 / °", "right"), ("粗筛步长 / s", "right"))
        body = table(headers, _window_rows(shown), empty_title="没有符合条件的记录",
                     empty_hint="可更换月份、日期或目标。")
    else:
        comparison = (("G / nats", "right"), ("效用 U", "right")) if track in {UTILITY, "all"} else (("窗口截止（UTC）", "left"),)
        if day:
            comparison += (("排序依据", "left"),)
        headers = (("目标", "left"), ("观测时段（UTC）", "left"), ("时长 / s", "right"),
                   *comparison, ("可行性", "left"), ("方案", "left"))
        empty_title, empty_hint = "没有符合条件的记录", "可更换月份、目标名称或查看其他分类。"
        if full_windows and not proposals:
            empty_title = "尚无当天候选方案"
            if can_generate:
                empty_hint = "可按所选日期的可见窗口生成候选方案。"
            elif day:
                empty_hint = "所选日期没有可见窗口。请选择其他日期。"
            else:
                empty_hint = "选择目标和 UTC 日期后，可在此生成目录方案。事件方案在新目标中心查看。"
        body = table(headers, _proposal_rows(shown, names, ctx, params, page),
                     empty_title=empty_title, empty_hint=empty_hint)
    pager = _pager(params, page, n_pages, len(items)) if items and not browsing_year else ""
    planned_view = full_windows and params["mode"] and day and selected and not viewing_windows
    heading = '<div class="cat-result-head"><nav class="cat-views" aria-label="记录类别">' + "".join(tabs) + f'</nav>{search}</div>'
    if planned_view:
        name = target_label(selected["name"], target)
        heading = f'<div class="cat-plan-head"><h2>{esc(name)}</h2><time>{day} UTC</time></div><h3>当天候选方案</h3>'
        if ctx["day"] in selected["dates"]:
            wait = ctx.get("catalog_wait_days")
            if wait is None:
                _, last = _calendar_span(ctx["catalog"]["coverage"])
                note = f"等待时间未知。目录搜索截至 {last} UTC。"
            else:
                note = f"错过所选日，需等待 {wait} 天。"
            heading += f'<p class="cat-coverage-note">{note}</p>'
        clear = ""
    readout = " workbench-readout" if planned_view else ""
    return_url = _catalog_link(params, page=page if page > 1 else None)
    return (
        f'<section class="cat-results{readout}" id="catalog-results" tabindex="-1" aria-label="目录记录" '
        f'data-catalog="{esc(params["catalog"])}" data-month-link="{month_link}" data-month="{esc(month)}" '
        f'data-target="{esc(target)}" data-day="{esc(day)}" data-catalog-return="{return_url}">'
        + heading + f'<div class="cat-filters">{filters}{generate}{clear}</div>'
        + body + pager + '</section>'
    )


def _records(ctx: Mapping[str, Any], current: Mapping[str, Any], workspace: str) -> str:
    coverage = current.get("coverage") or {}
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
    change = "首个目录版本"
    if parent_id is not None:
        counts = coverage["diff_counts"]
        change = (f'与生成时的上一版比较，新增 {counts["added"]}，'
                  f'移除 {counts["removed"]}，已变化 {counts["changed"]} 个窗口。')
    failures = coverage.get("failures") or []
    fail_rows = "".join('<tr>' + td(target_label(f.get("target_name"), f.get("target_id"))) + td(f.get("reason")) + '</tr>' for f in failures)
    fail_table = (table((("目标名称", "left"), ("原因", "left")), fail_rows)
                  if failures else '<p>没有粗筛失败记录。</p>')
    return (
        f'<div class="cat-records" data-catalog="{esc(current.get("id"))}"><details id="catalog-versions"><summary>目录版本'
        f'<span>{fmt_utc(current.get("generated_at"), "%Y-%m-%d %H:%M:%S")} UTC</span></summary><p>{change}</p>{versions}</details>'
        '<details id="catalog-coverage"><summary>覆盖与计算记录'
        f'<span>{fmt_text(current.get("n_visible"))} / {fmt_text(current.get("target_count"))} 个目标可见</span>'
        '</summary><div class="cat-record-note">'
        f'<p>设备配置版本 {fmt_text(current.get("profile_version"))}</p>'
        + ('<p>数据为目录扫描所得的全量粗筛窗口。</p>' if coverage.get("full_windows")
           else '<p>此目录的窗口范围为每个目标最多四段粗筛窗口。</p>')
        + f'<p>粗筛步长 {fmt_text(coverage.get("coarse_step_s"))} s · '
        f'细化步长 {fmt_text(coverage.get("refine_step_s"))} s · 计算耗时 {fmt_text(coverage.get("elapsed_ms"))} ms'
        f'</p></div>{fail_table}</details></div>'
    )


def _filter_params(ctx: Mapping[str, Any], months: Sequence[date], workspace: str) -> dict[str, Any]:
    month = ctx.get("month")
    day = ctx.get("day")
    default_view = "windows" if ctx["catalog"]["coverage"].get("full_windows") else "proposals"
    view = ctx.get("view")
    return {"workspace": workspace, "catalog": ctx["catalog"]["id"], "track": ctx.get("track") or "",
            "month": month if not day and month in {m.strftime("%Y-%m") for m in months} else "",
            "view": view if view in {"windows", "proposals"} else default_view, "q": str(ctx.get("q") or "").strip(),
            "mode": ctx.get("mode") if ctx.get("mode") in {"target", "day"} else "",
            "chart_month": ctx.get("chart_month") or "",
            "target": ctx.get("target") or "", "day": day.isoformat() if day else ""}


def render_results(ctx: Mapping[str, Any]) -> str:
    """Render only the mutable region of a versioned catalogue."""
    catalog = ctx["catalog"]
    months = _months(_calendar_span(catalog.get("coverage") or {}))
    params = _filter_params(ctx, months, ctx["workspace"]["id"])
    return _results(ctx, ctx.get("proposals") or [], catalog.get("opportunities") or [], params)


def render_browser(ctx: Mapping[str, Any], span: tuple[date, date]) -> str:
    catalog = ctx["catalog"]
    months = _months(span)
    params = _filter_params(ctx, months, ctx["workspace"]["id"])
    mode = params["mode"] or "target"
    params["mode"] = mode
    windows = catalog["opportunities"]
    target_href = _catalog_link(params, mode="target", day=None, view=None, page=None, track=None, month=None)
    day_href = _catalog_link(params, mode="day", day=params["day"] if mode == "day" else None,
                             target=None, chart_month=None, view=None, page=None, track=None, month=None, q=None)
    if params["view"] == "proposals" and params["day"] and params["target"]:
        back = _catalog_link(params, target=params["target"] if mode == "target" else None,
                             view=None, page=None, track=None, month=None, q=None)
        caption = "目标查询" if mode == "target" else "日期查询"
        content = f'<a class="cat-back" href="{back}">← 返回{caption}</a>' + _results(ctx, ctx["proposals"], windows, params)
    else:
        active = ' aria-current="true"'
        modes = (f'<nav class="view-tabs cat-modes" aria-label="查询方式"><a href="{target_href}" data-focus-key="mode-target" data-catalog-mode="target"'
                 f'{active if mode == "target" else ""}>按目标查窗口</a>'
                 f'<a href="{day_href}" data-focus-key="mode-day" data-catalog-mode="day"{active if mode == "day" else ""}>按日期查窗口</a></nav>')
        content = modes + (_date_browser(ctx, params, span, windows) if mode == "day"
                           else _target_browser(ctx, params, span, months, windows))
    return_url = "" if ctx.get("catalog_date_error") else _catalog_link(params)
    return (f'<div id="catalog-browser" data-catalog="{esc(params["catalog"])}" '
            f'data-catalog-return="{return_url}" tabindex="-1">{content}</div>')


def render_browser_fragment(ctx: Mapping[str, Any]) -> str:
    coverage = ctx["catalog"]["coverage"]
    span = _calendar_span(coverage) if coverage.get("full_windows") else None
    return render_browser(ctx, span) if span else ""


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
    catalog = ctx.get("catalog") or {}
    workspace = ctx["workspace"]["id"]
    profile = ctx.get("profile") or {}
    identity = profile.get("identity") or {}
    generate = form("/actions/survey", csrf_field(ctx.get("csrf") or "") + hidden_fields({"workspace": workspace})
                    + button("生成新目录" if catalog else "生成年度目录", disabled=not bool(profile)))
    version_link = '<a class="btn btn--secondary" href="#catalog-versions">目录版本</a>' if catalog else ""
    head = page_head(kicker="", title="年度机会目录", actions=version_link + generate)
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
    windows = list(catalog.get("opportunities") or [])
    proposals = list(ctx.get("proposals") or [])
    span = _calendar_span(catalog.get("coverage") or {})
    months = _months(span)
    params = _filter_params(ctx, months, workspace)
    if span and catalog["coverage"].get("full_windows") and (
        params["mode"] or not (ctx.get("view") or params["month"])
    ):
        return head + snapshot_note + render_browser(ctx, span) + _records(ctx, catalog, workspace)
    return (head + snapshot_note + _year_panel(ctx, span, months, params)
            + _results(ctx, proposals, windows, params) + _records(ctx, catalog, workspace))

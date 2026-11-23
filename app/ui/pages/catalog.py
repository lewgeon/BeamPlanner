"""年度目录读视图。图、筛选和翻页始终绑定到同一个目录版本。"""

from __future__ import annotations

import calendar
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from typing import Any, Mapping, Sequence

from beamplanner_status import FEASIBILITY_URGENCY, INFORMATION_NEEDED, KNOWN, UTILITY
from ..components import button, csrf_field, empty_state, form, hidden_fields, page_head, table, td
from ..format import MISSING, esc, fmt_num, fmt_text, fmt_utc, label_of, parse_iso_utc, target_label
from ..nav import page_url

_TRACKS = {
    UTILITY: "收益量化",
    FEASIBILITY_URGENCY: "可行性与紧迫性",
    INFORMATION_NEEDED: "待补信息",
}
_PAGE_SIZE = 10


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


def _window_label(item: Mapping[str, Any]) -> str:
    start, end = _time(item.get("start_utc")), _time(item.get("end_utc"))
    if not start or not end:
        return MISSING
    end_format = "%H:%M" if start.date() == end.date() else "%Y-%m-%d %H:%M"
    return (f'<span class="cat-date">{start:%Y-%m-%d}</span>'
            f'<small>{start:%H:%M} – {end.strftime(end_format)}</small>')


def _catalog_link(params: Mapping[str, Any], **changes: Any) -> str:
    query = {**params, **changes}
    workspace = query.pop("workspace")
    return page_url(workspace, "catalog", **{k: v for k, v in query.items() if v not in (None, "")})


def _calendar_month(month: date, span: tuple[date, date], counts: Counter[date] | None,
                    params: Mapping[str, Any], *, full_windows: bool) -> str:
    key = month.strftime("%Y-%m")
    days = calendar.monthrange(month.year, month.month)[1]
    cells = []
    total = 0
    for index in range(42) if counts is not None else ():
        number = index - month.weekday() + 1
        day = date(month.year, month.month, number) if 1 <= number <= days else None
        if not day or not span[0] <= day <= span[1]:
            cells.append('<i class="cat-day blank"></i>')
            continue
        n = counts[day]
        total += n
        label = ("有可见窗口" if n else "无可见窗口") if full_windows else f"{n} 个窗口"
        cells.append(f'<i class="cat-day level-{min(n, 2)}" title="{day.isoformat()} · {label}"></i>')
    current = ' aria-current="true"' if params.get("month") == key else ""
    year = f'<small class="cat-month-year">{month.year}</small>' if span[0].year != span[1].year else ""
    href = _catalog_link(params, month=key, day=None)
    summary = ""
    if counts is not None:
        unit = "个可见日" if full_windows else "个窗口"
        summary = f"，{total} {unit}"
    grid = ('<span class="cat-days" aria-hidden="true">' + "".join(cells) + '</span>'
            f'<span class="cat-month-total">{total}</span>') if counts is not None else ""
    return (f'<a class="cat-month" data-month="{key}" href="{href}#window-year" aria-label="{month.year} 年 '
            f'{month.month} 月{summary}，按月筛选"{current}>'
            f'<span class="cat-month-label">{year}{month.month:02d}<small>月</small></span>'
            f'{grid}</a>')


def _coverage_picker(ctx: Mapping[str, Any], params: Mapping[str, Any], span: tuple[date, date]) -> str:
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
        label = f"{name} · {count}/{length} 日" + (" · 全年可用" if count == length else "")
        selected = " selected" if key == target else ""
        options.append(f'<option value="{esc(key)}"{selected}>{esc(label)}</option>')
    query = hidden_fields({"workspace": params["workspace"], "tab": "catalog",
                           "catalog": params["catalog"], "view": "windows"})
    note = ""
    if target and day:
        if day not in targets[target]["dates"]:
            note = "所选日期没有可见窗口。"
        elif ctx["catalog_wait_days"] is None:
            note = f"等待时间未知。目录搜索截至 {span[1].isoformat()} UTC。"
        else:
            note = f"错过所选日，需等待 {ctx['catalog_wait_days']} 天。"
    return (
        f'<form class="cat-coverage-picker" action="/#window-year" method="get">{query}'
        '<label>目标<select class="input" name="target" required>' + "".join(options) + '</select></label>'
        f'<label>日期（UTC）<input class="input" type="date" name="day" min="{span[0]}" max="{span[1]}" '
        f'value="{esc(params["day"])}"></label>{button("查看覆盖", type_="submit")}</form>'
        + (f'<p class="cat-coverage-note">{esc(note)}</p>' if note else "")
    )


def _year_panel(ctx: Mapping[str, Any], span: tuple[date, date] | None, months: Sequence[date],
                windows: Sequence[Mapping[str, Any]], proposals: Sequence[Mapping[str, Any]],
                params: Mapping[str, Any]) -> str:
    catalog = ctx["catalog"]
    full_windows = bool(catalog.get("coverage", {}).get("full_windows"))
    targets = ctx.get("catalog_targets", {})
    selected = targets.get(params["target"])
    counts: Counter[date] | None
    if full_windows:
        counts = Counter(selected["dates"]) if selected else None
    else:
        counts = Counter(start.date() for item in windows if (start := _time(item.get("start_utc"))))
    if span:
        date_label = f"{span[0]:%Y.%m.%d} — {span[1]:%Y.%m.%d}"
        months_html = "".join(_calendar_month(month, span, counts, params, full_windows=full_windows) for month in months)
        calendar_html = f'<div class="cat-months" style="--month-columns:{min(13, len(months))}">{months_html}</div>'
    else:
        date_label = "时段未记录"
        calendar_html = '<p>该目录未记录起止日期，可通过下方列表浏览方案与窗口。</p>'
    legend = ('<div class="cat-key" aria-label="每日窗口数图例">'
              '<span><i class="cat-day level-0"></i>0</span>'
              '<span><i class="cat-day level-1"></i>1</span>'
              '<span><i class="cat-day level-2"></i>2+</span></div>')
    picker = _coverage_picker(ctx, params, span) if full_windows and span and targets else ""
    title = "站址可见日期" if full_windows else "观测窗口年历"
    caption = "按月筛选窗口 · UTC" if full_windows else "每格一天，按窗口开始日计数 · 点选月份筛选"
    if full_windows:
        legend = '<span>每格一天，橙色表示有可见窗口</span>' if selected else ""
    proposal_count = "" if full_windows else f"<div><strong>{len(proposals)}</strong><span>候选方案</span></div>"
    window_label = "粗筛窗口" if full_windows else "机会窗口"
    return (
        '<section class="cat-year" id="window-year" aria-labelledby="cat-year-title">'
        f'<header class="cat-chart-head"><h2 id="cat-year-title">{title}</h2>'
        f'<span class="cat-date-range">{date_label} <b>UTC</b></span></header>'
        '<div class="cat-stats">'
        f'<div><strong>{fmt_text(catalog.get("opportunity_count"))}</strong><span>{window_label}</span></div>'
        f'<div><strong>{fmt_text(catalog.get("n_visible"))}</strong><span>可见目标</span></div>'
        f'{proposal_count}</div>'
        f'{picker}{calendar_html}<footer class="cat-chart-foot">'
        f'<span>{caption}</span>'
        f'{legend}</footer></section>'
    )


def _proposal_rows(items: Sequence[Mapping[str, Any]], names: Mapping[str, str],
                   ctx: Mapping[str, Any], params: Mapping[str, Any], page: int) -> str:
    rows = []
    return_query = {key: params[key] for key in ("catalog", "month", "q", "track", "target", "day")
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
            '<tr>' + target + f'<td>{_window_label(item)}</td>'
            + td(item.get("duration_s"), numeric=True) + comparison + td(feasibility)
            + f'<td class="cat-open"><a href="{href}" aria-label="查看 {esc(name)} 的方案">查看 →</a></td></tr>'
        )
    return "".join(rows)


def _window_rows(items: Sequence[Mapping[str, Any]]) -> str:
    rows = []
    for item in items:
        rows.append(
            '<tr>' + td(target_label(item.get("target_name"), item.get("target_id")))
            + f'<td>{_window_label(item)}</td>'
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
    month_link = _catalog_link(params, month=None, day=None)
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
    for key, label, count in (("proposals", "候选方案", filtered_count),
                              ("windows", "机会窗口", len(filtered_windows))):
        current = ' aria-current="true"' if key == params["view"] else ""
        tabs.append(f'<a data-focus-key="view-{key}" href="{_catalog_link(params, view=key)}#catalog-results"{current}>'
                    f'{label} <span>{count}</span></a>')
    search_fields = {"workspace": params["workspace"], "tab": "catalog", "catalog": params["catalog"],
                     "month": month, "view": params["view"], "track": track, "target": target, "day": day}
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
                        + hidden_fields({key: params[key] for key in ("workspace", "catalog", "target", "day")})
                        + button("生成当天候选方案"))
    if viewing_windows:
        items = sorted(filtered_windows, key=lambda p: _chronological(p.get("start_utc")))
    elif track == "all":
        items = filtered_proposals
    else:
        items = tracks[track]
    n_pages = max(1, (len(items) + _PAGE_SIZE - 1) // _PAGE_SIZE)
    page = _page_number(ctx.get("page"), n_pages)
    shown = items[(page - 1) * _PAGE_SIZE:page * _PAGE_SIZE]
    if viewing_windows:
        headers = (("目标", "left"), ("窗口（UTC）", "left"), ("最近距离 / AU", "right"),
                   ("最大仰角 / °", "right"), ("粗筛步长 / s", "right"))
        rows = _window_rows(shown)
    else:
        comparison = (("G / nats", "right"), ("效用 U", "right")) if track in {UTILITY, "all"} else (("窗口截止（UTC）", "left"),)
        if day:
            comparison += (("排序依据", "left"),)
        headers = (("目标", "left"), ("观测时段（UTC）", "left"), ("时长 / s", "right"),
                   *comparison, ("可行性", "left"), ("方案", "left"))
        rows = _proposal_rows(shown, names, ctx, params, page)
    empty_title, empty_hint = "没有符合条件的记录", "可更换月份、目标名称或查看其他分类。"
    if full_windows and not viewing_windows and not proposals:
        empty_title, empty_hint = "尚无当天候选方案", "请选择目标和 UTC 日期，再生成当天候选方案。"
        if can_generate:
            empty_hint = "可按所选日期的可见窗口生成候选方案。"
        elif day:
            empty_hint = "所选日期没有可见窗口。请选择其他日期。"
    body = table(headers, rows, empty_title=empty_title, empty_hint=empty_hint)
    return (
        f'<section class="cat-results" id="catalog-results" tabindex="-1" aria-label="目录记录" '
        f'data-catalog="{esc(params["catalog"])}" data-month-link="{month_link}" data-month="{esc(month)}" '
        f'data-target="{esc(target)}" data-day="{esc(day)}">'
        '<div class="cat-result-head"><nav class="cat-views" aria-label="记录类别">'
        + "".join(tabs) + f'</nav>{search}</div><div class="cat-filters">{filters}{generate}{clear}</div>'
        + body + _pager(params, page, n_pages, len(items)) + '</section>'
    )


def _records(ctx: Mapping[str, Any], current: Mapping[str, Any], workspace: str) -> str:
    coverage = current.get("coverage") or {}
    rows = []
    for catalog in ctx.get("catalogs") or []:
        href = page_url(workspace, "catalog", catalog=catalog.get("id"))
        active = ' aria-current="true"' if catalog.get("id") == current.get("id") else ""
        stamp = _time(catalog.get("generated_at"))
        rows.append('<tr>' + f'<td><a href="{href}"{active}>{esc(catalog.get("id"))}</a></td>'
                    + td(stamp.strftime("%Y-%m-%d %H:%M") if stamp else MISSING)
                    + td(catalog.get("target_count"), numeric=True)
                    + td(catalog.get("opportunity_count"), numeric=True) + '</tr>')
    versions = table((("版本", "left"), ("生成时间（UTC）", "left"), ("目标", "right"), ("窗口", "right")),
                     "".join(rows), empty_title="暂无目录版本")
    parent_id = current.get("parent_id")
    change = "首个目录版本"
    if parent_id is not None:
        counts = coverage["diff_counts"]
        change = (f'与父版本 {esc(parent_id)} 比较，新增 {counts["added"]}，'
                  f'移除 {counts["removed"]}，已变化 {counts["changed"]} 个窗口。')
    failures = coverage.get("failures") or []
    fail_rows = "".join('<tr>' + td(target_label(f.get("target_name"), f.get("target_id"))) + td(f.get("reason")) + '</tr>' for f in failures)
    fail_table = table((("目标名称", "left"), ("原因", "left")), fail_rows, empty_title="没有粗筛失败记录")
    return (
        '<div class="cat-records"><details id="catalog-versions"><summary>目录版本'
        f'<span>{fmt_text(current.get("id"))}</span></summary><p>{change}</p>{versions}</details>'
        '<details id="catalog-coverage"><summary>覆盖与计算记录'
        f'<span>{fmt_text(current.get("n_visible"))} / {fmt_text(current.get("target_count"))} 个目标可见</span>'
        '</summary><div class="cat-record-note">'
        f'<p>设备配置 {fmt_text(current.get("equipment_profile_id"))} / {fmt_text(current.get("profile_version"))}'
        f' · 策略 {fmt_text(current.get("policy_version"))}</p>'
        + ('<p>数据为目录扫描所得的全量粗筛窗口。</p>' if coverage.get("full_windows")
           else '<p>此目录的窗口范围为每个目标最多四段粗筛窗口。</p>')
        + f'<p>粗筛步长 {fmt_text(coverage.get("coarse_step_s"))} s · '
        f'细化步长 {fmt_text(coverage.get("refine_step_s"))} s · 计算耗时 {fmt_text(coverage.get("elapsed_ms"))} ms'
        f' · 可见目标占比 {fmt_num(coverage.get("coverage_ratio"), 3)}</p></div>{fail_table}</details></div>'
    )


def _filter_params(ctx: Mapping[str, Any], months: Sequence[date], workspace: str) -> dict[str, Any]:
    month = ctx.get("month")
    day = ctx.get("day")
    default_view = "windows" if ctx["catalog"]["coverage"].get("full_windows") else "proposals"
    view = ctx.get("view")
    return {"workspace": workspace, "catalog": ctx["catalog"]["id"], "track": ctx.get("track") or "",
            "month": month if not day and month in {m.strftime("%Y-%m") for m in months} else "",
            "view": view if view in {"windows", "proposals"} else default_view, "q": str(ctx.get("q") or "").strip(),
            "target": ctx.get("target") or "", "day": day.isoformat() if day else ""}


def render_results(ctx: Mapping[str, Any]) -> str:
    """Render only the mutable region of a versioned catalogue."""
    catalog = ctx["catalog"]
    months = _months(_calendar_span(catalog.get("coverage") or {}))
    params = _filter_params(ctx, months, ctx["workspace"]["id"])
    return _results(ctx, ctx.get("proposals") or [], catalog.get("opportunities") or [], params)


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
    head = page_head(kicker="", title="年度机会目录",
                     lede="按设备配置筛选已知小行星的几何可见窗口，数据来自合成二体星历。",
                     actions=version_link + generate)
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
    return (head + snapshot_note + _year_panel(ctx, span, months, windows, proposals, params)
            + _results(ctx, proposals, windows, params) + _records(ctx, catalog, workspace))

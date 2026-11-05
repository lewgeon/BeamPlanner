"""年度机会目录页（契约：C-PAGE-CONTENT@1 的 catalog 清单）。

页面结构：页头（目录性质 notice + 生成/刷新表单）→ 页内锚点导航 → 6 项关键
指标 → 双轨方案表与机会窗口表（主栏）→ 目录版本、版本差异、覆盖与失败
（右栏）。所有数值列右对齐并使用等宽数字，单位与精度沿用既有渲染口径。
"""

from __future__ import annotations

from typing import Any, Mapping, Sequence

from ..components import (
    badge,
    button,
    csrf_field,
    empty_state,
    form,
    hidden_fields,
    metric,
    metrics,
    notice,
    page_head,
    rules,
    section,
    status_badge,
    subnav,
    table,
    td,
)
from ..format import MISSING, esc, fmt_dt, fmt_num, fmt_text
from ..nav import page_url

# 锚点与 subnav 文案必须一一对应（C-PAGE-CONTENT@1）。
_SUBNAV = (
    ("sec-metrics", "关键指标"),
    ("sec-utility", "收益量化轨"),
    ("sec-feasibility", "可行性—紧迫性轨"),
    ("sec-windows", "机会窗口"),
    ("sec-versions", "目录版本"),
    ("sec-diff", "版本差异"),
    ("sec-coverage", "覆盖与失败"),
)

# 两轨方案表共用同一套列（字段与单位保持不变）。
_PROPOSAL_HEADERS = (
    ("目标", "left"),
    ("窗口", "left"),
    ("时长", "right"),
    ("G/nats", "right"),
    ("U", "right"),
    ("轨道", "left"),
    ("可行性", "left"),
)

_WINDOW_HEADERS = (
    ("目标", "left"),
    ("开始", "left"),
    ("结束", "left"),
    ("最小距离/AU", "right"),
    ("最大仰角", "right"),
    ("粗筛步长", "right"),
)

_VERSION_HEADERS = (
    ("ID", "left"),
    ("生成", "left"),
    ("可见/目标", "right"),
    ("窗口", "right"),
    ("耗时", "right"),
)


def _workspace_id(ctx: Mapping[str, Any]) -> str:
    return str((ctx.get("workspace") or {}).get("id") or "")


def _link_cell(href: str, text: Any, *, mono: bool = False) -> str:
    """首列链接单元格（首列在窄视口横向滚动时保持可见）。"""
    classes = "table__first table__mono" if mono else "table__first"
    return f'<td class="{classes}"><a href="{href}">{esc(text)}</a></td>'


def _proposal_rows(
    proposals: Sequence[Mapping[str, Any]],
    ctx: Mapping[str, Any],
    limit: int = 20,
) -> str:
    """双轨方案行：字段/链接/徽章口径与原页面一致，最多 ``limit`` 行。"""
    labels = ctx.get("labels")
    workspace_id = _workspace_id(ctx)
    rows = []
    for item in proposals[:limit]:
        link = page_url(workspace_id, "proposal", proposal=item.get("id"))
        window = f'{fmt_dt(item.get("start_utc"))}–{fmt_dt(item.get("end_utc"))}'
        duration = fmt_text(item.get("duration_s")) + " s"
        ranking = status_badge(
            item.get("ranking_mode") or "",
            kind="ranking",
            labels=labels,
        )
        feasibility = status_badge(item.get("feasibility_status") or "", labels=labels)
        rows.append(
            "<tr>"
            + _link_cell(link, item.get("target_id"), mono=True)
            + td(window, mono=True)
            + td(duration, numeric=True, mono=True)
            + td(fmt_num(item.get("g_nats"), 4), numeric=True, mono=True)
            + td(fmt_num(item.get("u_value"), 4), numeric=True, mono=True)
            + f"<td>{ranking}</td><td>{feasibility}</td></tr>"
        )
    return "".join(rows)


def _window_rows(opportunities: Sequence[Mapping[str, Any]], limit: int = 20) -> str:
    """机会窗口行：6 列字段保持不变，数值列右对齐 + 等宽。"""
    rows = []
    for item in opportunities[:limit]:
        rows.append(
            "<tr>"
            + td(item.get("target_name"), first=True)
            + td(fmt_dt(item.get("start_utc")), mono=True)
            + td(fmt_dt(item.get("end_utc")), mono=True)
            + td(fmt_num(item.get("min_range_au"), 4), numeric=True, mono=True)
            + td(fmt_num(item.get("max_elevation_deg"), 1) + "°", numeric=True, mono=True)
            + td(fmt_text(item.get("coarse_step_s")) + "s", numeric=True, mono=True)
            + "</tr>"
        )
    return "".join(rows)


def _version_rows(
    catalogs: Sequence[Mapping[str, Any]],
    catalog: Mapping[str, Any] | None,
    ctx: Mapping[str, Any],
) -> str:
    """目录版本行；当前版本以 ``aria-current`` + 「当前」徽章双重标识。"""
    workspace_id = _workspace_id(ctx)
    current_id = catalog.get("id") if catalog else None
    rows = []
    for item in catalogs:
        link = page_url(workspace_id, "catalog", catalog=item.get("id"))
        is_current = bool(current_id) and item.get("id") == current_id
        current_mark = ' aria-current="true"' if is_current else ""
        badge_html = badge("当前", "info") if is_current else ""
        visible = (
            fmt_text(item.get("n_visible")) + "/" + fmt_text(item.get("target_count"))
        )
        coverage = item.get("coverage") or {}
        elapsed = fmt_text(coverage.get("elapsed_ms")) + " ms"
        rows.append(
            "<tr>"
            + f'<td class="table__first table__mono"><a href="{link}"{current_mark}>'
            + f'{esc(item.get("id"))}</a> {badge_html}</td>'
            + td(fmt_dt(item.get("generated_at")), mono=True)
            + td(visible, numeric=True, mono=True)
            + td(fmt_text(item.get("opportunity_count")), numeric=True, mono=True)
            + td(elapsed, numeric=True, mono=True)
            + "</tr>"
        )
    return "".join(rows)


def _diff_body(
    previous: Mapping[str, Any] | None,
    diff: Mapping[str, Any],
) -> str:
    """版本差异：新增/移除/变化计数与父版本；首版给出固定文案。"""
    if not previous:
        return '<p class="muted">首次目录，无父版本。</p>'
    added = len(diff.get("added") or [])
    removed = len(diff.get("removed") or [])
    changed = len(diff.get("changed") or [])
    return (
        '<p class="muted">与上一版本比较：'
        f"新增 {added}，移除 {removed}，窗口/质量变化 {changed}。</p>"
        f'<p class="muted">父版本：{esc(previous.get("id")) or MISSING}</p>'
    )


def _coverage_body(coverage: Mapping[str, Any]) -> str:
    """覆盖与失败：说明同一分母口径，失败列表折叠且最多展示 30 条。"""
    failures = list(coverage.get("failures") or [])
    count = len(failures)
    if failures:
        failure_items = [
            f'{item.get("target_id") or MISSING}：{item.get("reason") or MISSING}'
            for item in failures[:30]
        ]
        list_html = rules(failure_items, empty="本次无失败目标")
    else:
        list_html = empty_state(
            "本次没有失败目标",
            "全部目标都完成了年度粗筛；失败目标会保留在同一分母，不计成无窗口。",
        )
    more_hint = (
        f'<p class="muted">其余 {count - 30} 个失败目标未展开。</p>'
        if count > 30
        else ""
    )
    return (
        '<p class="muted">失败目标保留在同一分母，不把失败记成无窗口。'
        f"本次失败 {count} 个。</p>"
        f"<details><summary>查看失败目标（前 30）</summary>{list_html}{more_hint}</details>"
    )


def _metrics_body(
    catalog: Mapping[str, Any] | None,
    proposals: Sequence[Mapping[str, Any]],
    coverage: Mapping[str, Any],
) -> str:
    """6 项关键指标；空目录在指标后追加可执行的空状态。"""
    current = catalog or {}
    body = metrics(
        (
            metric("目标", fmt_text(current.get("target_count"))),
            metric("可见目标", fmt_text(current.get("n_visible"))),
            metric("机会窗口", fmt_text(current.get("opportunity_count"))),
            metric("方案", fmt_text(len(proposals))),
            metric("计算耗时", fmt_text(coverage.get("elapsed_ms")), unit="ms"),
            metric("覆盖率", fmt_num(coverage.get("coverage_ratio"), 3)),
        ),
        columns=6,
    )
    if not catalog:
        body += empty_state(
            "尚未生成年度机会目录",
            "使用页头的“生成/刷新年度目录”创建首个版本；生成后这里会显示目标、"
            "可见目标、机会窗口、方案数、耗时与覆盖率。",
        )
    return body


def render(ctx: Mapping[str, Any]) -> str:
    """渲染年度机会目录页（只消费 ``ctx`` 与本地组件）。"""
    catalog = ctx.get("catalog")
    previous = ctx.get("previous_catalog")
    diff = ctx.get("catalog_diff") or {}
    proposals = list(ctx.get("proposals") or [])
    coverage = (catalog or {}).get("coverage") or {}
    opportunities = list((catalog or {}).get("opportunities") or [])

    utilities = [
        item for item in proposals if item.get("ranking_mode") == "utility"
    ]
    feasibility = [
        item
        for item in proposals
        if item.get("ranking_mode") == "feasibility_urgency"
    ]

    metrics_section = section(
        "sec-metrics",
        title="关键指标",
        lead="口径为当前目录版本生成时的快照：目标与机会窗口来自粗筛，方案数来自本次目录关联方案。",
        body=_metrics_body(catalog, proposals, coverage),
    )

    utility_section = section(
        "sec-utility",
        title="收益量化轨方案（可按 U 比较）",
        lead="双轨之一：G 有输入、单位与协方差时按 U 比较；未知收益不补 0。前 20 条。",
        body=table(
            _PROPOSAL_HEADERS,
            _proposal_rows(utilities, ctx, 20),
            empty_title="收益量化轨暂无方案",
            empty_hint="生成/刷新年度目录后，G 可用的目标会在这里按 U 排序出现。",
        ),
    )

    feasibility_section = section(
        "sec-feasibility",
        title="可行性—紧迫性轨方案（G 不可用，不提供定量收益）",
        lead="双轨之二：G 缺失或短弧非 Gaussian 时按可行性—紧迫性排序。前 20 条。",
        body=table(
            _PROPOSAL_HEADERS,
            _proposal_rows(feasibility, ctx, 20),
            empty_title="可行性—紧迫性轨暂无方案",
            empty_hint="G 不可用的目标会进入本轨；生成目录后在这里按可行性—紧迫性查看。",
        ),
    )

    windows_section = section(
        "sec-windows",
        title="机会窗口（前 20）",
        lead="几何满足条件的候选窗口，不代表设备空闲或获准使用。",
        body=table(
            _WINDOW_HEADERS,
            _window_rows(opportunities, 20),
            empty_title="当前版本无机会窗口",
            empty_hint="刷新年度目录后会重新计算粗筛与细化窗口。",
        ),
    )

    versions_section = section(
        "sec-versions",
        title="目录版本",
        lead="目录是不可变版本；切换版本只改变展示，不修改已发布日程。",
        body=table(
            _VERSION_HEADERS,
            _version_rows(ctx.get("catalogs") or [], catalog, ctx),
            compact=True,
            empty_title="尚未生成年度目录",
            empty_hint="使用页头的“生成/刷新年度目录”创建首个版本。",
        ),
    )

    diff_section = section(
        "sec-diff",
        title="版本差异",
        body=_diff_body(previous, diff),
    )

    coverage_section = section(
        "sec-coverage",
        title="覆盖与失败",
        body=_coverage_body(coverage),
    )

    workspace_id = _workspace_id(ctx)
    survey_form = form(
        "/actions/survey",
        csrf_field(ctx.get("csrf") or "")
        + hidden_fields({"workspace": workspace_id})
        + button("生成/刷新年度目录"),
    )
    page = page_head(
        kicker="CORE FUNCTION 1",
        title="未来一年观测机会目录",
        lede="先对完整一年粗筛，再对候选窗口细化。目录是不可变 CatalogVersion；失败不替换已发布目录。",
        actions=survey_form,
    )
    notice_html = notice(
        "目录性质：",
        "合成二体几何，"
        f"粗筛步长 {fmt_text(coverage.get('coarse_step_s'), '3600')} 秒，"
        f"细化 {fmt_text(coverage.get('refine_step_s'), '60')} 秒；"
        "不是 JPL 真实星历，也不是设备可测性结论。"
        "目录只含生成时已知目标，不预测尚未发现天体；"
        "可见窗口不代表设备空闲或获准使用。",
    )

    main_col = utility_section + feasibility_section + windows_section
    side_col = versions_section + diff_section + coverage_section
    return (
        page
        + notice_html
        + subnav(_SUBNAV)
        + metrics_section
        + f'<div class="layout"><div class="main-col">{main_col}</div>'
        f'<aside class="side-col">{side_col}</aside></div>'
    )
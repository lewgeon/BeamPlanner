"""年度机会目录的分目标和分日期推荐。"""

from typing import Any, Mapping

from ...recommendation_request import PRIORITIES, RecommendationQuery
from ..components import button, csrf_field, empty_state, form, hidden_fields, table
from ..format import esc, fmt_num, fmt_utc_interval, target_label
from ..nav import page_url


_STATUS = {
    "below_threshold": "预测未达标",
    "unknown": "资料不足",
    "no_window": "当天无可见区段",
    "no_slot": "窗口或剩余时间不足",
    "schedule": "已发布日程无空档",
    "schedule_quality": "已发布日程占用了可达标的时段",
    "budget": "总机时上限不足",
    "stale": "目标档案已更新，请生成新目录",
}


def _option(value: str, label: str, selected: str) -> str:
    mark = " selected" if value == selected else ""
    return f'<option value="{esc(value)}"{mark}>{esc(label)}</option>'


def _visit_form(ctx: Mapping[str, Any], **fields: str) -> str:
    return hidden_fields({"workspace": ctx["workspace"]["id"], "catalog": ctx["catalog"]["id"], **fields})


def _target_select(ctx: Mapping[str, Any], name: str, selected: str, *, required: bool) -> str:
    values = sorted(ctx["catalog_targets"].items(), key=lambda item: (str(item[1]["name"]).casefold(), item[0]))
    options = _option("", "选择目标" if required else "从需求中识别", selected)
    options += "".join(_option(key, target_label(info["name"], key), selected) for key, info in values)
    mark = " required" if required else ""
    return f'<label>目标<select class="input" name="{name}"{mark}>{options}</select></label>'


def _query_form(ctx: Mapping[str, Any], draft: Mapping[str, str]) -> str:
    by_target = draft["recommend"] != "day"
    mode = "target" if by_target else "day"
    target = ""
    if by_target:
        selected = draft.get("recommend_target") or ctx.get("target") or ""
        target = _target_select(ctx, "recommend_target", selected, required=True)
    first, last = map(esc, ctx["recommendation_span"])
    start = esc(draft["recommend_start"])
    end = esc(draft["recommend_end"])
    label = "起始日期（UTC）" if by_target else "观测日期（UTC）"
    fields = (target + f'<label>{label}<input class="input" type="date" name="recommend_start" '
              f'value="{start}" min="{first}" max="{last}" required></label>')
    if by_target:
        fields += ('<label>结束日期（UTC）<input class="input" type="date" name="recommend_end" '
                   f'value="{end}" min="{first}" max="{last}" required></label>')
    priorities_html = "".join(_option(value, title, draft["recommend_priority"]) for value, title in PRIORITIES.items())
    fields += (
        '<label>总机时上限（分钟）<input class="input" type="number" name="recommend_minutes" min="1" '
        f'value="{esc(draft.get("recommend_minutes", ""))}" placeholder="不限"></label>'
        '<label>期望质量余量（dB）<input class="input" type="number" name="recommend_margin" min="0" '
        f'step="any" value="{esc(draft["recommend_margin"])}"></label>'
        f'<label>推荐偏好<select class="input" name="recommend_priority">{priorities_html}</select></label>'
    )
    hidden = _visit_form(ctx, tab="catalog", recommend=mode, search_recommendations="1")
    return form("/#catalog-recommendations", hidden + fields + button("查询观测推荐", type_="submit"),
                method="get", cls="cat-recommend-form")


def _open_form(ctx: Mapping[str, Any], query: RecommendationQuery, row: Any,
               proposal: dict[str, Any], label: str) -> str:
    fields = query.fields()
    return form("/actions/open_recommendation", csrf_field(ctx["csrf"]) + _visit_form(
        ctx, **fields, from_tab="recommendations", from_catalog=ctx["catalog"]["id"],
        selection_day=row.day.isoformat(), selection_target=row.target_id, proposal_id=proposal["id"],
    ) + button(label, variant="secondary", size="sm"))


def _proposal_summary(proposal: dict[str, Any]) -> str:
    integration = proposal["duration_s"] // 60
    occupied = proposal["occupied_seconds"] / 60
    window = fmt_utc_interval(proposal["start_utc"], proposal["end_utc"])
    return (f'<strong>{window}</strong><br>'
            f'<span>积分 {integration} 分钟 · 占机 {occupied:g} 分钟</span>')


def _comparison(query: RecommendationQuery, preferred: dict[str, Any], shortest: dict[str, Any]) -> str:
    extra = (preferred["occupied_seconds"] - shortest["occupied_seconds"]) / 60
    delta = round(preferred["quality"]["snr_db"] - shortest["quality"]["snr_db"], 2)
    time = f"多占机 {extra:g} 分钟" if extra else "占机时间相同"
    difference = "相同" if delta == 0 else f'{"高" if delta > 0 else "低"} {abs(delta):.2f} dB'
    threshold = preferred["quality"]["min_snr_db"]
    text = (f"与最省机时方案相比，推荐方案{time}，预测信噪比{difference}。"
            f"余量是预测信噪比高出本站 {threshold:g} dB 门限的部分。")
    if shortest["quality_margin_db"] < query.margin_db <= preferred["quality_margin_db"]:
        text += (f"若实际信噪比较预测值低 {query.margin_db:g} dB，"
                 "推荐方案仍可达到门限，最省机时方案则会低于门限。")
    return f'<p>{esc(text)}</p>'


def _row(ctx: Mapping[str, Any], query: RecommendationQuery, row: Any) -> str:
    subject = row.day if query.mode == "target" else target_label(row.target_name, row.target_id)
    if row.preferred is None:
        details = []
        if row.missing:
            details.append("、".join(row.missing))
        if row.required_seconds is not None:
            details.append(f'当天预计达标至少需占机 {row.required_seconds / 60:g} 分钟')
        if row.closest is not None:
            details.append(f'当前条件下最佳试算 {row.closest["quality"]["snr_db"]:.2f} dB，'
                           f'距门限 {abs(row.closest["quality_margin_db"]):.2f} dB')
        return (f'<tr><th scope="row">{esc(subject)}</th><td colspan="3">'
                f'<strong>{esc(_STATUS[row.status])}</strong> {esc("。".join(details))}</td></tr>')
    preferred = row.preferred
    main = _proposal_summary(preferred) + _open_form(ctx, query, row, preferred, "打开推荐方案")
    quality = preferred["quality"]
    status = "预计达标，余量低于偏好" if row.status == "low_margin" else "预计达标"
    metrics = f'G {fmt_num(preferred["g_nats"], 2)} nats · U {fmt_num(preferred["u_value"], 4)}'
    if preferred["components"].get("reference_prior"):
        metrics += ' · 统一参考先验'
    basis = (f'<strong>{status}</strong><br>{quality["snr_db"]:.2f} dB'
             f' · 余量 {preferred["quality_margin_db"]:+.2f} dB<br>{metrics}')
    shortest = row.shortest
    if shortest["id"] == preferred["id"]:
        alternative = "同为最省机时"
    else:
        alternative = (f'<details><summary>最少占机 {shortest["occupied_seconds"] / 60:g} 分钟</summary>'
                       + _proposal_summary(shortest) + f'<br>{shortest["quality"]["snr_db"]:.2f} dB'
                       + f' · 余量 {shortest["quality_margin_db"]:+.2f} dB'
                       + _open_form(ctx, query, row, shortest, "打开最省机时方案") + '</details>')
    return f'<tr><th scope="row">{esc(subject)}</th><td>{main}</td><td>{basis}</td><td>{alternative}</td></tr>'


def _results(ctx: Mapping[str, Any]) -> str:
    if error := ctx.get("recommendation_error"):
        return f'<p class="cat-coverage-error" role="alert">{esc(error)}</p>'
    query = ctx.get("recommendation_query")
    if query is None:
        return ""
    rows = ctx["recommendation_rows"]
    if not rows:
        return empty_state("查询范围内无目录可见窗口", "可扩大日期范围或选择其他目标。")
    count = sum(row.preferred is not None for row in rows)
    unit = "个目录可见日" if query.mode == "target" else "个目录可见目标"
    summary = (f"已评估 {len(rows)} {unit}，其中 {count} 项有预计达标方案。"
               if count else f"已评估 {len(rows)} {unit}，当前查询条件下没有预计达标方案。")
    headers = (("日期（UTC）" if query.mode == "target" else "目标", "left"),
               ("推荐方案（UTC）", "left"), ("预测质量与排序依据", "left"), ("最省机时（UTC）", "left"))

    def group(items: list) -> str:
        return ('<div class="cat-recommend-results" role="region" aria-label="观测推荐结果" tabindex="0">'
                + table(headers, "".join(_row(ctx, query, row) for row in items), compact=True) + '</div>')

    tail = ""
    if len(rows) > 10:
        tail = f'<details><summary>查看其余 {len(rows) - 10} 项</summary>{group(rows[10:])}</details>'
    comparison = ""
    if len(rows) == 1 and count and rows[0].preferred["id"] != rows[0].shortest["id"]:
        comparison = _comparison(query, rows[0].preferred, rows[0].shortest)
    return f'<p role="status">{esc(summary)}</p>' + group(rows[:10]) + comparison + tail


def render_recommendations(ctx: Mapping[str, Any]) -> str:
    draft = ctx.get("recommendation_draft")
    if draft is None:
        return ""
    workspace = ctx["workspace"]["id"]
    catalog = ctx["catalog"]["id"]
    current_mode = "day" if draft["recommend"] == "day" else "target"
    modes = []
    for mode, label in (("target", "按目标查日期"), ("day", "按日期查目标")):
        url = page_url(workspace, "catalog", catalog=catalog, recommend=mode,
                       recommend_start=draft["recommend_start"]) + "#catalog-recommendations"
        current = ' aria-current="true"' if mode == current_mode else ""
        modes.append(f'<a href="{url}"{current}>{label}</a>')
    if ctx["settings"].llm_enabled:
        previous = ctx.get("recommendation_query")
        ai_form = form("/actions/interpret_planning_request", csrf_field(ctx["csrf"]) + _visit_form(ctx)
                       + (hidden_fields(previous.fields()) if previous is not None else "")
                       + _target_select(ctx, "planning_target", draft.get("recommend_target") or ctx.get("target", ""),
                                        required=False)
                       + '<label>观测需求<textarea class="input" name="planning_request" maxlength="500" '
                         'rows="2" required placeholder="例如：2027-01-01 有 40 分钟机时，推荐一个定轨目标"></textarea></label>'
                       + button("让 AI 规划", variant="secondary"), cls="cat-recommend-ai")
    else:
        ai_form = '<p>配置模型服务后可用自然语言查询观测推荐。</p>'
    return (
        '<section class="cat-panel cat-recommend" id="catalog-recommendations">'
        '<h2>观测推荐</h2>'
        f'<details><summary>AI 观测规划</summary>{ai_form}</details>'
        '<nav class="cat-views" aria-label="观测推荐查询方式">' + "".join(modes) + '</nav>'
        + _query_form(ctx, draft)
        + '<p class="cat-recommend-hint">测距测速定轨。按分钟试算，机时含准备与积分，按当前已发布日程检查空档。</p>'
        + _results(ctx) + '</section>'
    )

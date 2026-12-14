"""候选观测方案：窗口、收益与成本，以及进入日程预览的操作。"""

from __future__ import annotations

from typing import Any, Mapping

from beamplanner_status import KNOWN, PROFILE_CHANGED, RESCHEDULED, SUPERSEDED, UNKNOWN, WITHDRAWN
from ...planning_request import proposal_return_fields
from ..components import button, csrf_field, empty_state, field_list, form, hidden_fields, page_head, rules, status_badge, table
from ..format import esc, fmt_num, fmt_text, fmt_utc, fmt_utc_interval, label_of, mapping_value, parse_iso_utc, sequence_value, target_label
from ..nav import page_url
from ..planning import proposal_source
from .schedule import proposal_agenda
from .target_library import source_records


def _origin(ctx: Mapping[str, Any], proposal: Mapping[str, Any], workspace: str) -> str:
    origin = proposal_return_fields(ctx)
    if source := proposal_source(workspace, origin, proposal.get("event_id")):
        text, href = source
    else:
        filters = origin
        day = mapping_value(ctx.get("proposal_catalog_windows")).get("day")
        if day:
            filters.update(view="proposals", target=proposal["target_id"], day=day)
        text = "返回当天候选方案" if day else "返回年度目录"
        href = page_url(workspace, "catalog", catalog=proposal.get("catalog_version_id"), **filters) + "#catalog-results"
    return f'<a class="op-back" href="{href}"><span aria-hidden="true">←</span> {text}</a>'


def _catalog_windows(trace: Mapping[str, Any] | None) -> str:
    source = trace["source"] if trace is not None else None
    source_period = fmt_utc_interval(source["start_utc"], source["end_utc"]) if source else "未记录"
    source_field = ("目录来源窗口（UTC）", source_period)
    if trace is None:
        return field_list((source_field,), columns=1) + '<p class="op-note">该目录方案未保存计算窗口证据。</p>'

    calculation = trace["refined"]
    if calculation:
        calculated = fmt_utc_interval(calculation["start_utc"], calculation["end_utc"])
    else:
        calculated = "采用目录来源窗口" if source else "未记录"
    return field_list((
        source_field,
        ("方案计算窗口（UTC）", calculated),
    ), columns=1)


def _window(ctx: Mapping[str, Any], proposal: Mapping[str, Any], target: Mapping[str, Any]) -> str:
    canonical_id = target.get("canonical_id")
    if canonical_id == proposal.get("target_id"):
        canonical_id = None
    start, end = proposal.get("start_utc"), proposal.get("end_utc")
    setup_start = ctx.get("proposal_setup_start")
    setup_seconds = proposal.get("setup_seconds")
    if setup_seconds == 0:
        setup = "无需设备准备"
    else:
        scope = "计算窗口前" if proposal.get("setup_scope") == "pre" else "计算窗口内"
        setup = (f'{fmt_utc_interval(setup_start, start)}'
                 f'<span class="op-interval-note"> · {fmt_text(setup_seconds)} s · {scope}</span>')
    windows = ""
    if proposal.get("catalog_version_id"):
        windows = _catalog_windows(ctx.get("proposal_catalog_windows"))
    elif proposal.get("event_id"):
        trace = ctx.get("proposal_event_trace")
        if trace:
            window = trace["window"]
            windows = field_list((
                ("方案计算窗口（UTC）", fmt_utc_interval(window["start_utc"], window["end_utc"])),
                ("计算所用轨道版本", fmt_text(trace["orbit_version"])),
                ("计算所用设备版本", fmt_text(trace["profile_version"])),
            ), columns=1)
        else:
            windows = field_list((
                ("方案计算窗口（UTC）", "未记录"),
                ("计算所用轨道版本", "未记录"),
                ("计算所用设备版本", "未记录"),
            ), columns=1)
    return (
        '<section class="op-window"><div class="op-section-head"><h2>方案时段</h2></div>'
        '<div class="op-intervals">'
        + field_list((
            ("设备准备（UTC）", setup),
            ("积分观测（UTC）", f'{fmt_utc_interval(start, end)}'
             f'<span class="op-interval-note"> · {fmt_text(proposal.get("duration_s"))} s</span>'),
            ("所需设备占用（UTC）", fmt_utc_interval(setup_start, end)),
        ), columns=1)
        + '</div><details class="op-details"><summary>计算窗口、方案记录与目标档案</summary>'
        + windows
        + field_list((
            ("方案标识", fmt_text(proposal.get("id"))),
            ("方案版本", fmt_text(proposal.get("version"))),
            ("天体编号", fmt_text(canonical_id)),
            ("档案轨道版本", fmt_text(target.get("orbit_version"))),
            ("窗口截止（UTC）", fmt_utc(proposal.get("expires_at"), None)),
        ))
        + '</details></section>'
    )


def _gain(proposal: Mapping[str, Any]) -> str:
    components = mapping_value(proposal.get("components"))
    parts = "".join(
        f'<tr><td>{esc(key)}</td><td>{fmt_num(value, 4)}</td></tr>'
        for key, value in components.items() if isinstance(value, (int, float))
    )
    reason = components.get("g_reason") if proposal.get("g_status") != KNOWN else ""
    g_value = f'{fmt_num(proposal["g_nats"], 4)} <small>nats</small>' if proposal.get("g_status") == KNOWN else "G 不可用"
    u_value = fmt_num(proposal["u_value"], 4) if proposal.get("u_value") is not None else "U 不可用"
    prior = mapping_value(components.get("reference_prior"))
    prior_note = ""
    if prior:
        prior_note = (
            '<p class="op-note"><strong>统一参考先验</strong>用于比较方案。'
            f'距离标准差 {fmt_num(prior["sigma_range_m"] / 1000, 0)} km，'
            f'距离率标准差 {fmt_num(prior["sigma_range_rate_mps"], 1)} m/s，'
            f'相关系数 {fmt_num(prior["correlation"], 0)}。'
            f'U 的信息增益归一化基准为 {fmt_num(prior["g_ref_nats"], 0)} nats。'
            '目标实际轨道误差需按其定轨协方差估计。</p>'
        )
    return (
        '<section class="op-sheet"><div class="op-section-head"><h2>信息增益与效用分解</h2></div>'
        '<p class="op-note">G 表示二维距离—距离率局部高斯信息增益。U 按本站策略综合收益、紧迫性与资源成本。</p>'
        + prior_note
        + f'<div class="op-reading-pair"><div><span>信息增益 G</span><strong>{g_value}</strong></div>'
        f'<div><span>效用 U</span><strong>{u_value}</strong></div></div>'
        + (f'<p class="op-note">{fmt_text(reason)}</p>' if reason else "")
        + '<details class="op-details"><summary>查看计算分量</summary>'
        + table((("分量", "left"), ("数值", "right")), parts, caption="信息增益与效用分量",
                empty_title="没有可核算的数值分量")
        + '</details></section>'
    )


def _quality(proposal: Mapping[str, Any], distance_au: float | None) -> str:
    quality = mapping_value(proposal.get("quality"))
    cost = mapping_value(proposal.get("cost"))
    evidence = [str(item.get("note") or item.get("kind") or "") if isinstance(item, Mapping) else str(item)
                for item in sequence_value(proposal.get("evidence")) if item]
    missing = sequence_value(quality.get("missing"))
    assumptions = sequence_value(proposal.get("assumptions"))
    cost_note = cost.get("assumption") or cost.get("reason")
    if cost_note:
        assumptions.append(cost_note)
    return (
        '<section class="op-sheet"><div class="op-section-head"><h2>预测质量与成本</h2></div>'
        '<p class="op-note">预测信噪比按积分中点站心距离和方案积分时长估算。</p>'
        + field_list((
            ("预测质量", status_badge(str(quality.get("status") or UNKNOWN), kind="quality")),
            ("计算窗口最近距离 / AU", fmt_num(distance_au, 6)),
            ("积分中点站心距离 / AU", fmt_num(quality.get("snr_range_au"), 6)),
            ("预测信噪比", f'{fmt_num(quality.get("snr_db"), 2)} dB'),
            ("信噪比门限", f'{fmt_num(quality.get("min_snr_db"), 1)} dB'),
            ("整机功率假设", f'{fmt_num(cost.get("power_kw"), 1)} kW'),
            ("预计电费（合成）", fmt_num(cost.get("money"), 2)),
            ("G 维度", fmt_text(proposal.get("g_dim"))),
        ))
        + '<details class="op-details"><summary>计算假设与来源</summary>'
        + rules([*assumptions, *evidence])
        + (f'<p class="op-note">缺失参数：{esc("、".join(str(item) for item in missing))}</p>' if missing else "")
        + '</details></section>'
    )


def _source_note(ctx: Mapping[str, Any]) -> str:
    if "proposal_library_sources" in ctx:
        return (f'<details class="op-details"><summary>来源快照</summary><p>{esc(ctx["proposal_library_model"])}</p>'
                + source_records(ctx["proposal_library_sources"], ctx["workspace"]["id"]) + '</details>')
    refs = mapping_value(ctx.get("proposal_source_refs"))
    if not refs:
        return ""
    fetched = refs.get("sbdb_fetched_at") or refs.get("cad_fetched_at")
    sha = str(refs.get("sbdb_sha256") or refs.get("cad_sha256") or "")[:12]
    links = []
    if refs.get("cad_url"):
        links.append(f'<a href="{esc(refs["cad_url"])}">CAD 响应</a>')
    if refs.get("sbdb_url"):
        links.append(f'<a href="{esc(refs["sbdb_url"])}">SBDB 响应</a>')
    detail = f"抓取 {fmt_utc(fetched)} UTC"
    if sha:
        detail += f" · sha256 {esc(sha)}…"
    if links:
        detail += " · " + " / ".join(links)
    return ('<p class="op-note">来源数据：JPL CAD/SBDB；本站计算：窗口、G/U、成本。</p>'
            f'<p class="op-note">{detail}</p>')


_EXPLANATION_TITLES = (
    ("summary", "结论"),
    ("fills", "需要补充的信息"),
    ("uncertainties", "不确定性与边界"),
    ("tradeoffs", "方案权衡"),
    ("boundary", "适用边界"),
)


def _explanation_content(output: Mapping[str, Any], *, in_panel: bool) -> str:
    summary = f'<h3>结论</h3><p>{esc(output.get("summary") or "—")}</p>'
    remaining = "".join(
        f'<h3>{esc(title)}</h3><p>{esc(output.get(key) or "—")}</p>'
        for key, title in _EXPLANATION_TITLES[1:]
    )
    if not in_panel:
        return summary + remaining
    if not any(output.get(key) for key, _ in _EXPLANATION_TITLES[1:]):
        return summary
    return summary + f'<details class="op-details"><summary>展开其余解释</summary>{remaining}</details>'


def _explanation_meta(record: Mapping[str, Any]) -> str:
    created = fmt_utc(record.get("created_at"), "%Y-%m-%d %H:%M")
    latency = record.get("latency_ms")
    parts = [f"模型 {record.get('model') or '未记录'}",
             f"耗时 {latency} ms" if latency is not None else "耗时未记录"]
    if created != "—":
        parts.append(f"{created} UTC")
    return f'<p class="op-note">{esc(" · ".join(parts))}</p>'


def _explanation_failure(attempt: Mapping[str, Any]) -> str:
    created = fmt_utc(attempt.get("created_at"), "%Y-%m-%d %H:%M")
    suffix = f"{created} UTC" if created != "—" else "时间未记录"
    return (f'<p class="op-note">本次生成失败：{esc(attempt.get("error") or "原因未记录")}'
            f'（{esc(suffix)}）</p>')


def _explanation_form(ctx: Mapping[str, Any], workspace: str, label: str, *,
                      regenerate: bool = False) -> str:
    proposal = mapping_value(ctx.get("proposal"))
    fields = {"workspace": workspace, "proposal_id": proposal.get("id"), **proposal_return_fields(ctx)}
    if regenerate:
        fields["regenerate"] = "1"
    return form(
        "/actions/explain_proposal",
        csrf_field(ctx.get("csrf") or "") + hidden_fields(fields)
        + button(label, variant="secondary", size="sm"),
    )


def _target_refresh_link(ctx: Mapping[str, Any], workspace: str) -> str:
    proposal = mapping_value(ctx.get("proposal"))
    if proposal.get("catalog_version_id"):
        return (f'<a class="btn btn--secondary btn--sm" href="{page_url(workspace, "catalog")}">'
                '前往年度目录重新生成</a>')
    event_id = ctx.get("proposal_target_event_id")
    extra = {"event": event_id} if event_id else {}
    return (f'<a class="btn btn--secondary btn--sm" href="{page_url(workspace, "events", **extra)}">'
            '前往巡天事件重新生成</a>')


def _target_refresh_note(ctx: Mapping[str, Any], workspace: str) -> str:
    stored = ctx.get("proposal_target_stored")
    current = ctx.get("proposal_target_current")
    if ctx.get("proposal_target_state") == "stale" and stored and current:
        text = f"该方案按目标轨道 {stored} 计算，目标档案已更新到 {current}。请重新生成方案后再解释。"
    else:
        text = "该方案未记录计算时的目标轨道版本。请重新生成方案后再解释。"
    return f'<p class="op-note">{esc(text)}</p>' + _target_refresh_link(ctx, workspace)


def _observation_reading(proposal: Mapping[str, Any], name: str) -> str:
    """只解读保存的预测值，不用四舍五入后的读数重新判定质量。"""
    quality = mapping_value(proposal.get("quality"))
    snr, threshold = quality.get("snr_db"), quality.get("min_snr_db")
    duration, setup = proposal.get("duration_s"), proposal.get("setup_seconds")
    sentences = []
    if duration is not None and setup is not None:
        sentences.append(f"积分 {duration / 60:g} 分钟，加上准备共占机 {(duration + setup) / 60:g} 分钟。")
    if snr is None:
        missing = "、".join(str(reason) for reason in sequence_value(quality.get("missing"))) or "资料不足"
        sentences.append(f"{missing}，暂时无法估算信噪比。")
    else:
        reading = f"预测信噪比为 {snr:.2f} dB"
        delta = None
        if threshold is not None:
            delta = round(snr - threshold, 2)
            if delta == 0:
                reading += f"，与 {threshold:g} dB 门限接近"
            else:
                direction = "高" if delta > 0 else "低"
                reading += f"，比本站 {threshold:g} dB 门限{direction} {abs(delta):.2f} dB"
        sentences.append(reading + "。")
        if delta is not None and delta > 0:
            sentences.append(f"若实际信噪比较预测值下降超过 {delta:.2f} dB，这次观测就会低于门限。")
        elif delta is not None and delta < 0:
            sentences.append("可比较更长的积分时间，或另选目标距离本站更近的时段。")
        sentences.append("估算假定积分期间信号相位对齐。")
    if mapping_value(proposal.get("components")).get("reference_prior"):
        sentences.append("各方案按相同的初始轨道误差比较，目标实际的定轨精度仍需单独评估。")
    return f'<p>观测 {esc(name)}，{esc("".join(sentences))}</p>'


def _explanation(ctx: Mapping[str, Any], workspace: str, *, in_panel: bool = False) -> str:
    head = '<section class="op-sheet"><div class="op-section-head"><h2>科学解释</h2></div>'
    stale = ctx.get("proposal_target_state") in {"stale", "unknown"}
    if not stale:
        proposal = mapping_value(ctx.get("proposal"))
        name = target_label(mapping_value(ctx.get("proposal_target")).get("name"), proposal.get("target_id"))
        head += _observation_reading(proposal, name)
    error = ctx.get("explanation_error")
    if error:
        return head + f'<p class="op-note">{esc(error)}</p>' + "</section>"
    if not ctx.get("explanation_configured"):
        if stale:
            head += _target_refresh_note(ctx, workspace)
        return head + ('<details class="op-details"><summary>解读依据</summary>'
                       '<p>使用方案保存的设备占用、预测信噪比和门限。当前未配置模型服务。</p></details></section>')
    head += '<p class="op-note">补充说明由模型生成 · 不参与计算与排序</p>'
    record = mapping_value(ctx.get("explanation"))
    attempt = mapping_value(ctx.get("explanation_attempt"))
    history = mapping_value(ctx.get("explanation_history"))
    if record:
        body = _explanation_content(mapping_value(record.get("output_json")), in_panel=in_panel)
        if attempt.get("status") == "failed":
            body += _explanation_failure(attempt)
        body += _explanation_meta(record)
        if stale:
            body += ('<p class="op-note">目标档案已更新，该解释基于旧档案；请重新生成方案。</p>'
                     + _target_refresh_link(ctx, workspace))
        else:
            body += _explanation_form(ctx, workspace, "重新生成", regenerate=True)
    elif history:
        body = '<p class="op-note">以下解释基于旧的事实、提示词或模型服务。</p>'
        body += _explanation_content(mapping_value(history.get("output_json")), in_panel=in_panel)
        body += _explanation_meta(history)
        if attempt.get("status") == "failed":
            body += _explanation_failure(attempt)
        if stale:
            body += ('<p class="op-note">目标档案已更新，请重新生成方案后再解释。</p>'
                     + _target_refresh_link(ctx, workspace))
        else:
            body += _explanation_form(ctx, workspace, "重试" if attempt.get("status") == "failed" else "生成当前解释")
    elif stale:
        body = _target_refresh_note(ctx, workspace)
    elif attempt.get("status") == "failed":
        body = _explanation_failure(attempt)
        body += _explanation_form(ctx, workspace, "重试")
    else:
        body = '<p class="op-note">尚未生成解释。</p>'
        body += _explanation_form(ctx, workspace, "生成科学解释")
    return head + body + "</section>"


def _decision(ctx: Mapping[str, Any], proposal: Mapping[str, Any], workspace: str) -> str:
    scheduled = bool(ctx.get("proposal_scheduled"))
    status = proposal.get("status")
    outdated = status in {SUPERSEDED, PROFILE_CHANGED, RESCHEDULED, WITHDRAWN}
    time_error = ctx.get("proposal_time_error")
    planning_error = ctx.get("proposal_planning_error")
    schedule_state, schedule_reason = ctx.get("proposal_schedule_status", ("", ""))
    if scheduled:
        help_text = "该方案已在当前日程中。"
    elif status == SUPERSEDED:
        help_text = "该方案已被轨道更新替代。请前往新目标中心选取最新方案。"
    elif status == PROFILE_CHANGED:
        help_text = "设备参数已更新，该方案保留作历史参考。请使用当前配置重新规划。"
    elif status == RESCHEDULED:
        help_text = "日程已变更，该候选已被新时段候选替代，请重新规划。"
    elif status == WITHDRAWN:
        help_text = "新日程已占满该候选的观测窗口，该候选不能继续提交。"
    elif planning_error:
        help_text = planning_error
    elif time_error:
        help_text = time_error
    elif schedule_state == "blocked":
        help_text = schedule_reason + "已拒绝该时段，请为同一目标另选空档。"
    elif schedule_state == "adjustment":
        help_text = schedule_reason + "仅在确认发布后，才会移除预览中列出的未锁定观测。"
    elif not ctx.get("proposal_schedule"):
        help_text = "当前日程为空。生成预览后，可确认发布首版日程。"
    else:
        help_text = "先查看将新增、移除的任务及资源冲突，再决定是否发布。"
    preview_form = form(
        "/actions/preview", csrf_field(ctx.get("csrf") or "")
        + hidden_fields({"workspace": workspace, "proposal_id": proposal.get("id"), **proposal_return_fields(ctx)})
        + button("生成日程变更预览", disabled=scheduled or outdated or bool(planning_error or time_error)
                 or schedule_state == "blocked"),
    )
    cost = mapping_value(proposal.get("cost"))
    return (
        '<aside class="op-decision"><h2>加入设备日程</h2>'
        '<dl class="op-decision-cost"><dt>预计设备能耗</dt>'
        f'<dd>{fmt_num(cost.get("energy_kwh"), 3)} <small>kWh</small></dd>'
        f'<dt class="op-publish-deadline">发布截止（UTC）</dt><dd>{fmt_utc(ctx.get("proposal_setup_start"), None)}</dd></dl>'
        f'<div class="op-decision-action">{preview_form}<p>{esc(help_text)}</p></div>'
        '</aside>'
    )


def render(ctx: Mapping[str, Any], *, in_panel: bool = False) -> str:
    workspace = ctx["workspace"]["id"]
    proposal = mapping_value(ctx.get("proposal"))
    if not proposal:
        action = (
            f'<a class="btn btn--primary" href="{page_url(workspace, "catalog")}">浏览年度目录</a> '
            f'<a class="btn btn--secondary" href="{page_url(workspace, "events")}">查看巡天事件</a>'
        )
        return page_head(kicker="", title="观测方案") + empty_state(
            "选择一个观测方案", "从年度目录或巡天事件中选择目标，查看其窗口、收益与设备成本。", action=action,
        )
    target = mapping_value(ctx.get("proposal_target"))
    labels = ctx.get("labels")
    method = label_of(labels, "mode", proposal.get("method")) or "观测方式未知"
    name = target_label(target.get("name"), proposal.get("target_id"))
    title = page_head(kicker="", title=name, lede=f"{method} · 观测方案")
    analysis = (_gain(proposal) + _quality(proposal, ctx.get("proposal_quality_distance_au"))
                + _source_note(ctx))
    explanation = _explanation(ctx, workspace)
    setup, end = ctx.get("proposal_setup_start"), proposal.get("end_utc")
    agenda = (proposal_agenda(ctx.get("proposal_agenda", ()), bool(ctx.get("proposal_schedule")), proposal["id"],
                              parse_iso_utc(setup), parse_iso_utc(end)) if setup and end else "")
    if in_panel:
        return (
            '<div class="ops op-proposal planning-proposal">'
            f'<p class="op-note">{esc(method)}</p>' + _window(ctx, proposal, target)
            + agenda + _explanation(ctx, workspace, in_panel=True)
            + '<details class="op-details planning-analysis"><summary>质量、收益与成本依据</summary>'
            + analysis + '</details>' + _decision(ctx, proposal, workspace) + '</div>'
        )
    ranking = status_badge(proposal.get("ranking_mode") or "", kind="ranking", labels=labels)
    ability = ('<section class="op-sheet"><div class="op-section-head"><h2>能力适配</h2></div>'
               + field_list((("给定条件下能否观测", status_badge(proposal.get("feasibility_status") or "", labels=labels)),),
                            columns=1)
               + '</section>')
    return (
        '<div class="ops op-proposal">' + _origin(ctx, proposal, workspace)
        + f'<div class="op-decision-head">{title}<div class="op-tags">{ranking}</div></div>'
        + '<div class="op-decision-grid"><div class="op-analysis">'
        + _window(ctx, proposal, target) + agenda + ability + analysis + explanation
        + '</div>' + _decision(ctx, proposal, workspace) + '</div></div>'
    )

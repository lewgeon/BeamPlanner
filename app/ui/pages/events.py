"""新目标收件箱与所选事件的设备适配方案。"""

from __future__ import annotations

from typing import Any, Mapping, Sequence

from beamplanner_status import ACTIVE, PROFILE_CHANGED, RESCHEDULED, SUPERSEDED, WITHDRAWN
from ..components import (
    button, csrf_field, empty_state, form, hidden_fields, page_head, status_badge, table,
)
from ..format import esc, fmt_num, fmt_text, fmt_utc, fmt_utc_interval, label_of, mapping_value, record_list, target_label
from ..nav import page_url

_INJECTIONS = (
    ("evt-2027-tc3-live", "已知协方差新目标"),
    ("evt-2027-qb2-short-arc", "短弧未知收益"),
    ("evt-2027-qb2-update", "轨道更新"),
    ("evt-2027-xx9-pending", "几何信息不足"),
)

_EVENT_TYPES = {"new_discovery": "新发现", "orbit_update": "轨道更新"}


def _target_name(event: Mapping[str, Any]) -> str:
    target = mapping_value(mapping_value(event.get("payload")).get("target"))
    return target_label(target.get("name"), event.get("target_id"))


def _event_type(event: Mapping[str, Any]) -> str:
    key = str(event.get("event_type") or "")
    return _EVENT_TYPES.get(key, key or "事件")


def _message_list(events: Sequence[Mapping[str, Any]], selected_id: str, workspace: str) -> str:
    rows = []
    for item in events:
        current = ' aria-current="true"' if item.get("id") == selected_id else ""
        href = page_url(workspace, "events", event=item.get("id"))
        rows.append(
            f'<a class="op-message" data-event="{esc(item.get("id"))}" href="{href}#sec-selected"{current}>'
            f'<span class="op-message-line"><strong>{esc(_target_name(item))}</strong>'
            f'<small>{fmt_utc(item.get("fetched_at"), "%m-%d")}</small></span>'
            f'<span class="op-message-line"><span>{esc(_event_type(item))}</span>'
            f'<span>v{fmt_text(item.get("event_version"))}</span></span></a>'
        )
    content = "".join(rows) or empty_state("暂无巡天事件", "载入合成事件后，可在此查看目标响应。")
    return (
        '<section class="op-mailbox" id="sec-events">'
        f'<h2 class="op-small-head">事件列表 <small>{len(events)}</small></h2>'
        f'<nav aria-label="巡天事件">{content}</nav></section>'
    )


def _proposal_table(proposals: Sequence[Mapping[str, Any]], workspace: str, event_id: str,
                    event_rank: str | None, labels: Any) -> str:
    rows = []
    for item in proposals:
        href = page_url(workspace, "proposal", proposal=item.get("id"), from_tab="events", from_event=event_id)
        past_status = {SUPERSEDED: "轨道已更新", PROFILE_CHANGED: "设备参数已更新",
                      RESCHEDULED: "日程已变更", WITHDRAWN: "窗口已占满"}.get(item.get("status"))
        state = f'<small>{past_status}</small>' if past_status else ""
        if item.get("ranking_mode") and item["ranking_mode"] != event_rank:
            state += f'<small>{esc(label_of(labels, "ranking", item["ranking_mode"]))}</small>'
        start = fmt_utc(item.get("start_utc"))
        cost = mapping_value(item.get("cost"))
        snr = mapping_value(item.get("quality")).get("snr_db")
        utility = item.get("u_value")
        utility_text = "U 不可用" if utility is None else fmt_num(utility, 3)
        rows.append(
            '<tr><td><a class="op-option" '
            f'href="{href}">{fmt_text(item.get("duration_s"))} s <span aria-hidden="true">↗</span></a>'
            f'<small>{start} UTC</small>{state}</td>'
            f'<td>{fmt_num(snr, 2)}</td><td>{fmt_num(item.get("g_nats"), 3)}</td><td>{utility_text}</td>'
            f'<td>{fmt_num(cost.get("energy_kwh"), 2)}</td></tr>'
        )
    if not rows:
        return empty_state("暂无可执行方案", "待站址可见窗口和目标参数齐备后重新评估。")
    result = table(
        (("积分时长", "left"), ("预测信噪比 / dB", "right"), ("G / nats", "right"),
         ("效用 U", "right"), ("能耗 / kWh", "right")),
        "".join(rows), caption="候选方案的积分时长、预测信噪比、信息增益、效用和能耗",
    )
    if any(item.get("g_nats") is None for item in proposals):
        result += '<p class="op-note">G 缺少计算依据时显示「—」。</p>'
    return result


def _station_assessment(event: Mapping[str, Any], payload: Mapping[str, Any], has_candidates: bool,
                        labels: Any) -> str:
    note = payload.get("assessment_note")
    profile_version = payload.get("profile_version")
    if event.get("status") == SUPERSEDED:
        state = "历史评估" if profile_version else "未评估"
    elif has_candidates:
        state = "已生成候选方案"
    elif note:
        state = "未生成候选方案"
    else:
        state = "暂无评估记录"
    feasibility = status_badge(event.get("feasibility_status") or "", labels=labels) if profile_version or has_candidates else ""
    geometry = mapping_value(payload.get("assessment_window"))
    window = ""
    if geometry:
        interval = fmt_utc_interval(geometry["start_utc"], geometry["end_utc"])
        window = ('<dl class="op-event-meta">'
                  f'<div class="op-event-wide"><dt>本站窗口（UTC）</dt><dd>{interval}</dd></div>'
                  f'<div><dt>最大仰角</dt><dd>{fmt_num(geometry["max_elevation_deg"], 1)}°</dd></div>'
                  f'<div><dt>最近距离</dt><dd>{fmt_num(geometry["min_range_au"], 3)} AU</dd></div></dl>')
    return (
        '<section class="op-event-section" aria-labelledby="event-assessment"><h3 id="event-assessment">本站评估</h3>'
        f'<div class="op-event-outcome"><strong>{state}</strong>'
        + feasibility
        + (f'<span class="op-note">设备配置 {fmt_text(profile_version)}</span>' if profile_version else "")
        + '</div>'
        + window
        + (f'<p class="op-note">{esc(note)}</p>' if note else "")
        + '</section>'
    )


def render_inspector(ctx: Mapping[str, Any]) -> str:
    selected = mapping_value(ctx.get("selected_event"))
    workspace = ctx["workspace"]["id"]
    if not selected:
        return '<section class="op-inspector" id="sec-selected">' + empty_state(
            "尚未选择事件", "事件到达后会显示对应目标的观测方案。"
        ) + '</section>'
    event_id = selected.get("id")
    proposals = record_list(mapping_value(ctx.get("event_proposals")).get(event_id))
    candidates = [p for p in proposals if p.get("status", ACTIVE) == ACTIVE]
    archived = [p for p in proposals if p.get("status", ACTIVE) != ACTIVE]
    labels = ctx.get("labels")
    event_rank = selected.get("ranking_mode")
    rank = label_of(labels, "ranking", event_rank)
    payload = mapping_value(selected.get("payload"))
    target = mapping_value(payload.get("target"))
    source_refs = mapping_value(payload.get("source_refs"))
    synthetic = bool(target.get("is_synthetic")) or payload.get("data_nature") == "simulation"
    meta = [
        ("发现时间（UTC）", fmt_utc(payload.get("discovered_at"))),
        ("获取时间（UTC）", fmt_utc(selected.get("fetched_at"))),
        ("数据源", fmt_text(payload.get("source"))),
        ("事件版本", "v" + fmt_text(selected.get("event_version"))),
        ("轨道版本", fmt_text(target.get("orbit_version"))),
        ("排序依据", fmt_text(rank)),
    ]
    if source_refs:
        meta.extend([
            ("来源抓取（UTC）", fmt_utc(source_refs.get("sbdb_fetched_at") or source_refs.get("cad_fetched_at")
                                       or selected.get("fetched_at"))),
            ("来源 sha256", f'{(source_refs.get("sbdb_sha256") or source_refs.get("cad_sha256") or "")[:12]}…'),
        ])
    metadata = "".join(f"<div><dt>{name}</dt><dd>{value}</dd></div>" for name, value in meta)
    source_html = ""
    if source_refs:
        links = []
        if source_refs.get("cad_url"):
            links.append(f'<a href="{esc(source_refs["cad_url"])}">CAD</a>')
        if source_refs.get("sbdb_url"):
            links.append(f'<a href="{esc(source_refs["sbdb_url"])}">SBDB</a>')
        source_html = ('<p class="op-note">来源数据：JPL CAD/SBDB；本站窗口、G/U、成本为本地计算。</p>'
                       + (f'<p class="op-note">{" / ".join(links)}</p>' if links else ""))
    archive_html = ""
    if archived:
        archive_html = (
            f'<details class="op-details"><summary>历史方案 · {len(archived)}</summary>'
            + _proposal_table(archived, workspace, event_id, event_rank, labels) + '</details>'
        )
    reconcile = ""
    if payload.get("source") == "jpl_cad+sbdb":
        reconcile = form(
            "/actions/reconcile_event_proposals",
            csrf_field(ctx.get("csrf") or "")
            + hidden_fields({"workspace": workspace, "event": event_id})
            + button("按最新日程重算候选", variant="secondary", size="sm"),
            cls="op-actions",
        )
    return (
        '<section class="op-inspector" id="sec-selected" aria-labelledby="selected-title">'
        f'<p class="op-type">{esc(_event_type(selected))}{" · 合成数据" if synthetic else ""}</p>'
        f'<div class="op-inspector-title"><h2 id="selected-title">{esc(_target_name(selected))}</h2></div>'
        f'<dl class="op-event-meta">{metadata}</dl>'
        + source_html
        + _station_assessment(selected, payload, bool(candidates), labels)
        + reconcile
        + f'<h3>候选观测方案 <small>{len(candidates)}</small></h3>'
        + _proposal_table(candidates, workspace, event_id, event_rank, labels)
        + archive_html
        + '<details class="op-details"><summary>事件记录</summary><dl class="op-record">'
        f'<div><dt>事件标识</dt><dd>{fmt_text(event_id)}</dd></div>'

        f'<div><dt>发布时间（UTC）</dt><dd>{fmt_utc(selected.get("published_at"))}</dd></div>'
        f'<div><dt>增益状态</dt><dd>{fmt_text(selected.get("g_status"))}</dd></div>'
        '</dl></details></section>'
    )


def _notifications(items: Sequence[Mapping[str, Any]], workspace: str) -> str:
    rows = []
    for item in reversed(items):
        title = fmt_text(item.get("title"))
        if item.get("event_id"):
            href = page_url(workspace, "events", event=item["event_id"])
            title = f'<a href="{href}#sec-selected">{title}</a>'
        rows.append(
            f'<li class="notification-item"><strong class="notification-item__title">{title}</strong>'
            f'<span class="notification-item__meta">{fmt_utc(item.get("created_at"))} UTC</span>'
            f'<p class="notification-item__body">{fmt_text(item.get("body"))}</p></li>'
        )
    if not rows:
        rows.append('<li class="notification-item empty-state">暂无站内通知</li>')
    return '<ul class="notification-list" id="notification-list" aria-live="polite">' + "".join(rows) + "</ul>"


def render_inbox(ctx: Mapping[str, Any]) -> str:
    events = record_list(ctx.get("events"))
    selected = mapping_value(ctx.get("selected_event"))
    workspace = ctx["workspace"]["id"]
    return (
        f'<div class="op-inbox" id="event-inbox" data-event="{esc(selected.get("id"))}" '
        f'data-events-return="{page_url(workspace, "events", event=selected.get("id"))}">'
        + _message_list(events, selected.get("id") or "", workspace)
        + render_inspector(ctx) + '</div>'
    )


def render(ctx: Mapping[str, Any]) -> str:
    workspace = ctx["workspace"]["id"]
    enable = button(
        "开启桌面通知", variant="secondary", size="sm", type_="button", attrs='id="enable-notifications"',
    )
    head = page_head(
        kicker="", title="新目标中心", lede="查看巡天事件，评估新发现与轨道更新对本站观测计划的影响。",
        actions=enable,
    )
    inject = "".join(
        form(
            "/actions/inject_event", csrf_field(ctx.get("csrf") or "")
            + hidden_fields({"workspace": workspace, "event_key": key})
            + button(label, variant="secondary", size="sm"),
        )
        for key, label in _INJECTIONS
    )
    read_form = form(
        "/actions/read_notifications", csrf_field(ctx.get("csrf") or "")
        + hidden_fields({"workspace": workspace})
        + f'<input type="hidden" name="until_id" id="read-through" value="{esc(ctx.get("notification_cursor") or 0)}">'
        + button("全部标为已读", variant="secondary", size="sm", attrs='id="mark-read"', disabled=not ctx.get("unread")),
    )
    return (
        head + '<div class="ops op-response">' + render_inbox(ctx)
        + '<section class="op-feed" id="sec-notifications"><div class="op-section-head">'
        '<h2>站内通知</h2><div class="op-notification-tools"><span id="poll-status" class="op-poll-status">每 30 秒同步</span>'
        + read_form + '</div></div>'
        + _notifications(record_list(ctx.get("notifications")), workspace)
        + '</section><details class="op-demo"><summary>演示事件</summary>'
        '<p>载入一条合成巡天记录，查看该事件在当前设备下的候选方案。</p>'
        f'<div class="op-demo-actions">{inject}</div></details></div>'
    )

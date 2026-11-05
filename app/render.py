from __future__ import annotations

import html
import json
from datetime import datetime, timedelta
from typing import Any

from beamplanner.models import (
    FEASIBILITY_LABELS,
    MODE_LABELS,
    RANKING_LABELS,
)
from beamplanner.utils import parse_iso

RANK_CLASS = {
    "utility": "approved",
    "feasibility_urgency": "pending",
    "information_needed": "info",
}

TAB_LABELS = [
    ("equipment", "设备能力"),
    ("catalog", "年度机会目录"),
    ("events", "新目标中心"),
    ("proposal", "方案详情"),
    ("schedule", "设备日程工作区"),
]


def esc(value: Any) -> str:
    return html.escape("" if value is None else str(value), quote=True)


def fmt_dt(value: str | None) -> str:
    if not value:
        return "—"
    try:
        parsed = parse_iso(value)
    except (ValueError, TypeError):
        return esc(value)
    return parsed.strftime("%m-%d %H:%M")


def fmt_num(value: Any, digits: int = 3) -> str:
    if value is None:
        return "—"
    try:
        return f"{float(value):.{digits}f}"
    except (TypeError, ValueError):
        return esc(value)


def status_badge(value: str, kind: str = "default") -> str:
    label = FEASIBILITY_LABELS.get(value, value)
    if kind == "ranking":
        label = RANKING_LABELS.get(value, value)
        css = RANK_CLASS.get(value, "plain")
    else:
        css = {
            "qualified": "approved",
            "nominal": "info",
            "unknown": "expired",
            "insufficient": "rejected",
            "pass": "approved",
            "published": "approved",
            "blocked": "rejected",
            "ready": "pending",
            "rejected": "rejected",
            "confirmed": "approved",
            "active": "approved",
            "duplicate": "expired",
            "inserted": "approved",
        }.get(value, "plain")
    return f'<span class="badge {css}">{esc(label)}</span>'


def _csrf(token: str) -> str:
    return f'<input type="hidden" name="csrf" value="{esc(token)}">'


def _hidden(values: dict[str, Any]) -> str:
    return "".join(
        f'<input type="hidden" name="{esc(key)}" value="{esc(value)}">'
        for key, value in values.items()
    )


def _shell(ctx: dict[str, Any], body: str) -> str:
    stats = ctx["stats"]
    ws = ctx["workspace"]
    tabs = "".join(
        f'<a class="tab {"active" if ctx["tab"] == key else ""}" '
        f'href="/?workspace={esc(ws["id"])}&tab={key}">{label}</a>'
        for key, label in TAB_LABELS
    )
    workspace_options = "".join(
        f'<option value="{esc(item["id"])}" {"selected" if item["id"] == ws["id"] else ""}>'
        f'{esc(item["name"])} · {esc(item["role"])}</option>'
        for item in ctx["workspaces"]
    )
    flash = ""
    if ctx.get("msg"):
        flash = f'<div class="flash {esc(ctx.get("msg_level", "info"))}">{esc(ctx["msg"])}</div>'
    cloud = "PostgreSQL/Redis 已配置" if ctx["cloud_configured"] else "本地 SQLite"
    return f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>beamplanner · 雷达观测规划与目标响应</title>
<link rel="stylesheet" href="/static/style.css">
</head>
<body data-workspace="{esc(ws["id"])}" data-notification-cursor="{esc(ctx["notification_cursor"])}">
<header class="hero">
  <div>
    <p class="eyebrow">BEAMPLANNER · GROUND-BASED PLANETARY RADAR</p>
    <h1>beamplanner</h1>
    <p class="subtitle">未来一年观测机会目录 + 新目标响应 + 用户确认后的设备日程更新</p>
    <div class="chips">
      <span class="chip warn">合成设备工作区</span>
      <span class="chip">仿真环境：{esc(ctx["settings"].environment)}</span>
      <span class="chip">{esc(cloud)}</span>
      <span class="chip">{esc("AI 已配置" if ctx["llm_enabled"] else "AI 未配置，仅规则解释")}</span>
    </div>
  </div>
  <div class="stats">
    <div><strong>{stats["catalogs"]}</strong><span>目录版本</span></div>
    <div><strong>{stats["events"]}</strong><span>目标事件</span></div>
    <div><strong>{stats["proposals"]}</strong><span>方案</span></div>
    <div><strong>{stats["schedules"]}</strong><span>日程版本</span></div>
    <div><strong id="unread-count">{stats["unread"]}</strong><span>未读通知</span></div>
  </div>
</header>
<div class="topbar">
  <form method="get" class="workspace-switch">
    <input type="hidden" name="tab" value="{esc(ctx["tab"])}">
    <label>工作区 <select name="workspace">{workspace_options}</select></label>
    <button class="btn small">切换</button>
  </form>
  <nav class="tabs">{tabs}</nav>
</div>
<main>
{flash}
{body}
</main>
<footer class="footer">
  <span>beamplanner v0.2 · release {esc(ctx["settings"].release_id)}</span>
  <span>当前为合成工作区；年度目录仅为生成时已知目标，不代表设备空闲或获准使用。</span>
</footer>
</body>
<script src="/static/app.js"></script>
</html>"""


def _catalog_badge(catalog: dict[str, Any] | None) -> str:
    if not catalog:
        return '<span class="badge expired">尚未生成</span>'
    coverage = catalog.get("coverage", {})
    return (
        f'<span class="badge approved">{esc(catalog["id"])}</span> '
        f'<span class="muted">{esc(coverage.get("data_nature", ""))}</span>'
    )


def render_equipment(ctx: dict[str, Any]) -> str:
    profile = ctx["profile"] or {}
    station = profile.get("station", {})
    radar = profile.get("radar", {})
    constraints = profile.get("constraints", {})
    policy = profile.get("policy", {})
    return f"""<section class="section">
<div class="section-head">
  <div><p class="kicker">OBJECT 1</p><h2>设备能力与配置</h2>
  <p class="muted">演示使用合成设备配置。</p></div>
  <div class="chips">{_catalog_badge(ctx["catalog"])}</div>
</div>
<div class="layout">
<div class="main-col">
<section class="panel">
<h3>配置摘要</h3>
<dl class="fields">
  <div><dt>配置 ID / 版本</dt><dd>{esc(profile.get("id"))} / {esc(profile.get("version"))}</dd></div>
  <div><dt>名称</dt><dd>{esc(profile.get("name"))}</dd></div>
  <div><dt>来源性质</dt><dd>{esc(profile.get("provenance"))}</dd></div>
  <div><dt>数据性质</dt><dd>{esc(profile.get("data_nature"))}</dd></div>
</dl>
</section>
<section class="panel">
<h3>站址与几何</h3>
<dl class="fields">
  <div><dt>纬度</dt><dd>{esc(station.get("latitude_deg"))}°</dd></div>
  <div><dt>经度</dt><dd>{esc(station.get("longitude_deg"))}°</dd></div>
  <div><dt>海拔</dt><dd>{esc(station.get("altitude_m"))} m</dd></div>
  <div><dt>最低仰角</dt><dd>{esc(station.get("min_elevation_deg"))}°</dd></div>
  <div><dt>名义距离上限</dt><dd>{esc(station.get("max_range_au"))} AU</dd></div>
  <div><dt>参考</dt><dd>{esc(station.get("reference"))}</dd></div>
</dl>
</section>
<section class="panel">
<h3>雷达与模式</h3>
<dl class="fields">
  <div><dt>频率</dt><dd>{fmt_num((radar.get("frequency_hz") or 0) / 1e9, 3)} GHz</dd></div>
  <div><dt>发射功率</dt><dd>{fmt_num((radar.get("tx_power_w") or 0) / 1000, 0)} kW</dd></div>
  <div><dt>收发增益</dt><dd>{esc(radar.get("tx_gain_db"))} / {esc(radar.get("rx_gain_db"))} dB</dd></div>
  <div><dt>系统噪声</dt><dd>{esc(radar.get("system_temperature_k"))} K</dd></div>
  <div><dt>带宽 / 门限</dt><dd>{fmt_num((radar.get("bandwidth_hz") or 0) / 1e6, 1)} MHz / {esc(radar.get("min_snr_db"))} dB</dd></div>
  <div><dt>整机用电假设</dt><dd>{esc(radar.get("site_power_kw"))} kW · {esc(radar.get("power_note"))}</dd></div>
  <div><dt>支持方式</dt><dd>{esc("、".join(constraints.get("supported_methods", [])))}</dd></div>
  <div><dt>不支持方式</dt><dd>{esc("、".join(constraints.get("unsupported_methods", [])))}</dd></div>
  <div><dt>准备 / 切换 / 连续上限</dt><dd>{esc(constraints.get("setup_seconds"))}s / {esc(constraints.get("switch_seconds"))}s / {esc(constraints.get("max_continuous_seconds"))}s</dd></div>
</dl>
</section>
</div>
<aside class="side-col">
<section class="panel">
<h3>演示策略</h3>
<p class="muted">权重展示的是团队策略，不是自然真理。合成演示只计时间成本；电费/能耗字段保留但不启用。</p>
<pre class="source">{esc(json.dumps({"weights": policy.get("weights"), "refs": {k: policy.get(k) for k in ("g_ref_nats", "t_ref_seconds", "e_ref_kwh", "c_ref_money")}}, ensure_ascii=False, indent=2))}</pre>
</section>
<section class="panel">
<h3>数据边界</h3>
<ul class="rules">
<li>当前设备、目标轨道和日程均为合成数据。</li>
<li>年度目录只含生成时已知目标，不预测尚未发现天体。</li>
<li>公开可见窗口不代表设备空闲或获准使用。</li>
<li>演示日程使用合成数据。</li>
</ul>
</section>
</aside>
</div>
</section>"""


def _proposal_rows(proposals: list[dict[str, Any]], ctx: dict[str, Any], limit: int = 30) -> str:
    rows = []
    for item in proposals[:limit]:
        rows.append(
            f'<tr><td><a href="/?workspace={esc(ctx["workspace"]["id"])}&tab=proposal&proposal={esc(item["id"])}">'
            f'{esc(item["target_id"])}</a></td>'
            f'<td>{fmt_dt(item["start_utc"])}–{fmt_dt(item["end_utc"])}</td>'
            f'<td>{esc(item["duration_s"])} s</td>'
            f'<td>{fmt_num(item.get("g_nats"), 4)}</td>'
            f'<td>{fmt_num(item.get("u_value"), 4)}</td>'
            f'<td>{status_badge(item["ranking_mode"], "ranking")}</td>'
            f'<td>{status_badge(item["feasibility_status"])}</td></tr>'
        )
    return "".join(rows) or '<tr><td colspan="7" class="empty">没有方案</td></tr>'


def render_catalog(ctx: dict[str, Any]) -> str:
    catalog = ctx["catalog"]
    previous = ctx["previous_catalog"]
    diff = ctx["catalog_diff"]
    coverage = catalog.get("coverage", {}) if catalog else {}
    utilities = [item for item in ctx["proposals"] if item["ranking_mode"] == "utility"]
    feasibility = [item for item in ctx["proposals"] if item["ranking_mode"] == "feasibility_urgency"]
    opportunities = catalog.get("opportunities", []) if catalog else []
    version_rows = "".join(
        f'<tr class="{"selected" if catalog and item["id"] == catalog["id"] else ""}">'
        f'<td><a href="/?workspace={esc(ctx["workspace"]["id"])}&tab=catalog&catalog={esc(item["id"])}">{esc(item["id"])}</a></td>'
        f'<td>{fmt_dt(item["generated_at"])}</td><td>{esc(item["n_visible"])}/{esc(item["target_count"])}</td>'
        f'<td>{esc(item["opportunity_count"])}</td><td>{esc(item["coverage"].get("elapsed_ms"))} ms</td></tr>'
        for item in ctx["catalogs"]
    ) or '<tr><td colspan="5" class="empty">尚未生成年度目录</td></tr>'
    diff_html = (
        f'<p class="muted">与上一版本比较：新增 {len(diff.get("added", []))}，移除 {len(diff.get("removed", []))}，'
        f'窗口/质量变化 {len(diff.get("changed", []))}。</p>'
        if previous
        else '<p class="muted">首次目录，无父版本。</p>'
    )
    return f"""<section class="section">
<div class="section-head">
  <div><p class="kicker">CORE FUNCTION 1</p><h2>未来一年观测机会目录</h2>
  <p class="muted">先对完整一年粗筛，再对候选窗口细化。目录是不可变 CatalogVersion；失败不替换已发布目录。</p></div>
  <form method="post" action="/actions/survey">{_csrf(ctx["csrf"])}{_hidden({"workspace": ctx["workspace"]["id"]})}<button class="btn">生成/刷新年度目录</button></form>
</div>
<div class="notice"><strong>目录性质：</strong>合成二体几何，粗筛步长 {esc(coverage.get("coarse_step_s", 3600))} 秒，细化 {esc(coverage.get("refine_step_s", 60))} 秒；不是 JPL 真实星历，也不是设备可测性结论。</div>
<div class="metrics wide">
  <div><span>目标</span><strong>{esc(catalog["target_count"]) if catalog else "—"}</strong></div>
  <div><span>可见目标</span><strong>{esc(catalog["n_visible"]) if catalog else "—"}</strong></div>
  <div><span>机会窗口</span><strong>{esc(catalog["opportunity_count"]) if catalog else "—"}</strong></div>
  <div><span>方案</span><strong>{esc(len(ctx["proposals"]))}</strong></div>
  <div><span>计算耗时</span><strong>{esc(coverage.get("elapsed_ms"))} ms</strong></div>
  <div><span>覆盖率</span><strong>{fmt_num(coverage.get("coverage_ratio"), 3)}</strong></div>
</div>
<div class="layout">
<div class="main-col">
<section class="panel">
<h3>收益量化轨方案（可按 U 比较）</h3>
<table class="table"><thead><tr><th>目标</th><th>窗口</th><th>时长</th><th>G/nats</th><th>U</th><th>轨道</th><th>可行性</th></tr></thead>
<tbody>{_proposal_rows(utilities, ctx, 20)}</tbody></table>
</section>
<section class="panel">
<h3>可行性—紧迫性轨方案（G 不可用，不提供定量收益）</h3>
<table class="table"><thead><tr><th>目标</th><th>窗口</th><th>时长</th><th>G/nats</th><th>U</th><th>轨道</th><th>可行性</th></tr></thead>
<tbody>{_proposal_rows(feasibility, ctx, 20)}</tbody></table>
</section>
<section class="panel">
<h3>机会窗口（前 20）</h3>
<table class="table"><thead><tr><th>目标</th><th>开始</th><th>结束</th><th>最小距离/AU</th><th>最大仰角</th><th>粗筛步长</th></tr></thead>
<tbody>
{"".join(f'<tr><td>{esc(item["target_name"])}</td><td>{fmt_dt(item["start_utc"])}</td><td>{fmt_dt(item["end_utc"])}</td><td>{fmt_num(item["min_range_au"], 4)}</td><td>{fmt_num(item["max_elevation_deg"], 1)}°</td><td>{esc(item["coarse_step_s"])}s</td></tr>' for item in opportunities[:20]) or '<tr><td colspan="6" class="empty">当前版本无机会窗口</td></tr>'}
</tbody></table>
</section>
</div>
<aside class="side-col">
<section class="panel">
<h3>目录版本</h3>
<table class="table compact"><thead><tr><th>ID</th><th>生成</th><th>可见/目标</th><th>窗口</th><th>耗时</th></tr></thead>
<tbody>{version_rows}</tbody></table>
</section>
<section class="panel">
<h3>版本差异</h3>
{diff_html}
<p class="muted">父版本：{esc(previous["id"]) if previous else "—"}</p>
</section>
<section class="panel">
<h3>覆盖与失败</h3>
<p class="muted">失败目标保留在同一分母，不把失败记成无窗口。本次失败 {len(coverage.get("failures", []))} 个。</p>
<details><summary>查看失败目标</summary>
<ul class="rules">
{"".join(f'<li>{esc(item["target_id"])}：{esc(item["reason"])}</li>' for item in coverage.get("failures", [])[:30]) or "<li>无</li>"}
</ul>
</details>
</section>
</aside>
</div>
</section>"""


def render_events(ctx: dict[str, Any]) -> str:
    events = ctx["events"]
    grouped = ctx["event_proposals"]
    event_rows = "".join(
        f'<tr><td><strong>{esc(item.get("target_id") or "—")}</strong><div class="muted">{esc(item["event_type"])} · v{esc(item["event_version"])}</div></td>'
        f'<td>{esc(item["fetched_at"])}</td>'
        f'<td>{status_badge(item["ranking_mode"], "ranking")}</td>'
        f'<td>{esc(item["g_status"])}</td><td>{status_badge(item["feasibility_status"])}</td>'
        f'<td><a href="/?workspace={esc(ctx["workspace"]["id"])}&tab=events&event={esc(item["id"])}">查看方案</a></td></tr>'
        for item in events
    ) or '<tr><td colspan="6" class="empty">尚无事件</td></tr>'
    notif_rows = "".join(
        f'<li><strong>{esc(item["title"])}</strong><span class="muted"> · {fmt_dt(item["created_at"])}</span><p>{esc(item["body"])}</p></li>'
        for item in ctx["notifications"]
    ) or '<li class="muted">当前没有新通知；页面每 30 秒自动轮询本平台。</li>'
    selected = ctx.get("selected_event")
    selected_proposals = grouped.get(selected["id"], []) if selected else []
    proposal_cards = "".join(
        f'<tr><td>{esc(item["target_id"])}</td><td>{esc(item["duration_s"])} s</td>'
        f'<td>{fmt_num(item.get("g_nats"), 4)}</td><td>{fmt_num(item.get("u_value"), 4)}</td>'
        f'<td>{status_badge(item["ranking_mode"], "ranking")}</td>'
        f'<td><a href="/?workspace={esc(ctx["workspace"]["id"])}&tab=proposal&proposal={esc(item["id"])}">打开</a></td></tr>'
        for item in selected_proposals
    ) or '<tr><td colspan="6" class="empty">该事件没有可执行方案，保留待补信息</td></tr>'
    inject_buttons = "".join(
        f'<form method="post" action="/actions/inject_event">{_csrf(ctx["csrf"])}{_hidden({"workspace": ctx["workspace"]["id"], "event_key": key})}'
        f'<button class="btn small {"" if key != "evt-2027-qb2-update" else "secondary"}">{label}</button></form>'
        for key, label in (
            ("evt-2027-tc3-live", "注入：已知协方差新目标"),
            ("evt-2027-qb2-short-arc", "注入：短弧未知收益"),
            ("evt-2027-qb2-update", "注入：轨道更新迁轨"),
            ("evt-2027-xx9-pending", "注入：待补信息"),
        )
    )
    return f"""<section class="section">
<div class="section-head">
  <div><p class="kicker">CORE FUNCTION 2</p><h2>新目标中心</h2>
  <p class="muted">事件到达触发设备适配与重评；G 可计算进入收益量化轨，G 不可用进入可行性—紧迫性轨，几何未知进入待补信息区。</p></div>
  <div class="chips"><span class="chip ok" id="poll-status">30 秒自动轮询</span></div>
</div>
<div class="layout">
<div class="main-col">
<section class="panel">
<h3>事件列表</h3>
<table class="table"><thead><tr><th>目标 / 类型</th><th>获取时间</th><th>轨道</th><th>G</th><th>可行性</th><th>操作</th></tr></thead>
<tbody>{event_rows}</tbody></table>
</section>
<section class="panel">
<h3>选中事件的方案</h3>
<p class="muted">{esc(selected["id"]) if selected else "点击事件列表中的“查看方案”。"}</p>
<table class="table"><thead><tr><th>目标</th><th>时长</th><th>G/nats</th><th>U</th><th>轨道</th><th>方案</th></tr></thead>
<tbody>{proposal_cards}</tbody></table>
</section>
</div>
<aside class="side-col">
<section class="panel">
<h3>站内通知（自动更新）</h3>
<button class="btn small secondary" id="enable-notifications">开启系统通知（需浏览器授权）</button>
<ul class="notification-list" id="notification-list">{notif_rows}</ul>
<p class="muted">系统 Notification 仅在 HTTPS、浏览器支持且用户授权时显示；拒绝权限仍有站内提示。</p>
</section>
<section class="panel">
<h3>测试事件输入</h3>
<p class="muted">以下按钮只注入带标签的合成夹具，不声称现场发现真实新小行星。</p>
<div class="actions">{inject_buttons}</div>
</section>
<section class="panel">
<h3>双轨规则</h3>
<ul class="rules">
<li>收益轨：G 有输入、单位、协方差且适用，按 U 比较。</li>
<li>降级轨：G 缺失/短弧非 Gaussian，但有窗口或名义几何，按截止/窗口排序。</li>
<li>待补信息：几何/关键参数不足，不伪造可执行方案。</li>
<li>未知收益不补 0，也不表示收益最高。</li>
</ul>
</section>
</aside>
</div>
</section>"""


def _component_table(proposal: dict[str, Any]) -> str:
    components = proposal.get("components", {})
    rows = "".join(
        f'<tr><td>{esc(key)}</td><td>{fmt_num(value, 4)}</td></tr>'
        for key, value in components.items()
        if isinstance(value, (int, float))
    )
    return rows or '<tr><td colspan="2" class="empty">G/U 不可用</td></tr>'


def render_proposal(ctx: dict[str, Any]) -> str:
    proposal = ctx["proposal"]
    if not proposal:
        return """<section class="section"><div class="section-head"><div><p class="kicker">PROPOSAL</p><h2>方案详情</h2><p class="muted">从年度目录或新目标中心选择一个方案。</p></div></div><p class="empty">尚未选择方案。</p></section>"""
    quality = proposal.get("quality", {})
    cost = proposal.get("cost", {})
    target = ctx["proposal_target"] or {}
    schedule = ctx["schedule"]
    return f"""<section class="section">
<div class="section-head">
  <div><p class="kicker">PROPOSAL DETAIL</p><h2>{esc(target.get("name", proposal["target_id"]))} · {esc(MODE_LABELS.get(proposal["method"], proposal["method"]))}</h2>
  <p class="muted">方案 #{esc(proposal["id"])} · 版本 {esc(proposal["version"])} · 截止 {fmt_dt(proposal.get("expires_at"))} UTC</p></div>
  <div class="chips">{status_badge(proposal["ranking_mode"], "ranking")}{status_badge(proposal["feasibility_status"])}</div>
</div>
<div class="layout">
<div class="main-col">
<section class="panel">
<h3>方案窗口与输入</h3>
<dl class="fields">
  <div><dt>观测开始</dt><dd>{fmt_dt(proposal["start_utc"])} UTC</dd></div>
  <div><dt>观测结束</dt><dd>{fmt_dt(proposal["end_utc"])} UTC</dd></div>
  <div><dt>时长</dt><dd>{esc(proposal["duration_s"])} 秒</dd></div>
  <div><dt>目标标识</dt><dd>{esc(proposal["target_id"])} · {esc(target.get("canonical_id"))}</dd></div>
  <div><dt>轨道版本</dt><dd>{esc(target.get("orbit_version"))}</dd></div>
  <div><dt>G 状态</dt><dd>{esc(proposal["g_status"])} · {esc(proposal["g_dim"])} 维</dd></div>
</dl>
</section>
<section class="panel">
<h3>信息增益与效用分解</h3>
<table class="table compact"><thead><tr><th>分量</th><th>值</th></tr></thead>
<tbody>{_component_table(proposal)}</tbody></table>
<p class="muted">G 为二维距离—距离率局部高斯信息增益，不是探测概率、撞击风险或跨科学目的价值。U 使用团队演示策略；用户可坚持低评分方案，资源冲突仍需处理。</p>
</section>
<section class="panel">
<h3>质量与成本假设</h3>
<dl class="fields">
  <div><dt>质量状态</dt><dd>{status_badge(quality.get("status", "unknown"))}</dd></div>
  <div><dt>预测 SNR</dt><dd>{fmt_num(quality.get("snr_db"), 2)} dB / 门限 {fmt_num(quality.get("min_snr_db"), 1)} dB</dd></div>
  <div><dt>能耗估算</dt><dd>{fmt_num(cost.get("energy_kwh"), 3)} kWh</dd></div>
  <div><dt>电费估算</dt><dd>{fmt_num(cost.get("money"), 2)}（演示权重未启用）</dd></div>
</dl>
<details><summary>查看假设与缺失项</summary>
<ul class="rules">{"".join(f"<li>{esc(item)}</li>" for item in proposal.get("assumptions", [])) or "<li>未记录</li>"}</ul>
<p class="muted">缺失：{esc("、".join(quality.get("missing", [])) or "未记录")}</p>
</details>
</section>
</div>
<aside class="side-col">
<section class="panel">
<h3>用户决定</h3>
<p class="muted">采纳后先生成变更预览，不直接改正式日程；锁定/执行中任务不动。</p>
<form method="post" action="/actions/preview">{_csrf(ctx["csrf"])}{_hidden({"workspace": ctx["workspace"]["id"], "proposal_id": proposal["id"]})}
<button class="btn">生成日程变更预览</button></form>
<p class="muted">当前基准版本：{esc(schedule["id"]) if schedule else "无"}</p>
</section>
<section class="panel">
<h3>证据与来源</h3>
<ul class="rules">
{"".join(f"<li>{esc(item.get('note', item.get('kind', '')))}</li>" for item in proposal.get("evidence", [])) or "<li>未记录</li>"}
</ul>
<p class="muted">合成轨道与物理先验不进入正式观测申请；真实目标需核对来源快照。</p>
</section>
</aside>
</div>
</section>"""


def _timeline(items: list[dict[str, Any]]) -> str:
    parsed = []
    for item in items:
        try:
            start, end = parse_iso(item["start_utc"]), parse_iso(item["end_utc"])
        except (ValueError, TypeError):
            continue
        parsed.append((start, end, item))
    if not parsed:
        return '<p class="empty">没有日程项。</p>'
    parsed.sort(key=lambda value: value[0])
    start = min(value[0] for value in parsed)
    end = max(value[1] for value in parsed)
    if end <= start:
        end = start + timedelta(minutes=30)
    span = (end - start).total_seconds()
    rows = []
    for item_start, item_end, item in parsed:
        left = (item_start - start).total_seconds() / span * 100
        width = max(0.5, (item_end - item_start).total_seconds() / span * 100)
        rows.append(
            f'<div class="tl-row"><div class="tl-label">{esc(item["label"])}'
            f'<span class="muted">{fmt_dt(item["start_utc"])}–{fmt_dt(item["end_utc"])}</span></div>'
            f'<div class="tl-track"><div class="tl-bar {esc(item["kind"])}{" locked" if item.get("locked") else ""}" '
            f'style="left:{left:.3f}%;width:{width:.3f}%"></div></div></div>'
        )
    return f'<div class="timeline"><div class="tl-axis"><span>{fmt_dt(start.isoformat())}</span><span>{fmt_dt(end.isoformat())}</span></div>{"".join(rows)}</div>'


def render_schedule(ctx: dict[str, Any]) -> str:
    schedule = ctx["schedule"]
    preview = ctx["preview"]
    diff = preview.get("diff", {}) if preview else {}
    items = schedule.get("items", []) if schedule else []
    version_rows = "".join(
        f'<tr><td><a href="/?workspace={esc(ctx["workspace"]["id"])}&tab=schedule&version={esc(item["id"])}">{esc(item["id"])}</a></td>'
        f'<td>{fmt_dt(item["created_at"])}</td><td>{esc(item["status"])}</td><td>{esc(item["actor"])}</td></tr>'
        for item in ctx["schedules"]
    ) or '<tr><td colspan="4" class="empty">无日程版本</td></tr>'
    preview_html = ""
    if preview:
        removed = "".join(
            f'<li>{esc(item["item"]["label"])}：{esc(item["reason"])}</li>'
            for item in diff.get("removed", [])
        ) or "<li>无</li>"
        unscheduled = "".join(
            f'<li>{esc(item["reason"])}</li>' for item in diff.get("unschedulable", [])
        ) or "<li>无</li>"
        added = "".join(
            f'<li>{esc(item["label"])} · {fmt_dt(item["start_utc"])}–{fmt_dt(item["end_utc"])}</li>'
            for item in diff.get("added", [])
        ) or "<li>无</li>"
        preview_html = f"""<section class="panel">
<h3>变更预览</h3>
<div class="validation {"ok" if preview["validation"].get("ok") else "bad"}">
<strong>{esc(preview["status"])} · 独立校验 {"通过" if preview["validation"].get("ok") else "未通过"}</strong>
<span class="muted">预览 {esc(preview["id"])} · 过期 {fmt_dt(preview["expires_at"])} · 基准 {esc(preview["base_version_id"])}</span>
</div>
<h4>新增</h4><ul class="rules">{added}</ul>
<h4>移除（需用户明确确认）</h4><ul class="rules">{removed}</ul>
<h4>无法安排</h4><ul class="rules">{unscheduled}</ul>
<div class="actions">
<form method="post" action="/actions/confirm">{_csrf(ctx["csrf"])}{_hidden({"workspace": ctx["workspace"]["id"], "preview_id": preview["id"], "idempotency_key": "confirm-" + preview["id"]})}
<input class="note" name="note" placeholder="确认备注（可选）"><button class="btn" {"disabled" if not preview["validation"].get("ok") or preview["status"] != "ready" else ""}>确认并发布新版本</button></form>
<form method="post" action="/actions/reject">{_csrf(ctx["csrf"])}{_hidden({"workspace": ctx["workspace"]["id"], "preview_id": preview["id"]})}
<button class="btn danger">拒绝/暂缓</button></form>
</div>
</section>"""
    return f"""<section class="section">
<div class="section-head">
  <div><p class="kicker">USER CONFIRMATION</p><h2>设备日程工作区</h2>
  <p class="muted">用户确认一个科学方案不等于取得真实台站许可。当前全部为合成日程，不提供真实排班导入入口。</p></div>
  <div class="chips"><span class="chip warn">simulation=true</span></div>
</div>
<div class="layout">
<div class="main-col">
{preview_html}
<section class="panel">
<h3>当前发布版本</h3>
<p class="mono">{esc(schedule["id"]) if schedule else "—"}</p>
{_timeline(items)}
<p class="muted">预约/停机为锁定块；绿色为可调整任务或候选方案。移除既有任务必须经用户确认。</p>
</section>
<section class="panel">
<h3>日程项</h3>
<table class="table"><thead><tr><th>类型</th><th>标签</th><th>开始</th><th>结束</th><th>锁定</th></tr></thead>
<tbody>
{"".join(f'<tr><td>{esc(item["kind"])}</td><td>{esc(item["label"])}</td><td>{fmt_dt(item["start_utc"])}</td><td>{fmt_dt(item["end_utc"])}</td><td>{esc(item.get("locked"))}</td></tr>' for item in items) or '<tr><td colspan="5" class="empty">无</td></tr>'}
</tbody></table>
</section>
</div>
<aside class="side-col">
<section class="panel">
<h3>版本历史</h3>
<table class="table compact"><thead><tr><th>版本</th><th>时间</th><th>状态</th><th>操作者</th></tr></thead>
<tbody>{version_rows}</tbody></table>
</section>
<section class="panel">
<h3>边界</h3>
<ul class="rules">
<li>用户拒绝或暂缓不改变正式日程。</li>
<li>确认时基准版本变化必须重新预览。</li>
<li>重复确认使用同一幂等键返回已有结果。</li>
<li>科学评分低不阻止用户选择；真实资源冲突仍需解决。</li>
</ul>
</section>
</aside>
</div>
</section>"""


def render_page(ctx: dict[str, Any]) -> str:
    tab = ctx["tab"]
    if tab == "catalog":
        body = render_catalog(ctx)
    elif tab == "events":
        body = render_events(ctx)
    elif tab == "proposal":
        body = render_proposal(ctx)
    elif tab == "schedule":
        body = render_schedule(ctx)
    else:
        body = render_equipment(ctx)
    return _shell(ctx, body)

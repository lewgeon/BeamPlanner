"""新目标中心页（契约：C-PAGE-CONTENT@1 的 events 清单）。

页面结构（按 R5.1 的“标题 → 二级导航 → 主区块 → 次区块”重排）：

- 主列：``sec-events``（事件列表）→ ``sec-selected``（选中事件的方案）
- 右栏：``sec-notifications``（站内通知）→ ``sec-inject``（测试事件输入）
  → ``sec-rules``（双轨规则）

硬约束（`app/static/app.js` 与既有测试依赖）：

- ``#notification-list`` 由 :func:`notification_list` 产出，全页唯一；
- ``#poll-status``（初始「30 秒自动轮询」）与 ``#enable-notifications`` 各一个；
- 四个 ``inject_event`` 表单的字段（``csrf`` / ``workspace`` / ``event_key``）
  与按钮文案保持 C-FORM-CONTRACT@1 原样；
- 本页不输出 ``#unread-count``（该 id 只在侧栏出现一次）。
"""

from __future__ import annotations

from typing import Any, Mapping, Sequence

from ..components import (
    button,
    chip,
    csrf_field,
    empty_state,
    field_list,
    form,
    hidden_fields,
    notification_list,
    page_head,
    rules,
    section,
    status_badge,
    subnav,
    table,
    td,
)
from ..format import esc, fmt_num
from ..nav import page_url

_SUBNAV = (
    ("sec-events", "事件列表"),
    ("sec-selected", "选中事件的方案"),
    ("sec-notifications", "站内通知"),
    ("sec-inject", "测试事件输入"),
    ("sec-rules", "双轨规则"),
)

# C-FORM-CONTRACT@1：四个合成夹具的 event_key 与按钮文案必须逐字保持。
_INJECTIONS = (
    ("evt-2027-tc3-live", "注入：已知协方差新目标"),
    ("evt-2027-qb2-short-arc", "注入：短弧未知收益"),
    ("evt-2027-qb2-update", "注入：轨道更新迁轨"),
    ("evt-2027-xx9-pending", "注入：待补信息"),
)

_EVENT_HEADERS = (
    ("目标", "left"),
    ("事件类型", "left"),
    ("事件版本", "left"),
    ("获取时间", "left"),
    ("排序轨", "left"),
    ("G 状态", "left"),
    ("可行性", "left"),
    ("操作", "left"),
)

_PROPOSAL_HEADERS = (
    ("目标", "left"),
    ("时长", "right"),
    ("G/nats", "right"),
    ("U", "right"),
    ("排序轨", "left"),
    ("操作", "left"),
)


def _workspace_id(ctx: Mapping[str, Any]) -> str:
    return str((ctx.get("workspace") or {}).get("id") or "")


def _text(value: Any) -> str:
    """缺值归一为占位符（不转义，交给 ``td`` / ``esc`` 处理一次）。"""
    if value is None:
        return "—"
    text = str(value)
    return text if text else "—"


def _version(value: Any) -> str:
    """事件/轨道版本显示：有值时加 ``v`` 前缀，缺值显示占位符。"""
    if value is None:
        return "—"
    text = str(value).strip()
    return f"v{text}" if text else "—"


def _duration(value: Any) -> str:
    """时长显示：缺值只显示占位符，不拼单位。"""
    if value is None or str(value).strip() == "":
        return "—"
    return f"{value} s"


def _event_rows(
    events: Sequence[Mapping[str, Any]],
    ctx: Mapping[str, Any],
) -> str:
    """事件行：保留 target_id / event_type / event_version / fetched_at /
    ranking_mode / g_status / feasibility_status 全部字段。"""
    labels = ctx.get("labels")
    workspace_id = _workspace_id(ctx)
    selected_id = (ctx.get("selected_event") or {}).get("id")
    rows = []
    for item in events:
        ranking = status_badge(
            item.get("ranking_mode") or "",
            kind="ranking",
            labels=labels,
        )
        feasibility = status_badge(item.get("feasibility_status") or "", labels=labels)
        link = page_url(workspace_id, "events", event=item.get("id"))
        # 已选中事件用既有 .selected 行样式高亮，帮助用户在长列表中定位。
        row_class = ' class="selected"' if selected_id and item.get("id") == selected_id else ""
        rows.append(
            f"<tr{row_class}>"
            f'<td class="table__first"><strong>{esc(_text(item.get("target_id")))}</strong></td>'
            f"{td(_text(item.get('event_type')))}"
            f"{td(_version(item.get('event_version')))}"
            f"{td(_text(item.get('fetched_at')), mono=True)}"
            f"<td>{ranking}</td>"
            f"{td(_text(item.get('g_status')))}"
            f"<td>{feasibility}</td>"
            f'<td><a href="{link}">查看方案</a></td>'
            "</tr>"
        )
    return "".join(rows)


def _selected_rows(
    proposals: Sequence[Mapping[str, Any]],
    ctx: Mapping[str, Any],
) -> str:
    """选中事件的方案行：target_id / duration_s / g_nats / u_value / ranking_mode。"""
    labels = ctx.get("labels")
    workspace_id = _workspace_id(ctx)
    rows = []
    for item in proposals:
        ranking = status_badge(
            item.get("ranking_mode") or "",
            kind="ranking",
            labels=labels,
        )
        link = page_url(workspace_id, "proposal", proposal=item.get("id"))
        rows.append(
            f"<tr>{td(_text(item.get('target_id')), first=True)}"
            f"{td(_duration(item.get('duration_s')), numeric=True)}"
            f"{td(fmt_num(item.get('g_nats'), 4), numeric=True)}"
            f"{td(fmt_num(item.get('u_value'), 4), numeric=True)}"
            f"<td>{ranking}</td>"
            f'<td><a href="{link}">打开</a></td></tr>'
        )
    return "".join(rows)


def _selected_detail(selected: Mapping[str, Any], ctx: Mapping[str, Any]) -> str:
    """选中事件的身份与状态摘要（全部取自 ``ctx``）。"""
    labels = ctx.get("labels")
    return field_list(
        (
            ("事件 ID", f'<span class="mono">{esc(_text(selected.get("id")))}</span>'),
            ("目标", esc(_text(selected.get("target_id")))),
            ("事件类型", esc(_text(selected.get("event_type")))),
            ("事件版本", esc(_version(selected.get("event_version")))),
            ("获取时间", esc(_text(selected.get("fetched_at")))),
            (
                "排序轨",
                status_badge(
                    selected.get("ranking_mode") or "",
                    kind="ranking",
                    labels=labels,
                ),
            ),
            ("G 状态", esc(_text(selected.get("g_status")))),
            (
                "可行性",
                status_badge(selected.get("feasibility_status") or "", labels=labels),
            ),
        ),
        columns=2,
    )


def _inject_forms(ctx: Mapping[str, Any]) -> str:
    """四个 ``/actions/inject_event`` 表单；字段与按钮文案见 C-FORM-CONTRACT@1。"""
    workspace_id = _workspace_id(ctx)
    csrf = ctx.get("csrf") or ""
    forms = []
    for key, label in _INJECTIONS:
        forms.append(
            form(
                "/actions/inject_event",
                csrf_field(csrf)
                + hidden_fields({"workspace": workspace_id, "event_key": key})
                + button(
                    label,
                    variant="secondary" if key == "evt-2027-qb2-update" else "primary",
                    size="sm",
                ),
            )
        )
    return '<div class="actions">' + "".join(forms) + "</div>"


def render(ctx: Mapping[str, Any]) -> str:
    events = ctx.get("events") or []
    selected = ctx.get("selected_event")
    grouped = ctx.get("event_proposals") or {}
    selected_proposals = list(grouped.get(selected.get("id")) or []) if selected else []


    events_section = section(
        "sec-events",
        title="事件列表",
        lead="事件到达触发设备适配与重评；G 可计算进入收益量化轨，G 不可用进入可行性—紧迫性轨，几何未知进入待补信息区。",
        body=table(
            _EVENT_HEADERS,
            _event_rows(events, ctx),
            caption="新目标事件列表",
            empty_title="尚无事件",
            empty_hint="可在右栏“测试事件输入”注入合成夹具，或等待数据源推送。",
            zebra=True,
        ),
    )

    if selected:
        selected_body = _selected_detail(selected, ctx) + table(
            _PROPOSAL_HEADERS,
            _selected_rows(selected_proposals, ctx),
            caption="选中事件的候选观测方案",
            empty_title="该事件没有可执行方案",
            empty_hint="保留待补信息，待几何或关键参数补齐后再评估。",
        )
    else:
        selected_body = empty_state(
            "尚未选择事件",
            "点击事件列表中的“查看方案”。",
        )
    selected_section = section(
        "sec-selected",
        title="选中事件的方案",
        lead="方案随事件到达生成；打开方案详情可生成日程变更预览。",
        body=selected_body,
    )

    # 轮询状态由 app.js 在每次请求后改写，初始文案固定为「30 秒自动轮询」。
    poll_status = '<span class="chip chip--ok ok" id="poll-status">30 秒自动轮询</span>'
    enable_button = button(
        "开启系统通知（需浏览器授权）",
        variant="secondary",
        size="sm",
        type_="button",
        attrs='id="enable-notifications"',
    )
    notifications_section = section(
        "sec-notifications",
        title="站内通知（自动更新）",
        body=(
            f'<div class="actions">{poll_status}{enable_button}</div>'
            + notification_list(ctx.get("notifications") or [])
            + '<p class="muted">系统 Notification 仅在 HTTPS、浏览器支持且用户授权时显示；'
            "拒绝权限仍有站内提示。</p>"
        ),
    )

    inject_section = section(
        "sec-inject",
        title="测试事件输入",
        lead="以下按钮只注入带标签的合成夹具，不声称现场发现真实新小行星。",
        body=_inject_forms(ctx),
    )

    rules_section = section(
        "sec-rules",
        title="双轨规则",
        body=rules(
            (
                "收益轨：G 有输入、单位、协方差且适用，按 U 比较。",
                "降级轨：G 缺失/短弧非 Gaussian，但有窗口或名义几何，按截止/窗口排序。",
                "待补信息：几何/关键参数不足，不伪造可执行方案。",
                "未知收益不补 0，也不表示收益最高。",
            )
        ),
    )

    unread = ctx.get("unread") or 0
    # 未读为 0 时不展示“0”，与侧栏角标的隐藏语义保持一致（R1.4）。
    page_chips = chip(f"事件 {len(events)}")
    if unread > 0:
        page_chips += chip(f"未读通知 {unread}", "warn")
    page = page_head(
        kicker="CORE FUNCTION 2",
        title="新目标中心",
        lede="事件到达触发设备适配与重评；G 可计算进入收益量化轨，G 不可用进入可行性—紧迫性轨，几何未知进入待补信息区。",
        chips=page_chips,
    )
    main_col = events_section + selected_section
    side_col = notifications_section + inject_section + rules_section
    return (
        page
        + subnav(_SUBNAV)
        + f'<div class="layout"><div class="main-col">{main_col}</div>'
        f'<aside class="side-col">{side_col}</aside></div>'
    )
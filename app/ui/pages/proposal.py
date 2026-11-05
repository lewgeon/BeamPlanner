"""方案详情页（契约：C-PAGE-CONTENT@1 的 proposal 清单）。

页面结构：页头（目标名 + 观测方式 + 方案元信息 + 双状态徽章）→ 页内锚点导航
→ 主列（窗口与输入 / 信息增益与效用分解 / 质量与成本假设）→ 右栏（用户决定 /
证据与来源）。所有外部文本经 ``fmt_*`` 与组件转义归一，业务中文标签一律经
``label_of`` 从 ``ctx["labels"]`` 查表，UI 层不复制业务字典。
"""

from __future__ import annotations

from typing import Any, Mapping

from ..components import (
    button,
    chip,
    csrf_field,
    empty_state,
    field_list,
    form,
    hidden_fields,
    page_head,
    rules,
    section,
    status_badge,
    subnav,
    table,
    td,
)
from ..format import fmt_dt, fmt_num, fmt_text, label_of
from ..nav import page_url


_SUBNAV = (
    ("sec-window", "方案窗口与输入"),
    ("sec-gain", "信息增益与效用分解"),
    ("sec-quality", "质量与成本假设"),
    ("sec-decision", "用户决定"),
    ("sec-evidence", "证据与来源"),
)


def _workspace_id(ctx: Mapping[str, Any]) -> str:
    return str((ctx.get("workspace") or {}).get("id") or "")


def _mapping(value: Any) -> Mapping[str, Any]:
    """容错取映射：非字典值（缺键、脏数据）一律视为空映射。"""
    return value if isinstance(value, dict) else {}


def _sequence(value: Any) -> list[Any]:
    """容错取列表：只接受 ``list`` / ``tuple``，避免把字符串按字符遍历。"""
    return list(value) if isinstance(value, (list, tuple)) else []


def _component_rows(proposal: Mapping[str, Any]) -> str:
    """信息增益分量行：只渲染数值分量，等价于原 ``_component_table``。

    非数值分量（例如说明性文本或嵌套结构）不进入表格，也不做任何精度调整；
    数值统一 4 位小数，与改造前口径一致。
    """
    components = _mapping(proposal.get("components"))
    rows = []
    for key, value in components.items():
        if isinstance(value, (int, float)):
            rows.append(
                f"<tr>{td(key, first=True)}"
                f"{td(fmt_num(value, 4), numeric=True)}</tr>"
            )
    return "".join(rows)


def _window_section(
    proposal: Mapping[str, Any], target: Mapping[str, Any]
) -> str:
    """方案窗口与输入：逐项保留 C-PAGE-CONTENT@1 要求的 8 个字段。"""
    rows = [
        ("观测开始", f"{fmt_dt(proposal.get('start_utc'))} UTC"),
        ("观测结束", f"{fmt_dt(proposal.get('end_utc'))} UTC"),
        ("时长", f"{fmt_text(proposal.get('duration_s'))} 秒"),
        ("目标标识", fmt_text(proposal.get("target_id"))),
        ("规范标识", fmt_text(target.get("canonical_id"))),
        ("轨道版本", fmt_text(target.get("orbit_version"))),
        ("G 状态", fmt_text(proposal.get("g_status"))),
        ("G 维度", f"{fmt_text(proposal.get('g_dim'))} 维"),
    ]
    return section(
        "sec-window",
        title="方案窗口与输入",
        lead="窗口来自年度机会目录，仅表示几何与能力条件满足，不代表设备空闲或获准使用。",
        body=field_list(rows),
    )


def _gain_section(proposal: Mapping[str, Any]) -> str:
    """信息增益与效用分解：分量表 + G/U 口径说明（锁定文案所在区块）。"""
    return section(
        "sec-gain",
        title="信息增益与效用分解",
        lead="分量表只列可核算的数值项；非数值说明不参与表格展示。",
        body=(
            table(
                (("分量", "left"), ("值", "right")),
                _component_rows(proposal),
                caption="信息增益与效用分量（仅数值项）",
                compact=True,
                empty_title="G/U 不可用",
                empty_hint="该方案缺少可用的信息增益分量；保留原始输入供后续复核。",
            )
            + '<p class="muted">G 为二维距离—距离率局部高斯信息增益，'
            "不是探测概率、撞击风险或跨科学目的价值。U 使用团队演示策略；"
            "用户可坚持低评分方案，资源冲突仍需处理。</p>"
        ),
    )


def _quality_section(proposal: Mapping[str, Any], labels: Any) -> str:
    """质量与成本假设：质量状态徽章 + 指标字段 + 假设/缺失项折叠。"""
    quality = _mapping(proposal.get("quality"))
    cost = _mapping(proposal.get("cost"))
    rows = [
        (
            "质量状态",
            status_badge(quality.get("status") or "unknown", labels=labels),
        ),
        ("预测 SNR", f"{fmt_num(quality.get('snr_db'), 2)} dB"),
        ("SNR 门限", f"{fmt_num(quality.get('min_snr_db'), 1)} dB"),
        ("能耗估算", f"{fmt_num(cost.get('energy_kwh'), 3)} kWh"),
        ("电费估算", f"{fmt_num(cost.get('money'), 2)}（演示权重未启用）"),
    ]
    assumptions = [str(item) for item in _sequence(proposal.get("assumptions"))]
    missing = "、".join(str(item) for item in _sequence(quality.get("missing")))
    details = (
        "<details><summary>查看假设与缺失项</summary>"
        f"{rules(assumptions)}"
        f'<p class="muted">缺失：{fmt_text(missing, "未记录")}</p>'
        "</details>"
    )
    return section(
        "sec-quality",
        title="质量与成本假设",
        body=field_list(rows) + details,
    )


def _decision_section(ctx: Mapping[str, Any], proposal: Mapping[str, Any]) -> str:
    """用户决定：预览说明 + ``preview`` 表单 + 当前基准版本。"""
    workspace_id = _workspace_id(ctx)
    schedule = _mapping(ctx.get("schedule"))
    base_id = fmt_text(schedule.get("id"), "无")
    preview_form = form(
        "/actions/preview",
        csrf_field(ctx.get("csrf") or "")
        + hidden_fields(
            {
                "workspace": workspace_id,
                "proposal_id": proposal.get("id") or "",
            }
        )
        + button("生成日程变更预览"),
    )
    return section(
        "sec-decision",
        title="用户决定",
        body=(
            '<p class="muted">采纳后先生成变更预览，不直接改正式日程；'
            "锁定/执行中任务不动。</p>"
            + preview_form
            + f'<p class="muted">当前基准版本：{base_id}</p>'
        ),
    )


def _evidence_section(proposal: Mapping[str, Any]) -> str:
    """证据与来源：逐条展示 ``note`` 或 ``kind``，并保留真伪边界说明。"""
    evidence = []
    for item in _sequence(proposal.get("evidence")):
        if isinstance(item, dict):
            text = item.get("note") or item.get("kind") or ""
        else:
            text = item
        if text:
            evidence.append(str(text))
    return section(
        "sec-evidence",
        title="证据与来源",
        body=(
            rules(evidence)
            + '<p class="muted">合成轨道与物理先验不进入正式观测申请；'
            "真实目标需核对来源快照。</p>"
        ),
    )


def _empty_page(ctx: Mapping[str, Any]) -> str:
    """未选择方案：唯一 ``<h1>`` + 空状态 + 两个可达入口。"""
    workspace_id = _workspace_id(ctx)
    action = (
        f'<a class="btn btn--secondary secondary" '
        f'href="{page_url(workspace_id, "catalog")}">浏览年度机会目录</a> '
        f'<a class="btn btn--secondary secondary" '
        f'href="{page_url(workspace_id, "events")}">前往新目标中心</a>'
    )
    return (
        page_head(
            kicker="PROPOSAL",
            title="方案详情",
            lede="从年度目录或新目标中心选择一个方案。",
        )
        + empty_state(
            "尚未选择方案",
            "从年度目录或新目标中心选择一个方案。",
            action=action,
        )
    )


def render(ctx: Mapping[str, Any]) -> str:
    proposal = _mapping(ctx.get("proposal"))
    if not proposal:
        return _empty_page(ctx)

    target = _mapping(ctx.get("proposal_target"))
    labels = ctx.get("labels")
    target_name = str(target.get("name") or proposal.get("target_id") or "—")
    mode_label = label_of(labels, "mode", proposal.get("method") or "") or "—"

    page = page_head(
        kicker="PROPOSAL DETAIL",
        title=f"{target_name} · {mode_label}",
        lede=(
            f"方案 #{proposal.get('id') or '—'} · "
            f"版本 {proposal.get('version') or '—'} · "
            f"截止 {fmt_dt(proposal.get('expires_at'))} UTC"
        ),
        chips=(
            chip(f"观测方式：{mode_label}")
            + status_badge(
                proposal.get("ranking_mode") or "", kind="ranking", labels=labels
            )
            + status_badge(proposal.get("feasibility_status") or "", labels=labels)
        ),
    )

    main_col = (
        _window_section(proposal, target)
        + _gain_section(proposal)
        + _quality_section(proposal, labels)
    )
    side_col = _decision_section(ctx, proposal) + _evidence_section(proposal)
    return (
        page
        + subnav(_SUBNAV)
        + f'<div class="layout"><div class="main-col">{main_col}</div>'
        f'<aside class="side-col">{side_col}</aside></div>'
    )
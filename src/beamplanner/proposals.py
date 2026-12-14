from __future__ import annotations

import math
import uuid
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from typing import Any

from beamplanner_status import (
    ACTIVE,
    FEASIBILITY_URGENCY,
    INFORMATION_NEEDED,
    INSUFFICIENT,
    KNOWN,
    NON_GAUSSIAN,
    NOMINAL,
    QUALIFIED,
    UNKNOWN,
    UTILITY,
)
from .ephemeris import visibility
from .gain import REFERENCE_GAIN_NATS, REFERENCE_PRIOR, compute_gain, covariance_from_prior
from .models import Window
from .quality import TargetPhysical, assess_radar, estimate_energy, prepare_physical, radar_measurement_covariance
from .schedule import schedule_item_timing
from .utils import iso, json_dumps, parse_iso, sha256_text, stable_id
from .utility import UtilityPolicy, compute_utility, prepare_policy


def setup_plan(profile: dict[str, Any], target: dict[str, Any]) -> tuple[int, str]:
    """输入设备配置和目标，输出该设备的准备时长以及是否可以提前做准备。

    Returns:
        setup_seconds: 准备时长
        setup_scope: 何时开始准备。pre 表示可以在目标进入窗口前进行准备，window表示只能在目标进入窗口后再准备

    setup_seconds 直接从 profile 中取，判断 setup_scope 才是该函数的主要任务
    只有当 profile中将 setup_scope 设为 "pre" 且目标轨道参数已知时才能启用 pre 模式。
    """
    constraints = profile["constraints"]
    setup_seconds = constraints["setup_seconds"]
    covariance = target.get("covariance")
    if (
        constraints.get("setup_scope") == "pre"
        and target.get("covariance_status") == KNOWN
        and isinstance(covariance, dict)
        and covariance
    ):
        return setup_seconds, "pre"
    return setup_seconds, "window"


def _quality_status_to_feasibility(status: str) -> str:
    if status == QUALIFIED:
        return QUALIFIED
    if status in {INSUFFICIENT, UNKNOWN}:
        return NOMINAL
    return UNKNOWN


def integration_fits(window: Window, profile: dict[str, Any], duration_s: int, preparation_in_window: int) -> bool:
    return (duration_s <= profile["constraints"]["max_continuous_seconds"]
            and (window.end - window.start).total_seconds() >= duration_s + preparation_in_window)


def _fingerprint_number(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def _covariance_inputs(target: dict[str, Any]) -> Any:
    """G 计算实际使用的先验：仅 known 状态参与，其他状态不使用协方差数值。"""
    if target.get("covariance_status") != KNOWN:
        return None
    return covariance_from_prior(target.get("covariance") or {})


def _setup_pre(target: dict[str, Any]) -> bool:
    """准备时段由「known 且协方差是非空 dict」决定，与 prior 是否有效无关。"""
    covariance = target.get("covariance")
    return (target.get("covariance_status") == KNOWN
            and isinstance(covariance, dict) and bool(covariance))


def target_input_fingerprint(target: dict[str, Any]) -> str:
    """对计算入口实际消费的目标输入取指纹，接收时间等元数据不参与。

    elements、physical、covariance 都沿用 build_proposal 的转译方式，
    数值等价的写法（如 0.16 与 "0.16"）得到同一指纹。
    """
    elements = target.get("elements") or {}
    physical = prepare_physical(target.get("physical") or {})
    return sha256_text(json_dumps({
        "object_type": target.get("object_type"),
        "orbit_version": target.get("orbit_version"),
        "covariance_status": target.get("covariance_status"),
        "elements": {
            key: _fingerprint_number(elements.get(key))
            for key in ("a_au", "e", "i_deg", "raan_deg", "argp_deg", "mean_anomaly_deg")
        },
        "covariance": _covariance_inputs(target),
        "setup_pre": _setup_pre(target),
        "diameter_km": physical.diameter_km,
        "albedo": physical.albedo,
    }))


def integration_start(
    window: Window,
    target: dict[str, Any],
    profile: dict[str, Any],
    duration_s: int,
    schedule_items: list[dict[str, Any]],
    *,
    now: datetime,
    nearest_first: bool = True,
    extra_blocked: tuple[tuple[datetime, datetime], ...] = (),
) -> tuple[datetime, float] | None:
    """在可见窗口内选积分开始时刻，返回开始时刻与积分中点的站心距离。

    nearest_first 为真时积分中点尽量接近窗口内最近距离采样时刻，靠近边界
    时整体平移；为假时从窗口能开始的最早时刻排，用于保留合成事件固定冲突
    回放。extra_blocked 是额外禁选起点区间，用于只挡住准备阶段冲突的起点。
    准备开始不得早于评估时钟，设备占用从准备开始到积分结束，必须避开已发布
    日程。返回 None 表示该窗口没有可用时段。
    """
    setup_s, scope = setup_plan(profile, target)
    if window.min_range_at is None:
        raise ValueError(f"窗口 {window.start.isoformat()} 缺少最近距离采样时刻")
    now = now.astimezone(timezone.utc)
    low = window.start + timedelta(seconds=setup_s if scope == "window" else 0)
    high = window.end - timedelta(seconds=duration_s)
    low = max(low, now + timedelta(seconds=setup_s))
    if low > high:
        return None
    ideal = (window.min_range_at.astimezone(timezone.utc) - timedelta(seconds=duration_s / 2)
             if nearest_first else low)
    blocked = []
    for item in schedule_items:
        _, occupied, _ = schedule_item_timing(item)
        start, end = occupied
        blocked.append((start - timedelta(seconds=duration_s), end + timedelta(seconds=setup_s)))
    blocked.extend(extra_blocked)
    intervals = [(low, high)]
    for block in blocked:
        remaining = []
        for lo, hi in intervals:
            if block[1] < lo or block[0] > hi:
                remaining.append((lo, hi))
                continue
            if lo <= block[0]:
                remaining.append((lo, min(block[0], hi)))
            if block[1] <= hi:
                remaining.append((max(block[1], lo), hi))
        intervals = remaining
        if not intervals:
            return None
    best = None
    for lo, hi in intervals:
        candidate = min(max(ideal, lo), hi)
        midpoint = candidate + timedelta(seconds=duration_s / 2)
        state = visibility(midpoint, target, profile)
        if state is None:
            raise ValueError(f"目标 {target.get('id')} 在 {midpoint.isoformat()} 无法计算站心距离")
        key = (abs((candidate - ideal).total_seconds()), state["range_au"], candidate)
        if best is None or key < best[0]:
            best = (key, candidate, state["range_au"])
    return best[1], best[2]


def _proposal_scores(*, prior: list[list[float]] | None, noise: list[list[float]] | None,
                     quality: dict[str, Any], cost: dict[str, Any], policy: UtilityPolicy,
                     duration_s: int, setup_s: int, remaining_seconds: float, covariance_status: str | None = None,
                     reference_prior: bool = False) -> dict[str, Any]:
    if reference_prior:
        prior = covariance_from_prior(REFERENCE_PRIOR)
        policy = replace(policy, refs={**policy.refs, "g_ref_nats": REFERENCE_GAIN_NATS})
    gain = compute_gain(prior, noise) if prior is not None and noise is not None else None
    g_nats = gain.g_nats if gain else None
    g_status = gain.status if gain else UNKNOWN
    if gain:
        g_reason = gain.reason
    elif reference_prior:
        g_reason = "测量噪声不足，无法计算参考先验下的 G"
    elif covariance_status == NON_GAUSSIAN:
        g_reason = "轨道不确定性不满足局部高斯近似"
    else:
        g_reason = "轨道协方差或测量噪声不足"
    utility = compute_utility(g_nats=g_nats, g_status=g_status, remaining_seconds=remaining_seconds,
                              duration_s=duration_s, setup_s=setup_s, policy=policy,
                              energy_kwh=cost.get("energy_kwh"), money_cost=cost.get("money"))
    feasibility = _quality_status_to_feasibility(quality["status"])
    if utility.value is not None and feasibility == QUALIFIED:
        ranking_mode = UTILITY
    elif feasibility in {QUALIFIED, NOMINAL}:
        ranking_mode = FEASIBILITY_URGENCY
    else:
        ranking_mode = INFORMATION_NEEDED
    components = {"snr_db": quality.get("snr_db"), "g_nats": g_nats, "g_reason": g_reason,
                  "utility_status": utility.status, **utility.components}
    if reference_prior:
        components["reference_prior"] = {**REFERENCE_PRIOR, "g_ref_nats": REFERENCE_GAIN_NATS}
    return {"g_nats": g_nats, "g_status": g_status, "g_dim": 2, "u_value": utility.value,
            "ranking_mode": ranking_mode, "feasibility_status": feasibility, "components": components}


def reference_proposal_view(proposal: dict[str, Any], profile: dict[str, Any]) -> dict[str, Any]:
    """Assign reference scores to a legacy real-catalog record for the current read only."""
    if "reference_prior" in proposal["components"]:
        return proposal
    quality = proposal["quality"]
    duration = proposal["duration_s"]
    try:
        remaining = (parse_iso(proposal.get("expires_at")) - parse_iso(proposal.get("created_at"))).total_seconds()
    except ValueError:
        return proposal
    scores = _proposal_scores(
        prior=None, noise=radar_measurement_covariance(quality.get("snr_db"), duration, profile["radar"]),
        quality=quality, cost=proposal["cost"], policy=prepare_policy(profile["policy"]),
        duration_s=duration, setup_s=proposal["setup_seconds"], remaining_seconds=remaining, reference_prior=True,
    )
    return {**proposal, **scores}


def build_proposal(
    *,
    workspace_id: str,
    profile: dict[str, Any],
    target: dict[str, Any],
    window: Window,
    duration_s: int,
    catalog_version_id: str | None,
    physical: TargetPhysical,
    policy: UtilityPolicy,
    event_id: str | None = None,
    now: datetime,
    schedule_items: list[dict[str, Any]],
    nearest_first: bool = True,
    start: datetime | None = None,
    reference_prior: bool = False,
) -> dict[str, Any] | None:
    """为一个目标在指定窗口内生成给定积分时长的候选观测方案。

    先过两件硬条件：积分时长不超过设备连续观测上限；窗口能容纳积分时长和
    窗口内准备时间（准备口径为 pre 时，准备在窗口前完成，不占窗口）。任一
    不满足就返回 None。然后在窗口内选积分时段，使积分中点尽量接近最近距离
    时刻并避开已发布日程。再按积分中点站心距离算信噪比、二维距离—距离率
    信息增益 G、能耗与费用，按设备效用策略合成 u_value，并按质量与 U 是否
    可用决定进入效用、可行性—紧迫性还是信息需求轨。

    Args:
        workspace_id: 工作区标识，写入方案。
        profile: 设备配置，提供约束、雷达参数、站址与效用策略。
        target: 目标档案，提供轨道协方差和物理参数。
        window: 观测窗口，含起止时间、最近距离采样时刻和最大仰角。
        duration_s: 积分时长（秒）。
        catalog_version_id: 所属目录版本；事件方案传 None。
        physical: 已解析的目标物理参数。
        policy: 已解析的效用策略。
        event_id: 所属事件；目录方案传 None。
        now: 评估时刻，用于发布截止、剩余时间和紧迫性。
        schedule_items: 最新已发布日程的计划项；没有日程时传空列表。
        nearest_first: 为真时积分中点贴近最近距离时刻；合成事件固定冲突回放传假。
        start: 已经通过选窗和预览规则检查的积分起点；提供时不再重新选时。

    Returns:
        方案字典；时长超过连续上限、窗口容纳不下或窗口内没有可用时段时返回 None。
    """
    # 1. 先排除排不下的时长和窗口。
    setup_s, setup_scope = setup_plan(profile, target)
    preparation_in_window = setup_s if setup_scope == "window" else 0
    if not integration_fits(window, profile, duration_s, preparation_in_window):
        return None
    # 2. 使用已通过检查的起点，或在本窗口内选积分时段。
    if start is None:
        selected = integration_start(
            window, target, profile, duration_s, schedule_items, now=now, nearest_first=nearest_first,
        )
        if selected is None:
            return None
        start, range_au = selected
    else:
        midpoint = start + timedelta(seconds=duration_s / 2)
        state = visibility(midpoint, target, profile)
        if state is None:
            raise ValueError(f"目标 {target.get('id')} 在 {midpoint.isoformat()} 无法计算站心距离")
        range_au = state["range_au"]
    end = start + timedelta(seconds=duration_s)
    # 3. 按积分中点站心距离评估这次测量的信噪比和噪声。
    radar = profile["radar"]
    quality, noise = assess_radar(
        range_au=range_au,
        duration_s=duration_s,
        radar=radar,
        physical=physical,
    )
    quality["snr_range_au"] = range_au
    # 4. 估算能耗和费用。
    cost = estimate_energy(duration_s, setup_s, radar)
    # 5. 计算 G；协方差或噪声不足时记为未知。
    covariance_status = target.get("covariance_status")
    prior = _covariance_inputs(target) if not reference_prior else None
    scores = _proposal_scores(prior=prior, noise=noise, quality=quality, cost=cost, policy=policy,
                              duration_s=duration_s, setup_s=setup_s, remaining_seconds=(window.end - now).total_seconds(),
                              covariance_status=covariance_status, reference_prior=reference_prior)
    # 8. 生成方案 ID。
    proposal_id = stable_id(
        "prop",
        workspace_id,
        catalog_version_id or "",
        event_id or "",
        target["id"],
        iso(window.start),
        duration_s,
    )
    # 9. 写明模型假设和数据来源。
    assumptions = list(quality.get("assumptions", []))
    assumptions.extend(
        [
            "年度/事件窗口来自合成二体星历，仅用于工作区联调",
            "G 为二维距离—距离率局部高斯信息增益，不是探测概率或撞击风险",
        ]
    )
    if target.get("source") == "synthetic":
        assumptions.append("目标轨道与物理参数为 simulation 合成值")
    # 10. 汇总质量、G 和成本，返回方案字典。
    return {
        "id": proposal_id,
        "workspace_id": workspace_id,
        "catalog_version_id": catalog_version_id,
        "event_id": event_id,
        "target_id": target["id"],
        "target_orbit_version": str(target["orbit_version"]) if target.get("orbit_version") is not None else None,
        "target_input_hash": target_input_fingerprint(target),
        "record_id": uuid.uuid4().hex,
        "opportunity_id": stable_id("opp", target["id"], iso(window.start), iso(window.end)),
        "version": 1,
        "method": window.method,
        "duration_s": duration_s,
        "setup_seconds": setup_s,
        "setup_scope": setup_scope,
        "start_utc": start.astimezone(timezone.utc).isoformat(),
        "end_utc": end.astimezone(timezone.utc).isoformat(),
        **scores,
        "quality": quality,
        "cost": cost,
        "assumptions": assumptions,
        "evidence": [
            {
                "kind": "synthetic_ephemeris",
                "note": "合成二体几何；正式版本需替换为 JPL Horizons/SBDB 来源快照",
            }
        ],
        "expires_at": window.end.astimezone(timezone.utc).isoformat(),
        "status": ACTIVE,
    }


def rank_proposals(proposals: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """按评估轨把方案分成三组并排序。

    返回字典固定包含 UTILITY、FEASIBILITY_URGENCY、INFORMATION_NEEDED 三个键：
    效用轨按 u_value 降序；可行性—紧迫性轨与信息需求轨按截止时间升序，截止时间
    缺失或无法解析的方案排在各自组末尾。

    Args:
        proposals: 待排序的方案列表。

    Returns:
        以 ranking_mode 为键、方案列表为值的字典；三个键始终存在，列表可以为空。
    """
    def deadline(item: dict[str, Any]) -> datetime:
        unknown = datetime.max.replace(tzinfo=timezone.utc)
        value = item.get("expires_at")
        if not isinstance(value, str):
            return unknown
        try:
            return parse_iso(value)
        except (ValueError, OverflowError):
            return unknown

    utility = [item for item in proposals if item.get("ranking_mode") == UTILITY]
    feasibility = [
        item for item in proposals if item.get("ranking_mode") == FEASIBILITY_URGENCY
    ]
    info = [
        item for item in proposals if item.get("ranking_mode") == INFORMATION_NEEDED
    ]
    def utility_order(item: dict[str, Any]) -> tuple[bool, float, str, int, str]:
        value = item["u_value"]
        return (value is None, 0.0 if value is None else -value, item["target_id"], item["duration_s"], item["id"])

    utility.sort(key=utility_order)
    feasibility.sort(
        key=lambda item: (
            deadline(item),
            -item["duration_s"],
            item["target_id"],
            item["id"],
        )
    )
    info.sort(key=lambda item: (deadline(item), item["target_id"], item["id"]))
    return {UTILITY: utility, FEASIBILITY_URGENCY: feasibility, INFORMATION_NEEDED: info}

from __future__ import annotations

import math
import uuid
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
from .gain import compute_gain, covariance_from_prior
from .models import Window
from .quality import TargetPhysical, assess_radar, estimate_energy, prepare_physical
from .utils import iso, json_dumps, parse_iso, sha256_text, stable_id
from .utility import UtilityPolicy, compute_utility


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
) -> dict[str, Any] | None:
    """为一个目标在指定窗口内生成给定积分时长的候选观测方案。

    先过两件硬条件：积分时长不超过设备连续观测上限；窗口能容纳积分时长和
    窗口内准备时间（准备口径为 pre 时，准备在窗口前完成，不占窗口）。任一
    不满足就返回 None。然后算信噪比、二维距离—距离率信息增益 G、能耗与费用，
    按设备效用策略合成 u_value，并按质量与 U 是否可用决定进入效用、可行性—
    紧迫性还是信息需求轨。

    Args:
        workspace_id: 工作区标识，写入方案。
        profile: 设备配置，提供约束、雷达参数、站址与效用策略。
        target: 目标档案，提供轨道协方差和物理参数。
        window: 观测窗口，含起止时间、最近距离和最大仰角。
        duration_s: 积分时长（秒）。
        catalog_version_id: 所属目录版本；事件方案传 None。
        physical: 已解析的目标物理参数。
        policy: 已解析的效用策略。
        event_id: 所属事件；目录方案传 None。
        now: 评估时刻，用于算剩余时间和紧迫性。

    Returns:
        方案字典；时长超过连续上限或窗口容纳不下时返回 None。
    """
    # 1. 先排除排不下的时长和窗口。
    if duration_s > profile["constraints"]["max_continuous_seconds"]:
        return None
    setup_s, setup_scope = setup_plan(profile, target)
    preparation_in_window = setup_s if setup_scope == "window" else 0
    if (window.end - window.start).total_seconds() < duration_s + preparation_in_window:
        return None
    # 2. 算实际观测的起止时间；window 口径要先在窗口内准备。
    start = window.start + timedelta(seconds=preparation_in_window)
    end = start + timedelta(seconds=duration_s)
    # 3. 评估这次测量的信噪比和噪声。
    radar = profile["radar"]
    quality, noise = assess_radar(
        range_au=window.min_range_au,
        duration_s=duration_s,
        radar=radar,
        physical=physical,
    )
    # 4. 估算能耗和费用。
    cost = estimate_energy(duration_s, setup_s, radar)
    # 5. 计算 G；协方差或噪声不足时记为未知。
    covariance_status = target.get("covariance_status")
    prior = covariance_from_prior(target.get("covariance", {})) if covariance_status == KNOWN else None
    if prior is None or noise is None:
        gain = None
        g_status = UNKNOWN
        g_reason = ("轨道不确定性不满足局部高斯近似" if covariance_status == NON_GAUSSIAN
                    else "轨道协方差或测量噪声不足")
    else:
        gain = compute_gain(prior, noise)
        g_status = gain.status
        g_reason = gain.reason
    # 6. 计算 u_value；G 或成本缺失时为空。
    remaining = (window.end - now).total_seconds()
    utility = compute_utility(
        g_nats=gain.g_nats if gain and gain.status == KNOWN else None,
        g_status=g_status,
        remaining_seconds=remaining,
        duration_s=duration_s,
        setup_s=setup_s,
        policy=policy,
        energy_kwh=cost.get("energy_kwh"),
        money_cost=cost.get("money"),
    )
    # 7. 决定方案进入哪条排序轨。
    feasibility = _quality_status_to_feasibility(quality["status"])
    if utility.value is not None and feasibility == QUALIFIED:
        ranking_mode = UTILITY
    elif feasibility in {QUALIFIED, NOMINAL}:
        ranking_mode = FEASIBILITY_URGENCY
    else:
        ranking_mode = INFORMATION_NEEDED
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
    components = {
        "snr_db": quality.get("snr_db"),
        "g_nats": gain.g_nats if gain else None,
        "g_reason": g_reason,
        "utility_status": utility.status,
        **utility.components,
    }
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
        "g_nats": gain.g_nats if gain else None,
        "g_status": g_status,
        "g_dim": 2,
        "u_value": utility.value,
        "ranking_mode": ranking_mode,
        "feasibility_status": feasibility,
        "quality": quality,
        "cost": cost,
        "components": components,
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

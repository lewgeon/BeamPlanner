from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone
from typing import Any

from beamplanner_status import (
    ACTIVE,
    FEASIBILITY_URGENCY,
    INFORMATION_NEEDED,
    INSUFFICIENT,
    KNOWN,
    NOMINAL,
    QUALIFIED,
    UNKNOWN,
    UTILITY,
)
from .gain import compute_gain, covariance_from_prior
from .models import Window
from .quality import TargetPhysical, assess_radar, estimate_energy
from .utils import iso, parse_iso, stable_id
from .utility import UtilityPolicy, compute_utility


def setup_plan(profile: dict[str, Any], target: dict[str, Any]) -> tuple[int, str]:
    """返回本次观测的准备时长与准备口径。

    `pre` 口径要求设备配置显式启用，且目标协方差状态为 known、协方差非空；
    其余情况一律回退到窗口内准备，保证旧 profile 与星历不足的目标行为不变。

    Args:
        profile: 设备配置，须含 constraints；缺少 setup_scope 时按窗口内准备。
        target: 目标档案，读取 covariance_status 与 covariance。

    Returns:
        (准备时长秒数, "pre" 或 "window")。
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
    nominal: bool = False,
) -> dict[str, Any] | None:
    if duration_s > profile["constraints"]["max_continuous_seconds"]:
        return None
    setup_s, setup_scope = setup_plan(profile, target)
    preparation_in_window = setup_s if setup_scope == "window" else 0
    if (window.end - window.start).total_seconds() < duration_s + preparation_in_window:
        return None
    start = window.start + timedelta(seconds=preparation_in_window)
    end = start + timedelta(seconds=duration_s)
    radar = profile["radar"]
    quality, noise = assess_radar(
        range_au=window.min_range_au,
        duration_s=duration_s,
        radar=radar,
        physical=physical,
    )
    cost = estimate_energy(duration_s, setup_s, radar)
    prior = covariance_from_prior(target.get("covariance", {}))
    if target.get("covariance_status") == UNKNOWN or prior is None or noise is None:
        gain = None
        g_status = UNKNOWN
        g_reason = "轨道协方差或测量噪声不足"
    else:
        gain = compute_gain(prior, noise)
        g_status = gain.status
        g_reason = gain.reason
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
    feasibility = _quality_status_to_feasibility(quality["status"])
    if nominal:
        feasibility = NOMINAL
    if gain is not None and gain.status == KNOWN and feasibility == QUALIFIED:
        ranking_mode = UTILITY
    elif feasibility in {QUALIFIED, NOMINAL}:
        ranking_mode = FEASIBILITY_URGENCY
    else:
        ranking_mode = INFORMATION_NEEDED
    proposal_id = stable_id(
        "prop",
        workspace_id,
        catalog_version_id or "",
        event_id or "",
        target["id"],
        iso(window.start),
        duration_s,
    )
    assumptions = list(quality.get("assumptions", []))
    assumptions.extend(
        [
            "年度/事件窗口来自合成二体星历，仅用于工作区联调",
            "G 为二维距离—距离率局部高斯信息增益，不是探测概率或撞击风险",
        ]
    )
    if target.get("source") == "synthetic":
        assumptions.append("目标轨道与物理参数为 simulation 合成值")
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
        "opportunity_id": stable_id("opp", target["id"], iso(window.start), iso(window.end)),
        "version": 1,
        "method": window.method,
        "duration_s": duration_s,
        "setup_seconds": setup_s,
        "setup_scope": setup_scope,
        "start_utc": iso(start),
        "end_utc": iso(end),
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
        "expires_at": iso(window.end),
        "status": ACTIVE,
    }


def rank_proposals(proposals: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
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

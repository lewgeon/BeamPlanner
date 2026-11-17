from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone
from typing import Any

from .gain import compute_gain, covariance_from_prior
from .models import Window
from .quality import estimate_energy, evaluate_quality, measurement_covariance
from .utils import iso, parse_iso, stable_id
from .utility import compute_utility


def _setup_seconds(profile: dict[str, Any]) -> int:
    return int(profile.get("constraints", {}).get("setup_seconds", 600))


def setup_plan(profile: dict[str, Any], target: dict[str, Any]) -> tuple[int, str]:
    """返回本次观测的准备时长与准备口径。

    `pre` 口径要求设备配置显式启用，且目标协方差状态为 known、协方差非空；
    其余情况一律回退到窗口内准备，保证旧 profile 与星历不足的目标行为不变。

    Args:
        profile: 设备配置，缺少 constraints 或 setup_scope 时按窗口内准备。
        target: 目标档案，读取 covariance_status 与 covariance。

    Returns:
        (准备时长秒数, "pre" 或 "window")。
    """
    constraints = profile.get("constraints") or {}
    covariance = target.get("covariance")
    if (
        constraints.get("setup_scope") == "pre"
        and target.get("covariance_status") == "known"
        and isinstance(covariance, dict)
        and covariance
    ):
        return _setup_seconds(profile), "pre"
    return _setup_seconds(profile), "window"


def _quality_status_to_feasibility(status: str) -> str:
    if status == "qualified":
        return "qualified"
    if status in {"insufficient", "unknown"}:
        return "nominal"
    return "unknown"


def build_proposal(
    *,
    workspace_id: str,
    profile: dict[str, Any],
    target: dict[str, Any],
    window: Window,
    duration_s: int,
    catalog_version_id: str | None,
    event_id: str | None = None,
    now: datetime,
    nominal: bool = False,
) -> dict[str, Any] | None:
    if duration_s > int(profile.get("constraints", {}).get("max_continuous_seconds", 3600)):
        return None
    setup_s, setup_scope = setup_plan(profile, target)
    available_s = (window.end - window.start).total_seconds()
    if setup_scope == "pre":
        if available_s < duration_s:
            return None
        start = window.start
    else:
        if available_s < duration_s + setup_s:
            return None
        start = window.start + timedelta(seconds=setup_s)
    end = start + timedelta(seconds=duration_s)
    if end > window.end:
        return None
    radar = profile["radar"]
    physical = target.get("physical", {})
    quality = evaluate_quality(
        range_au=window.min_range_au,
        duration_s=duration_s,
        radar=radar,
        physical=physical,
    )
    cost = estimate_energy(duration_s, setup_s, radar)
    snr_linear = (
        10 ** (quality["snr_db"] / 10.0) if quality.get("snr_db") is not None else 0.0
    )
    noise = measurement_covariance(snr_linear, duration_s, radar)
    prior = covariance_from_prior(target.get("covariance", {}))
    if target.get("covariance_status") == "unknown" or prior is None or noise is None:
        gain = None
        g_status = "unknown"
        g_reason = "轨道协方差或测量噪声不足"
    else:
        gain = compute_gain(prior, noise)
        g_status = gain.status
        g_reason = gain.reason
    remaining = (window.end - now).total_seconds()
    utility = compute_utility(
        g_nats=gain.g_nats if gain and gain.status == "known" else None,
        g_status=g_status,
        remaining_seconds=remaining,
        duration_s=duration_s,
        setup_s=setup_s,
        policy=profile["policy"],
        energy_kwh=cost.get("energy_kwh"),
        money_cost=cost.get("money"),
    )
    feasibility = _quality_status_to_feasibility(quality["status"])
    if nominal:
        feasibility = "nominal"
    if gain is not None and gain.status == "known" and feasibility == "qualified":
        ranking_mode = "utility"
    elif feasibility in {"qualified", "nominal"}:
        ranking_mode = "feasibility_urgency"
    else:
        ranking_mode = "information_needed"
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
        "status": "active",
    }


def rank_proposals(proposals: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    def deadline(item: dict[str, Any]) -> datetime:
        try:
            return parse_iso(item.get("expires_at") or "")
        except (TypeError, ValueError, AttributeError, OverflowError):
            return datetime.max.replace(tzinfo=timezone.utc)

    utility = [item for item in proposals if item.get("ranking_mode") == "utility"]
    feasibility = [
        item for item in proposals if item.get("ranking_mode") == "feasibility_urgency"
    ]
    info = [
        item for item in proposals if item.get("ranking_mode") == "information_needed"
    ]
    utility.sort(key=lambda item: (item.get("u_value") is None, -(item.get("u_value") or 0),
                                   item["target_id"], item["duration_s"], item["id"]))
    feasibility.sort(
        key=lambda item: (
            deadline(item),
            -int(item.get("duration_s", 0)),
            item["target_id"],
            item["id"],
        )
    )
    info.sort(key=lambda item: (deadline(item), item["target_id"], item["id"]))
    return {"utility": utility, "feasibility_urgency": feasibility, "information_needed": info}

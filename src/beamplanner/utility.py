from __future__ import annotations

from typing import Any

from .models import UtilityResult
from .utils import clamp, f_bounded


def validate_policy(policy: dict[str, Any]) -> None:
    weights = policy.get("weights", {})
    required = ("w_g", "w_u", "w_t", "w_e", "w_c")
    for key in required:
        value = float(weights.get(key, 0.0))
        if value < 0:
            raise ValueError(f"权重 {key} 不能为负")
    total = sum(float(weights.get(key, 0.0)) for key in required)
    if abs(total - 1.0) > 1e-6:
        raise ValueError("策略权重归一后总和必须为 1")
    if float(weights.get("w_g", 0.0)) <= 0:
        raise ValueError("正常收益策略要求 w_g > 0")
    refs = policy.get("refs", {})
    for key in ("g_ref_nats", "t_ref_seconds", "e_ref_kwh", "c_ref_money"):
        if float(refs.get(key, 0.0)) <= 0:
            raise ValueError(f"参考量 {key} 必须大于零")


def compute_utility(
    *,
    g_nats: float | None,
    g_status: str,
    remaining_seconds: float,
    duration_s: int,
    setup_s: int,
    policy: dict[str, Any],
    energy_kwh: float | None = None,
    money_cost: float | None = None,
) -> UtilityResult:
    validate_policy(policy)
    weights = policy["weights"]
    if g_status != "known" or g_nats is None:
        return UtilityResult(
            value=None,
            status="unknown",
            components={},
            unknown=["G 不可用，不能进入收益量化轨"],
            policy_version=policy.get("version", ""),
        )
    g_norm = f_bounded(g_nats / float(policy["refs"]["g_ref_nats"]))
    h_norm = 1.0 / (1.0 + max(0.0, remaining_seconds) / 86400.0)
    t_norm = f_bounded((duration_s + setup_s) / float(policy["refs"]["t_ref_seconds"]))
    unknown: list[str] = []
    e_norm = None
    c_norm = None
    if float(weights.get("w_e", 0.0)) > 0:
        if energy_kwh is None:
            unknown.append("能耗未知")
        else:
            e_norm = f_bounded(energy_kwh / float(policy["refs"]["e_ref_kwh"]))
    if float(weights.get("w_c", 0.0)) > 0:
        if money_cost is None:
            unknown.append("费用未知")
        else:
            c_norm = f_bounded(money_cost / float(policy["refs"]["c_ref_money"]))
    if unknown:
        return UtilityResult(
            value=None,
            status="unknown",
            components={},
            unknown=unknown,
            policy_version=policy.get("version", ""),
        )
    value = (
        float(weights["w_g"]) * g_norm
        + float(weights["w_u"]) * h_norm
        - float(weights["w_t"]) * t_norm
    )
    components = {
        "G_norm": g_norm,
        "H_norm": h_norm,
        "T_norm": t_norm,
        "contribution_g": float(weights["w_g"]) * g_norm,
        "contribution_u": float(weights["w_u"]) * h_norm,
        "contribution_t": -float(weights["w_t"]) * t_norm,
    }
    if e_norm is not None:
        value -= float(weights["w_e"]) * e_norm
        components["E_norm"] = e_norm
        components["contribution_e"] = -float(weights["w_e"]) * e_norm
    if c_norm is not None:
        value -= float(weights["w_c"]) * c_norm
        components["C_norm"] = c_norm
        components["contribution_c"] = -float(weights["w_c"]) * c_norm
    return UtilityResult(
        value=value,
        status="known",
        components=components,
        policy_version=policy.get("version", ""),
    )


def rank_feasibility(proposal: dict[str, Any]) -> tuple[str, float, float, str]:
    return (
        proposal["expires_at"] or "",
        -float(proposal.get("duration_s", 0)),
        proposal["target_id"],
        proposal["id"],
    )


def normalized_rank_value(value: float | None) -> float:
    return clamp(value if value is not None else -1.0, -2.0, 2.0)
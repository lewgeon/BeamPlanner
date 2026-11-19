from __future__ import annotations

import math
from dataclasses import dataclass

from beamplanner_status import KNOWN, UNKNOWN
from .models import UtilityResult
from .utils import f_bounded


@dataclass(frozen=True)
class UtilityPolicy:
    version: str
    weights: dict[str, float]
    refs: dict[str, float]


def prepare_policy(policy: object) -> UtilityPolicy:
    if not isinstance(policy, dict):
        raise ValueError("请填写效用策略配置（policy）")

    def numbers(section: str, keys: tuple[str, ...], label: str) -> dict[str, float]:
        raw = policy.get(section)
        if not isinstance(raw, dict):
            raise ValueError(f"请填写{label}配置（policy.{section}）")
        values = {}
        for key in keys:
            if key not in raw:
                raise ValueError(f"缺少{label} {key}")
            value = raw[key]
            if type(value) not in (int, float) or not math.isfinite(value):
                raise ValueError(f"{label} {key} 需要有限数值")
            values[key] = float(value)
        return values

    weights = numbers("weights", ("w_g", "w_u", "w_t", "w_e", "w_c"), "权重")
    for key, value in weights.items():
        if value < 0:
            raise ValueError(f"权重 {key} 不能为负")
    if abs(sum(weights.values()) - 1.0) > 1e-6:
        raise ValueError("策略权重归一后总和必须为 1")
    if weights["w_g"] <= 0:
        raise ValueError("正常收益策略要求 w_g > 0")
    refs = numbers("refs", ("g_ref_nats", "t_ref_seconds", "e_ref_kwh", "c_ref_money"), "参考量")
    for key, value in refs.items():
        if value <= 0:
            raise ValueError(f"参考量 {key} 必须大于零")
    version = policy.get("version")
    if not isinstance(version, str) or not version.strip():
        raise ValueError("请填写策略版本（policy.version）")
    return UtilityPolicy(version, weights, refs)


def compute_utility(
    *,
    g_nats: float | None,
    g_status: str,
    remaining_seconds: float,
    duration_s: int,
    setup_s: int,
    policy: UtilityPolicy,
    energy_kwh: float | None = None,
    money_cost: float | None = None,
) -> UtilityResult:
    weights = policy.weights
    if g_status != KNOWN or g_nats is None:
        return UtilityResult(
            value=None,
            status=UNKNOWN,
            components={},
            unknown=["G 不可用，不能进入收益量化轨"],
            policy_version=policy.version,
        )
    g_norm = f_bounded(g_nats / policy.refs["g_ref_nats"])
    h_norm = 1.0 / (1.0 + max(0.0, remaining_seconds) / 86400.0)
    t_norm = f_bounded((duration_s + setup_s) / policy.refs["t_ref_seconds"])
    unknown: list[str] = []
    e_norm = None
    c_norm = None
    if weights["w_e"] > 0:
        if energy_kwh is None:
            unknown.append("能耗未知")
        else:
            e_norm = f_bounded(energy_kwh / policy.refs["e_ref_kwh"])
    if weights["w_c"] > 0:
        if money_cost is None:
            unknown.append("费用未知")
        else:
            c_norm = f_bounded(money_cost / policy.refs["c_ref_money"])
    if unknown:
        return UtilityResult(
            value=None,
            status=UNKNOWN,
            components={},
            unknown=unknown,
            policy_version=policy.version,
        )
    value = (
        weights["w_g"] * g_norm
        + weights["w_u"] * h_norm
        - weights["w_t"] * t_norm
    )
    components = {
        "G_norm": g_norm,
        "H_norm": h_norm,
        "T_norm": t_norm,
        "contribution_g": weights["w_g"] * g_norm,
        "contribution_u": weights["w_u"] * h_norm,
        "contribution_t": -weights["w_t"] * t_norm,
    }
    if e_norm is not None:
        value -= weights["w_e"] * e_norm
        components["E_norm"] = e_norm
        components["contribution_e"] = -weights["w_e"] * e_norm
    if c_norm is not None:
        value -= weights["w_c"] * c_norm
        components["C_norm"] = c_norm
        components["contribution_c"] = -weights["w_c"] * c_norm
    return UtilityResult(
        value=value,
        status=KNOWN,
        components=components,
        policy_version=policy.version,
    )

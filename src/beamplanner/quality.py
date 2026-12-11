from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any
from beamplanner_status import INSUFFICIENT, QUALIFIED, UNKNOWN

SPEED_OF_LIGHT = 299_792_458.0
BOLTZMANN = 1.380649e-23
AU_METERS = 149_597_870_700.0


@dataclass(frozen=True)
class TargetPhysical:
    diameter_km: float | None
    albedo: float | None

    @property
    def usable_for_event(self) -> bool:
        return (self.diameter_km is not None and self.diameter_km > 0
                and self.albedo is not None and 0 < self.albedo <= 1)


def prepare_physical(physical: dict[str, Any]) -> TargetPhysical:
    def number(key: str) -> float | None:
        raw = physical.get(key)
        if raw is None:
            return None
        try:
            value = float(raw)
        except (TypeError, ValueError, OverflowError):
            return None
        return value if math.isfinite(value) else None

    return TargetPhysical(number("diameter_km"), number("albedo"))


def _rcs_m2(physical: TargetPhysical) -> tuple[float | None, list[str]]:
    if physical.diameter_km is None or physical.diameter_km == 0:
        return None, ["目标直径未知"]
    if physical.albedo is None:
        return None, ["目标反照率未知"]
    diameter_m = physical.diameter_km * 1000.0
    area = math.pi * (diameter_m / 2.0) ** 2
    return area * physical.albedo, []


def _snr_db(
    range_au: float,
    duration_s: int,
    radar: dict[str, Any],
    physical: TargetPhysical,
) -> tuple[float | None, list[str], list[str]]:
    rcs, missing = _rcs_m2(physical)
    if rcs is None:
        return None, [], missing
    if range_au <= 0 or duration_s <= 0:
        return None, [], ["距离或时长无效"]
    frequency = radar["frequency_hz"]
    wavelength = SPEED_OF_LIGHT / frequency
    range_m = range_au * AU_METERS
    tx_power = radar["tx_power_w"]
    tx_gain = 10 ** (radar["tx_gain_db"] / 10.0)
    rx_gain = 10 ** (radar["rx_gain_db"] / 10.0)
    system_temp = radar["system_temperature_k"]
    loss = 10 ** (radar["loss_db"] / 10.0)
    received = (
        tx_power
        * tx_gain
        * rx_gain
        * wavelength**2
        * rcs
        / ((4.0 * math.pi) ** 3 * range_m**4 * loss)
    )
    snr_linear = received * duration_s / (BOLTZMANN * system_temp)
    if snr_linear <= 0:
        return None, [], ["SNR 非正"]
    assumptions = [
        f"单站雷达方程，频率 {frequency / 1e9:.3f} GHz",
        "相干积累假设：相位对齐、无运动补偿损失、无相干时间限制",
        f"距离 {range_au:.3f} AU 来自合成星历；非真实观测",
    ]
    return 10.0 * math.log10(snr_linear), assumptions, missing


def _measurement_covariance(
    snr_linear: float,
    duration_s: int,
    radar: dict[str, Any],
) -> list[list[float]] | None:
    if snr_linear <= 0 or duration_s <= 0:
        return None
    frequency = radar["frequency_hz"]
    wavelength = SPEED_OF_LIGHT / frequency
    bandwidth = radar["bandwidth_hz"]
    sigma_range = SPEED_OF_LIGHT / (2.0 * bandwidth * math.sqrt(2.0 * snr_linear))
    sigma_rate = wavelength / (2.0 * duration_s * math.sqrt(2.0 * snr_linear))
    if sigma_range <= 0 or sigma_rate <= 0:
        return None
    return [[sigma_range**2, 0.0], [0.0, sigma_rate**2]]


def radar_measurement_covariance(snr_db: float | None, duration_s: int,
                                 radar: dict[str, Any]) -> list[list[float]] | None:
    if snr_db is None or not math.isfinite(snr_db):
        return None
    return _measurement_covariance(10 ** (snr_db / 10.0), duration_s, radar)


def assess_radar(
    *,
    range_au: float,
    duration_s: int,
    radar: dict[str, Any],
    physical: TargetPhysical,
) -> tuple[dict[str, Any], list[list[float]] | None]:
    snr, assumptions, missing = _snr_db(range_au, duration_s, radar, physical)
    min_snr = radar["min_snr_db"]
    status = UNKNOWN
    reported_snr = None
    covariance = None
    if snr is not None:
        status = QUALIFIED if snr >= min_snr else INSUFFICIENT
        reported_snr = round(snr, 2)
        covariance = radar_measurement_covariance(reported_snr, duration_s, radar)
    quality = {
        "status": status,
        "snr_db": reported_snr,
        "min_snr_db": min_snr,
        "assumptions": assumptions,
        "missing": missing,
        "model": "simulation_link_budget_v0.2",
    }
    return quality, covariance


def estimate_energy(
    duration_s: int,
    setup_s: int,
    radar: dict[str, Any],
) -> dict[str, Any]:
    power_kw = radar.get("site_power_kw")
    tariff = radar.get("electricity_price_per_kwh")
    if power_kw is None:
        return {"status": UNKNOWN, "reason": "缺少整机用电功率模型", "energy_kwh": None, "money": None}
    hours = (duration_s + setup_s) / 3600.0
    energy = float(power_kw) * hours
    money = energy * float(tariff) if tariff is not None else None
    return {
        "status": "estimated" if money is not None else "partial",
        "energy_kwh": round(energy, 3),
        "money": round(money, 2) if money is not None else None,
        "power_kw": float(power_kw),
        "tariff": tariff,
        "assumption": "整机功率为仿真假设；不是射频发射功率，也不是真实电费",
    }

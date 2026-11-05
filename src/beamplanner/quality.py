from __future__ import annotations

import math
from typing import Any

SPEED_OF_LIGHT = 299_792_458.0
BOLTZMANN = 1.380649e-23
AU_METERS = 149_597_870_700.0


def rcs_m2(physical: dict[str, Any]) -> tuple[float | None, list[str]]:
    diameter_km = physical.get("diameter_km")
    albedo = physical.get("albedo")
    if not diameter_km:
        return None, ["目标直径未知"]
    if albedo is None:
        return None, ["目标反照率未知"]
    diameter_m = float(diameter_km) * 1000.0
    area = math.pi * (diameter_m / 2.0) ** 2
    return area * float(albedo), []


def snr_db(
    range_au: float,
    duration_s: int,
    radar: dict[str, Any],
    physical: dict[str, Any],
) -> tuple[float | None, list[str], list[str]]:
    rcs, missing = rcs_m2(physical)
    if rcs is None:
        return None, [], missing
    if range_au <= 0 or duration_s <= 0:
        return None, [], ["距离或时长无效"]
    frequency = float(radar["frequency_hz"])
    wavelength = SPEED_OF_LIGHT / frequency
    range_m = range_au * AU_METERS
    tx_power = float(radar["tx_power_w"])
    tx_gain = 10 ** (float(radar["tx_gain_db"]) / 10.0)
    rx_gain = 10 ** (float(radar["rx_gain_db"]) / 10.0)
    system_temp = float(radar["system_temperature_k"])
    loss = 10 ** (float(radar.get("loss_db", 0.0)) / 10.0)
    received = (
        tx_power
        * tx_gain
        * rx_gain
        * wavelength**2
        * rcs
        / ((4.0 * math.pi) ** 3 * range_m**4 * loss)
    )
    snr_linear = received * float(duration_s) / (BOLTZMANN * system_temp)
    if snr_linear <= 0:
        return None, [], ["SNR 非正"]
    assumptions = [
        f"单站雷达方程，频率 {frequency / 1e9:.3f} GHz",
        "相干积累假设：相位对齐、无运动补偿损失、无相干时间限制",
        f"距离 {range_au:.3f} AU 来自合成星历；非真实观测",
    ]
    return 10.0 * math.log10(snr_linear), assumptions, missing


def measurement_covariance(
    snr_linear: float,
    duration_s: int,
    radar: dict[str, Any],
) -> list[list[float]] | None:
    if snr_linear <= 0 or duration_s <= 0:
        return None
    frequency = float(radar["frequency_hz"])
    wavelength = SPEED_OF_LIGHT / frequency
    bandwidth = float(radar["bandwidth_hz"])
    sigma_range = SPEED_OF_LIGHT / (2.0 * bandwidth * math.sqrt(2.0 * snr_linear))
    sigma_rate = wavelength / (2.0 * float(duration_s) * math.sqrt(2.0 * snr_linear))
    if sigma_range <= 0 or sigma_rate <= 0:
        return None
    return [[sigma_range**2, 0.0], [0.0, sigma_rate**2]]


def evaluate_quality(
    *,
    range_au: float,
    duration_s: int,
    radar: dict[str, Any],
    physical: dict[str, Any],
) -> dict[str, Any]:
    snr, assumptions, missing = snr_db(range_au, duration_s, radar, physical)
    min_snr = float(radar.get("min_snr_db", 12.0))
    if snr is None:
        return {
            "status": "unknown",
            "snr_db": None,
            "min_snr_db": min_snr,
            "assumptions": assumptions,
            "missing": missing,
            "model": "simulation_link_budget_v0.2",
        }
    status = "qualified" if snr >= min_snr else "insufficient"
    return {
        "status": status,
        "snr_db": round(snr, 2),
        "min_snr_db": min_snr,
        "assumptions": assumptions,
        "missing": missing,
        "model": "simulation_link_budget_v0.2",
    }


def estimate_energy(
    duration_s: int,
    setup_s: int,
    equipment: dict[str, Any],
) -> dict[str, Any]:
    power_kw = equipment.get("site_power_kw")
    tariff = equipment.get("electricity_price_per_kwh")
    if power_kw is None:
        return {"status": "unknown", "reason": "缺少整机用电功率模型", "energy_kwh": None, "money": None}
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
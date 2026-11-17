from __future__ import annotations

from datetime import datetime
from typing import Any

from .ephemeris import coarse_windows, refine_window
from .models import Window
from .proposals import setup_plan
from .utils import iso, utcnow

_ORBIT_KEYS = ("a_au", "e", "i_deg", "raan_deg", "argp_deg", "mean_anomaly_deg")
_SHORTEST_PROPOSAL_SECONDS = 300


def _require_orbit(target: dict[str, Any]) -> None:
    """
    校验目标轨道根数是否齐全且处于可计算范围。
    """
    elements = target.get("elements")
    if not isinstance(elements, dict) or not elements:
        raise ValueError("目标缺少轨道根数：elements 为空")
    missing = [key for key in _ORBIT_KEYS if key not in elements]
    if missing:
        raise ValueError("目标缺少轨道根数：" + "、".join(missing))
    try:
        semi_major = float(elements["a_au"])
        eccentricity = float(elements["e"])
    except (TypeError, ValueError):
        raise ValueError("目标轨道根数无效：a_au 与 e 需为数值") from None
    if semi_major <= 0 or not 0 <= eccentricity < 1:
        raise ValueError("目标轨道根数无效：a_au 需大于 0，e 需在 [0, 1) 内")


def _require_physical(target: dict[str, Any]) -> None:
    """
    校验目标物理参数是否可用于雷达截面积与收益计算。
    """
    physical = target.get("physical")
    if not isinstance(physical, dict) or not physical:
        raise ValueError("目标缺少物理参数：physical 为空")
    try:
        diameter = float(physical["diameter_km"])
        albedo = float(physical["albedo"])
    except (KeyError, TypeError, ValueError):
        raise ValueError("目标缺少有效直径或反照率：diameter_km、albedo") from None
    if diameter <= 0 or not 0 < albedo <= 1:
        raise ValueError("目标物理参数无效：diameter_km 需大于 0，albedo 需在 (0, 1] 内")


def _duration_floor(profile: dict[str, Any]) -> tuple[int, int]:
    """从设备约束中取出准备时长与最短积分时长。

    setup_seconds: 每次开机准备时间
    floor_seconds: 取设备连续观测上限与方案候选最短时长（_SHORTEST_PROPOSAL_SECONDS）的较小值，避免把不可能达成的时长当成窗口门槛。完整可行性仍由方案层按 300/900/1800 逐档尝试。

    Args:
        profile: 设备配置，constraints 中须含 setup_seconds 与 max_continuous_seconds。

    Returns:
        (准备时长秒数, 最短积分时长秒数)。

    Raises:
        ValueError: constraints 缺失、两个字段缺失或不是整数，或 setup_seconds 为负、max_continuous_seconds 不为正。
    """
    constraints = profile.get("constraints") or {}
    try:
        setup_seconds = int(constraints["setup_seconds"])
        max_continuous = int(constraints["max_continuous_seconds"])
    except (KeyError, TypeError, ValueError):
        raise ValueError("设备配置缺少 setup_seconds 或 max_continuous_seconds") from None
    if setup_seconds < 0 or max_continuous <= 0:
        raise ValueError("设备配置的 setup_seconds 或 max_continuous_seconds 取值无效")
    return setup_seconds, min(_SHORTEST_PROPOSAL_SECONDS, max_continuous)


def _best_window(windows: list[Window]) -> Window:
    return max(
        windows,
        key=lambda window: (
            window.max_elevation_deg,
            -window.min_range_au,
            -window.start.timestamp(),
        ),
    )


def build_event_from_target(
    target: dict[str, Any],
    profile: dict[str, Any],
    start: datetime,
    end: datetime,
    *,
    coarse_step_s: int = 3600,
    refine_step_s: int = 60,
    source: str = "virtual-demo",
) -> dict[str, Any]:
    """用合成二体星历把一个目标构造成可注入的新发现事件。

    先按粗筛步长找出区间内的可见窗口，再按最大仰角、最小距离、最早开始选出一个窗口并细化，最后组装成 ingest_event 可接受的事件字典。
    窗口数值全部来自计算，不接受调用方手写。

    Args:
        target: 目标字典，须含 id、elements 与 physical。
        profile: 当前工作区的设备配置，须含 station 与 constraints。
        start: 搜索区间起点。
        end: 搜索区间终点。
        coarse_step_s: 粗筛步长（秒）。
        refine_step_s: 细化步长（秒）。
        source: 事件来源标识，写入事件快照。

    Returns:
        事件字典，含 key、target、reference_station、nominal_window 与时间戳。

    Raises:
        ValueError: 目标资料不足、区间无效、无可见窗口，或窗口短于当前准备口径所需的最短时长。
    """
    if end <= start:
        raise ValueError("搜索区间无效：end 必须晚于 start")
    if not target.get("id"):
        raise ValueError("目标缺少 id")
    if coarse_step_s <= 0 or refine_step_s <= 0:
        raise ValueError("粗筛与细化步长必须为正整数")
    _require_orbit(target)
    _require_physical(target)
    _, floor_seconds = _duration_floor(profile)
    setup_seconds, setup_scope = setup_plan(profile, target)
    required_seconds = (
        floor_seconds if setup_scope == "pre" else setup_seconds + floor_seconds
    )

    windows = coarse_windows(target, profile, start, end, coarse_step_s)
    if not windows:
        raise ValueError(
            f"{target.get('name') or target['id']} 在 {iso(start)} 至 {iso(end)} 内没有可见窗口；"
            "可扩大搜索区间，或检查设备最低仰角与最大测距"
        )
    window = refine_window(_best_window(windows), target, profile, start, end, refine_step_s)
    available_seconds = int((window.end - window.start).total_seconds())
    if available_seconds < required_seconds:
        scope_text = "窗口前准备" if setup_scope == "pre" else "窗口内准备"
        raise ValueError(
            f"按{scope_text}口径，最长可见窗口只有 {available_seconds} 秒，"
            f"不足 {required_seconds} 秒"
        )

    station = profile.get("station") or {}
    try:
        reference = {
            "latitude_deg": float(station["latitude_deg"]),
            "longitude_deg": float(station["longitude_deg"]),
            "altitude_m": float(station.get("altitude_m", 0.0)),
        }
    except (KeyError, TypeError, ValueError):
        raise ValueError(
            "设备配置缺少有效站址：station 的 latitude_deg、longitude_deg、altitude_m"
        ) from None

    target_payload = dict(target)
    target_payload.setdefault("canonical_id", target_payload["id"])
    target_payload.setdefault("name", target_payload["id"])
    target_payload.setdefault("source", "synthetic")
    target_payload["is_synthetic"] = True
    now = iso(utcnow())
    return {
        "key": f"virtual-{target['id']}",
        "event_type": "new_discovery",
        "event_version": 1,
        "source": source,
        "target": target_payload,
        "reference_station": reference,
        "nominal_window": {
            "start_utc": iso(window.start),
            "end_utc": iso(window.end),
            "distance_au": round(window.min_range_au, 6),
            "max_elevation_deg": round(window.max_elevation_deg, 3),
            "step_s": coarse_step_s,
            "source": "computed",
        },
        "discovered_at": now,
        "published_at": now,
        "fetched_at": now,
        "license": "团队合成虚拟目标",
        "notes": "由合成二体星历计算的单个演示目标；不是真实发现",
        "data_nature": "simulation",
    }
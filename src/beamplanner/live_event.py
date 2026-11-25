from __future__ import annotations

from datetime import datetime
from typing import Any

from .ephemeris import coarse_windows, refine_window
from .models import Window, target_label
from .proposals import setup_plan
from .quality import prepare_physical
from .utils import iso, utcnow

_ORBIT_KEYS = ("a_au", "e", "i_deg", "raan_deg", "argp_deg", "mean_anomaly_deg")
_SHORTEST_PROPOSAL_SECONDS = 300


def _require_orbit(target: dict[str, Any]) -> None:
    """
    校验目标轨道根数是否齐全且处于可计算范围。
    无返回值，发现问题时直接报错。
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
    无返回值，发现问题时直接报错。
    """
    physical = target.get("physical")
    if not isinstance(physical, dict) or not physical:
        raise ValueError("目标缺少物理参数：physical 为空")
    if not prepare_physical(physical).usable_for_event:
        raise ValueError("目标物理参数无效：diameter_km 需大于 0，albedo 需在 (0, 1] 内")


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
    """算出目标在指定区间内的最佳可观测窗口，并组装成一条「新发现事件」。

    “事件”在这里是 events 表的一行，表示“把这个目标列为待观测对象”：它带上
    目标资料、最佳窗口和发现时间，供事件页展示、生成候选方案和发通知。窗口
    数值全部来自星历计算，不接受调用方手写。

    先粗筛出区间内所有可见窗口，取仰角最高、其次距离最近、再次开始最早的一个。
    找到相交的细化段时采用细化起止，否则采用原粗筛窗口。

    Args:
        target: 目标资料，须含 id、轨道根数 elements 和物理参数 physical。
        profile: 设备配置，须含站址 station 和观测约束 constraints。
        start: 搜索区间的起点。
        end: 搜索区间的终点。
        coarse_step_s: 粗筛步长（秒）。
        refine_step_s: 细化步长（秒）。
        source: 事件来源标识。

    Returns:
        可直接交给 ingest_event 的事件字典，含目标、最佳窗口和时间戳。

    Raises:
        ValueError: 目标资料不足、区间无效、没有可见窗口，或窗口短于准备时间和
            最短观测时长的要求。
    """
    if end <= start:
        raise ValueError("搜索区间无效：end 必须晚于 start")
    if not target.get("id"):
        raise ValueError("目标缺少 id")
    if coarse_step_s <= 0 or refine_step_s <= 0:
        raise ValueError("粗筛与细化步长必须为正整数")
    _require_orbit(target)
    _require_physical(target)
    try:
        max_continuous_seconds = profile["constraints"]["max_continuous_seconds"]
        setup_seconds, setup_scope = setup_plan(profile, target)
        if setup_seconds < 0 or max_continuous_seconds <= 0:
            raise ValueError("设备配置的准备时间或连续观测上限取值无效")
    except KeyError as exc:
        raise ValueError(f"设备配置缺少观测约束：{exc.args[0]}") from None
    except TypeError as exc:
        raise ValueError("设备配置的准备时间和连续观测上限需要整数秒") from exc
    floor_seconds = min(_SHORTEST_PROPOSAL_SECONDS, max_continuous_seconds)
    required_seconds = (
        floor_seconds if setup_scope == "pre" else setup_seconds + floor_seconds
    )

    windows = coarse_windows(target, profile, start, end, coarse_step_s)
    if not windows:
        raise ValueError(
            f"{target_label(target.get('name'), target['id'])} 在 {iso(start)} 至 {iso(end)} 内没有可见窗口；"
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

    station = profile["station"]
    try:
        reference = {
            "latitude_deg": float(station["latitude_deg"]),
            "longitude_deg": float(station["longitude_deg"]),
            "altitude_m": station["altitude_m"],
        }
    except (KeyError, TypeError, ValueError):
        raise ValueError(
            "设备配置缺少有效站址：station 的 latitude_deg、longitude_deg、altitude_m"
        ) from None

    target_payload = dict(target)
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

from __future__ import annotations

import math
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

from .models import Window

AU_METERS = 149_597_870_700.0
EARTH_RADIUS_M = 6_371_000.0
OBLIQUITY = math.radians(23.4392911)
J2000 = datetime(2000, 1, 1, 12, tzinfo=timezone.utc)


def _kepler(m_rad: float, e: float) -> float:
    eccentric = m_rad
    for _ in range(8):
        eccentric -= (eccentric - e * math.sin(eccentric) - m_rad) / (1 - e * math.cos(eccentric))
    return eccentric


def _ecliptic_to_equatorial(vector: list[float]) -> list[float]:
    x, y, z = vector
    ce, se = math.cos(OBLIQUITY), math.sin(OBLIQUITY)
    return [x, y * ce - z * se, y * se + z * ce]


def earth_equatorial(value: datetime) -> list[float]:
    days = (value - J2000).total_seconds() / 86400.0
    mean_longitude = math.radians(100.464 + 0.98564736 * days)
    radius = 1.00014
    return _ecliptic_to_equatorial([radius * math.cos(mean_longitude), radius * math.sin(mean_longitude), 0.0])


def _station_parameters(profile: dict[str, Any]) -> tuple[float, float, float]:
    station = profile["station"]
    lat = math.radians(float(station["latitude_deg"]))
    lon = math.radians(float(station["longitude_deg"]))
    altitude = station["altitude_m"]
    return lat, lon, (EARTH_RADIUS_M + altitude) / AU_METERS


def station_equatorial(value: datetime, profile: dict[str, Any]) -> list[float]:
    return _station_position(value, *_station_parameters(profile))


def _station_position(value: datetime, lat: float, lon: float, radius: float) -> list[float]:
    days = (value - J2000).total_seconds() / 86400.0
    gmst = math.radians(280.46061837 + 360.98564736629 * days)
    theta = gmst + lon
    return [
        radius * math.cos(lat) * math.cos(theta),
        radius * math.cos(lat) * math.sin(theta),
        radius * math.sin(lat),
    ]


def _orbit_parameters(target: dict[str, Any]) -> tuple[float, ...] | None:
    elements = target.get("elements")
    try:
        a = float(elements["a_au"])
        e = float(elements["e"])
        inc = math.radians(float(elements["i_deg"]))
        raan = math.radians(float(elements["raan_deg"]))
        argp = math.radians(float(elements["argp_deg"]))
        m0 = math.radians(float(elements["mean_anomaly_deg"]))
    except (KeyError, TypeError, ValueError):
        return None
    if a <= 0 or e < 0 or e >= 1:
        return None
    period_days = 365.2568983 * a**1.5
    return a, e, inc, raan, argp, m0, period_days


def target_equatorial(value: datetime, target: dict[str, Any]) -> list[float] | None:
    orbit = _orbit_parameters(target)
    return None if orbit is None else _target_position(value, orbit)


def _target_position(value: datetime, orbit: tuple[float, ...]) -> list[float]:
    a, e, inc, raan, argp, m0, period_days = orbit
    days = (value - J2000).total_seconds() / 86400.0
    mean_anomaly = (m0 + 2.0 * math.pi * days / period_days) % (2.0 * math.pi)
    eccentric = _kepler(mean_anomaly, e)
    x = a * (math.cos(eccentric) - e)
    y = a * math.sqrt(1 - e * e) * math.sin(eccentric)
    cw, sw = math.cos(argp), math.sin(argp)
    x1, y1 = cw * x - sw * y, sw * x + cw * y
    co, so = math.cos(raan), math.sin(raan)
    ci, si = math.cos(inc), math.sin(inc)
    xe = co * x1 - so * y1 * ci
    ye = so * x1 + co * y1 * ci
    ze = y1 * si
    return _ecliptic_to_equatorial([xe, ye, ze])


def _sub(left: list[float], right: list[float]) -> list[float]:
    return [left[0] - right[0], left[1] - right[1], left[2] - right[2]]


def _dot(left: list[float], right: list[float]) -> float:
    return left[0] * right[0] + left[1] * right[1] + left[2] * right[2]


def _norm(value: list[float]) -> float:
    return math.sqrt(_dot(value, value))


def visibility(
    value: datetime,
    target: dict[str, Any],
    profile: dict[str, Any],
    *,
    earth: list[float] | None = None,
    station: list[float] | None = None,
) -> dict[str, Any] | None:
    target_position = target_equatorial(value, target)
    if target_position is None:
        return None
    earth_position = earth_equatorial(value) if earth is None else earth
    station_position = station_equatorial(value, profile) if station is None else station
    return _visibility(target_position, earth_position, station_position, profile["station"])


def _visibility(target_position: list[float], earth_position: list[float],
                station_position: list[float], station_section: dict[str, Any]) -> dict[str, Any] | None:
    topocentric = _sub(target_position, earth_position)
    topocentric = _sub(topocentric, station_position)
    range_au = _norm(topocentric)
    if range_au <= 0:
        return None
    up = _norm(station_position)
    altitude = math.degrees(math.asin(max(-1.0, min(1.0, _dot(topocentric, station_position) / (range_au * up)))))
    min_elevation_deg = station_section["min_elevation_deg"]
    max_range_au = station_section["max_range_au"]
    visible = altitude >= min_elevation_deg and range_au <= max_range_au
    return {"visible": visible, "altitude_deg": altitude, "range_au": range_au}


@dataclass
class VisibleSegments:
    start: datetime | None = None
    max_el: float = 0.0
    min_range: float = 0.0
    min_range_at: datetime | None = None
    segments: list[tuple[datetime, datetime, float, float, datetime | None]] = field(default_factory=list)

    def add(self, at: datetime, state: dict[str, Any] | None) -> None:
        if state is None or not state["visible"]:
            self.close(at)
        elif self.start is None:
            self.start = at
            self.max_el = state["altitude_deg"]
            self.min_range = state["range_au"]
            self.min_range_at = at
        else:
            self.max_el = max(self.max_el, state["altitude_deg"])
            if state["range_au"] < self.min_range:
                self.min_range = state["range_au"]
                self.min_range_at = at

    def close(self, at: datetime) -> None:
        if self.start is not None:
            self.segments.append((self.start, at, self.max_el, self.min_range, self.min_range_at))
            self.start = None


def _times(start: datetime, end: datetime, step_s: int) -> Iterator[datetime]:
    count = int((end - start).total_seconds() // step_s)
    for index in range(count + 1):
        yield start + timedelta(seconds=index * step_s)


def _scan_segments(
    targets: list[dict[str, Any]],
    profile: dict[str, Any],
    start: datetime,
    end: datetime,
    step_s: int
) -> list[VisibleSegments]:
    """在 start 到 end 这段时间区间内使用固定步长进行采样，逐点判断多个目标是否可见
    【注意】此时的“可见”判据比较弱，只要在最低仰角之上、最远距离以内就算可见，尚未观测策略对距离的影响
    地球与台站位置在每个采样时刻只计算一次，供全部可用目标共用；轨道无法解析的目标保留空累加器，不参与扫描也不抛错。末尾仍可见的段延伸到 end。

    Args:
        targets: 目标档案列表，每个目标需提供可解析的轨道根数。
        profile: 设备配置，使用 station 提供站址与可见性阈值。
        start: 扫描起点。
        end: 扫描终点。
        step_s: 粗筛步长（秒）。

    Returns:
        与 targets 顺序一致的可见段累加器列表；没有可用轨道时全部为空。
    """

    tracks = [VisibleSegments() for _ in targets]
    active = [(orbit, track) for target, track in zip(targets, tracks)
              if (orbit := _orbit_parameters(target)) is not None]
    if active:
        station = profile["station"]
        station_parameters = _station_parameters(profile)
        for value in _times(start, end, step_s):
            earth = earth_equatorial(value)
            position = _station_position(value, *station_parameters)
            for orbit, track in active:
                track.add(value, _visibility(_target_position(value, orbit), earth, position, station))
        for _, track in active:
            track.close(end)
    return tracks


def coarse_windows_for_targets(
    targets: list[dict[str, Any]],
    profile: dict[str, Any],
    start: datetime,
    end: datetime,
    step_s: int
) -> list[list[Window]]:
    """
    输入与 _scan_segments() 相同，核心功能就是调用 _scan_segments()，不过对输出做了格式化
    _scan_segments()输出为 VisibleSegments 对象，coarse_windows_for_targets() 将段转化为 Window 对象，同时过滤零长度段
    """
    return [
        [Window(first, last, elevation, distance, step_s, min_range_at=min_range_at)
         for first, last, elevation, distance, min_range_at in track.segments if last > first]
        for track in _scan_segments(targets, profile, start, end, step_s)
    ]


def coarse_windows(
    target: dict[str, Any],
    profile: dict[str, Any],
    start: datetime,
    end: datetime,
    step_s: int = 3600,
) -> list[Window]:
    """
    coarse_windows_for_targets() 要求输入的 targets 和输出的结果都是列表
    为了复用这个逻辑，coarse_windows() 将 target 包成单元素列表，再对结果取[0]
    """
    return coarse_windows_for_targets([target], profile, start, end, step_s)[0]


def refine_window_bounds(
    window: Window, target: dict[str, Any], profile: dict[str, Any],
    scan_start: datetime, scan_end: datetime, step_s: int,
) -> tuple[datetime, datetime]:
    """在相邻的粗筛采样点之间查找靠窗口内侧的可见边界。"""
    coarse_step = timedelta(seconds=window.coarse_step_s)
    fine_step = timedelta(seconds=step_s)
    tick = timedelta(microseconds=1)

    def visible(at: datetime) -> bool:
        state = visibility(at, target, profile)
        return state is not None and state["visible"]

    def transition(inside: datetime, outside: datetime, direction: int) -> datetime:
        lo, hi = 0, (abs(outside - inside) + fine_step - tick) // fine_step
        while hi - lo > 1:
            mid = (lo + hi) // 2
            if visible(inside + direction * mid * fine_step):
                lo = mid
            else:
                hi = mid
        return inside + direction * lo * fine_step

    start, end = window.start, window.end
    if start > scan_start:
        start = transition(start, start - coarse_step, -1)
    if end < scan_end or not visible(end):
        last_coarse_sample = scan_start + ((end - scan_start - tick) // coarse_step) * coarse_step
        end = transition(last_coarse_sample, end, 1)
    return start, end


def refine_windows(
    window: Window,
    target: dict[str, Any],
    profile: dict[str, Any],
    annual_start: datetime,
    annual_end: datetime,
    step_s: int = 60,
) -> list[Window]:
    """把粗筛窗口细化为全部连续可见区段，按开始时间排序。

    在粗筛窗口前后各扩展一个粗筛步长，按 step_s 逐点判断可见性，保留所有
    与粗筛窗口重叠的连续段。日期图和当天规划必须消费同一组区段，不能再只取
    最长的一段。
    """
    search_start = max(annual_start, window.start - timedelta(seconds=window.coarse_step_s))
    search_end = min(annual_end, window.end + timedelta(seconds=window.coarse_step_s))
    segments = _scan_segments([target], profile, search_start, search_end, step_s)[0].segments
    refined = [
        Window(
            start=seg[0],
            end=seg[1],
            max_elevation_deg=seg[2],
            min_range_au=seg[3],
            coarse_step_s=window.coarse_step_s,
            refined_step_s=step_s,
            method=window.method,
            quality=window.quality,
            min_range_at=seg[4],
        )
        for seg in segments
        if seg[0] < window.end and seg[1] > window.start
    ]
    refined.sort(key=lambda item: item.start)
    return refined


def refine_window(
    window: Window,
    target: dict[str, Any],
    profile: dict[str, Any],
    annual_start: datetime,
    annual_end: datetime,
    step_s: int = 60,
) -> Window:
    """返回与粗筛窗口重叠的最长细化段；没有细化段时原样返回输入窗口。"""
    refined = refine_windows(window, target, profile, annual_start, annual_end, step_s)
    if not refined:
        return window
    return max(refined, key=lambda item: (item.end - item.start).total_seconds())

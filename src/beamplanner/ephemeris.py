from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone
from typing import Any

from .models import Window
from .utils import parse_iso

AU_METERS = 149_597_870_700.0
EARTH_RADIUS_M = 6_371_000.0
OBLIQUITY = math.radians(23.4392911)
J2000 = datetime(2000, 1, 1, 12, tzinfo=timezone.utc)


def _julian_date(value: datetime) -> float:
    return 2451545.0 + (value - J2000).total_seconds() / 86400.0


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


def station_equatorial(value: datetime, profile: dict[str, Any]) -> list[float]:
    station = profile["station"]
    lat = math.radians(float(station["latitude_deg"]))
    lon = math.radians(float(station["longitude_deg"]))
    altitude = float(station.get("altitude_m", 0.0))
    radius = (EARTH_RADIUS_M + altitude) / AU_METERS
    days = (value - J2000).total_seconds() / 86400.0
    gmst = math.radians(280.46061837 + 360.98564736629 * days)
    theta = gmst + lon
    return [
        radius * math.cos(lat) * math.cos(theta),
        radius * math.cos(lat) * math.sin(theta),
        radius * math.sin(lat),
    ]


def target_equatorial(value: datetime, target: dict[str, Any]) -> list[float] | None:
    elements = target.get("elements") or {}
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
    earth_position = earth or earth_equatorial(value)
    station_position = station or station_equatorial(value, profile)
    topocentric = _sub(target_position, earth_position)
    topocentric = _sub(topocentric, station_position)
    range_au = _norm(topocentric)
    if range_au <= 0:
        return None
    up = _norm(station_position)
    altitude = math.degrees(math.asin(max(-1.0, min(1.0, _dot(topocentric, station_position) / (range_au * up)))))
    station_section = profile["station"]
    visible = (
        altitude >= float(station_section.get("min_elevation_deg", 15.0))
        and range_au <= float(station_section.get("max_range_au", 0.5))
    )
    return {"visible": visible, "altitude_deg": altitude, "range_au": range_au}


def _times(start: datetime, end: datetime, step_s: int) -> list[datetime]:
    count = int((end - start).total_seconds() // step_s)
    return [start + timedelta(seconds=index * step_s) for index in range(count + 1)]


def coarse_windows(
    target: dict[str, Any],
    profile: dict[str, Any],
    start: datetime,
    end: datetime,
    step_s: int = 3600,
) -> list[Window]:
    times = _times(start, end, step_s)
    windows: list[Window] = []
    active = False
    window_start = start
    max_el = 0.0
    min_range = float("inf")
    for value in times:
        earth = earth_equatorial(value)
        station = station_equatorial(value, profile)
        state = visibility(value, target, profile, earth=earth, station=station)
        visible = bool(state and state["visible"])
        if visible and not active:
            active = True
            window_start = value
            max_el = state["altitude_deg"]
            min_range = state["range_au"]
        elif visible and active:
            max_el = max(max_el, state["altitude_deg"])
            min_range = min(min_range, state["range_au"])
        elif not visible and active:
            if (value - window_start).total_seconds() > 0:
                windows.append(
                    Window(
                        start=window_start,
                        end=value,
                        max_elevation_deg=max_el,
                        min_range_au=min_range,
                        coarse_step_s=step_s,
                    )
                )
            active = False
            max_el = 0.0
            min_range = float("inf")
    if active and (end - window_start).total_seconds() > 0:
        windows.append(
            Window(
                start=window_start,
                end=end,
                max_elevation_deg=max_el,
                min_range_au=min_range,
                coarse_step_s=step_s,
            )
        )
    return windows


def refine_window(
    window: Window,
    target: dict[str, Any],
    profile: dict[str, Any],
    annual_start: datetime,
    annual_end: datetime,
    step_s: int = 60,
) -> Window:
    search_start = max(annual_start, window.start - timedelta(seconds=window.coarse_step_s))
    search_end = min(annual_end, window.end + timedelta(seconds=window.coarse_step_s))
    times = _times(search_start, search_end, step_s)
    segments: list[tuple[datetime, datetime, float, float]] = []
    active = False
    seg_start = search_start
    max_el = 0.0
    min_range = float("inf")
    for value in times:
        earth = earth_equatorial(value)
        station = station_equatorial(value, profile)
        state = visibility(value, target, profile, earth=earth, station=station)
        visible = bool(state and state["visible"])
        if visible and not active:
            active = True
            seg_start = value
            max_el = state["altitude_deg"]
            min_range = state["range_au"]
        elif visible and active:
            max_el = max(max_el, state["altitude_deg"])
            min_range = min(min_range, state["range_au"])
        elif not visible and active:
            segments.append((seg_start, value, max_el, min_range))
            active = False
    if active:
        segments.append((seg_start, search_end, max_el, min_range))
    if not segments:
        return window
    overlapping = [
        seg for seg in segments if seg[0] < window.end and seg[1] > window.start
    ]
    chosen = max(overlapping, key=lambda seg: (seg[1] - seg[0]).total_seconds()) if overlapping else segments[0]
    return Window(
        start=chosen[0],
        end=chosen[1],
        max_elevation_deg=chosen[2],
        min_range_au=chosen[3],
        coarse_step_s=window.coarse_step_s,
        refined_step_s=step_s,
        method=window.method,
        quality=window.quality,
    )


def parse_window(value: dict[str, Any]) -> Window:
    return Window(
        start=parse_iso(value["start_utc"]),
        end=parse_iso(value["end_utc"]),
        max_elevation_deg=float(value.get("max_elevation_deg", 0.0)),
        min_range_au=float(value.get("min_range_au", 0.0)),
        coarse_step_s=int(value.get("coarse_step_s", 3600)),
        refined_step_s=value.get("refined_step_s"),
        method=value.get("method", "range_rate"),
        quality=value.get("quality", {}),
    )
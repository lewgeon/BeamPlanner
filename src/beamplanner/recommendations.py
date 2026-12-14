"""按目标和按日期共用的观测方案推荐。"""

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any

from beamplanner_status import QUALIFIED

from .catalog import build_day_proposals, day_refined_windows, utc_day_bounds
from .proposals import setup_plan
from .schedule import schedule_item_timing


INTEGRATION_STEP_SECONDS = 60


@dataclass(frozen=True)
class Recommendation:
    target_id: str
    target_name: str
    day: date
    status: str
    preferred: dict[str, Any] | None = None
    shortest: dict[str, Any] | None = None
    closest: dict[str, Any] | None = None
    missing: tuple[str, ...] = ()
    required_seconds: int | None = None


def occupied_seconds(proposal: dict[str, Any]) -> int:
    return proposal["duration_s"] + proposal["setup_seconds"]


def quality_margin(proposal: dict[str, Any]) -> float:
    quality = proposal["quality"]
    return round(quality["snr_db"] - quality["min_snr_db"], 2)


def utility_order(proposal: dict[str, Any]) -> tuple:
    utility = proposal["u_value"]
    if utility is None:
        return (1, occupied_seconds(proposal), -quality_margin(proposal), proposal["start_utc"])
    return (0, -utility, occupied_seconds(proposal), -quality_margin(proposal), proposal["start_utc"])


def preference_order(proposal: dict[str, Any], priority: str) -> tuple:
    order = utility_order(proposal)
    if priority == "earliest":
        return (proposal["start_utc"], *order)
    if priority == "least_time":
        return (occupied_seconds(proposal), *order)
    return order


def recommend_day(
    catalog: dict[str, Any],
    profile: dict[str, Any],
    target: dict[str, Any],
    day: date,
    schedule: dict[str, Any] | None,
    *,
    now: datetime,
    requested_margin_db: float,
    limit_seconds: int | None,
    priority: str,
) -> Recommendation:
    row = (target["id"], target["name"], day)
    windows = day_refined_windows(catalog, profile, target, day)
    if not windows:
        return Recommendation(*row, "no_window")
    setup, _ = setup_plan(profile, target)
    equipment_upper = profile["constraints"]["max_continuous_seconds"]
    upper = equipment_upper
    if limit_seconds is not None:
        upper = min(upper, limit_seconds - setup)

    if schedule is not None:
        start, end = utc_day_bounds(day)
        relevant = []
        for item in schedule["items"]:
            _, occupied, _ = schedule_item_timing(item)
            if occupied[0] < end and occupied[1] > start - timedelta(seconds=setup):
                relevant.append(item)
        schedule = {**schedule, "items": relevant}
    durations = range(INTEGRATION_STEP_SECONDS, upper + 1, INTEGRATION_STEP_SECONDS)
    candidates = build_day_proposals(catalog, profile, target, day, now=now,
                                     schedule=schedule, durations_s=durations, windows=windows,
                                     include_unqualified=True)
    qualified = [item for item in candidates if item["quality"]["status"] == QUALIFIED]
    if not qualified:
        assessed = [item for item in candidates if item["quality"]["snr_db"] is not None]
        closest = min(assessed, key=lambda item: (-quality_margin(item), occupied_seconds(item), item["start_utc"]),
                      default=None)
        if upper < equipment_upper:
            next_duration = (len(durations) + 1) * INTEGRATION_STEP_SECONDS
            extended = build_day_proposals(
                catalog, profile, target, day, now=now, schedule=schedule, windows=windows,
                durations_s=range(next_duration, equipment_upper + 1, INTEGRATION_STEP_SECONDS),
            )
            needed = min((occupied_seconds(item) for item in extended if item["quality"]["status"] == QUALIFIED),
                         default=None)
            if needed is not None:
                return Recommendation(*row, "budget", closest=closest, required_seconds=needed)
        if not durations and upper < equipment_upper:
            return Recommendation(*row, "budget")
        if schedule and schedule["items"]:
            available = build_day_proposals(catalog, profile, target, day, now=now,
                                           durations_s=durations, windows=windows, include_unqualified=True)
            if any(item["quality"]["status"] == QUALIFIED for item in available):
                return Recommendation(*row, "schedule_quality", closest=closest)
            if not candidates and available:
                return Recommendation(*row, "schedule")
        if not candidates:
            return Recommendation(*row, "no_slot")
        if assessed:
            return Recommendation(*row, "below_threshold", closest=closest)
        missing = tuple(sorted({field for item in candidates for field in item["quality"]["missing"]}))
        return Recommendation(*row, "unknown", missing=missing)

    shortest = min(qualified, key=lambda item: (occupied_seconds(item), -quality_margin(item), item["start_utc"]))
    with_margin = [item for item in qualified if quality_margin(item) >= requested_margin_db]
    if with_margin:
        preferred = min(with_margin, key=lambda item: preference_order(item, priority))
        return Recommendation(*row, "recommended", preferred, shortest)
    preferred = min(qualified, key=lambda item: (-quality_margin(item), *utility_order(item)))
    return Recommendation(*row, "low_margin", preferred, shortest)


def recommendation_order(row: Recommendation, priority: str) -> tuple:
    if row.preferred is None:
        gap = -quality_margin(row.closest) if row.closest is not None else float("inf")
        return (2, gap, row.day, row.target_name.casefold(), row.target_id)
    status = int(row.status == "low_margin")
    return (status, *preference_order(row.preferred, priority), row.day, row.target_name.casefold(), row.target_id)

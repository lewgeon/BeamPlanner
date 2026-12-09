from __future__ import annotations

import time
import uuid
from datetime import date, datetime, time as clock_time, timedelta, timezone
from typing import Any

from beamplanner_status import INSUFFICIENT, KNOWN, PUBLISHED, QUALIFIED
from .ephemeris import coarse_windows_for_targets, refine_windows
from .models import Window, supports_observation_method
from .proposals import build_proposal, integration_fits, integration_start, setup_plan, target_input_fingerprint
from .quality import assess_radar, prepare_physical
from .utility import prepare_policy
from .utils import iso, json_dumps, parse_iso, sha256_text, stable_id, utcnow


CATALOG_WINDOW_EVIDENCE = "catalog_window"
REFERENCE_DURATION_S = 900
DURATIONS_S = (300, REFERENCE_DURATION_S, 1800)
REAL_MODEL_LABEL = "基于真实轨道数据的模型估算"
RCS_PROXY_LABEL = "SNR 使用截面积 × 光学几何反照率作为雷达散射截面代理。"


def _catalog_id(workspace_id: str, generated_at: datetime) -> str:
    return stable_id("cat", workspace_id, iso(generated_at), uuid.uuid4().hex[:10])


def _opportunity(target: dict[str, Any], window: Window) -> dict[str, Any]:
    data = window.as_dict()
    data["target_id"] = target["id"]
    data["opportunity_id"] = stable_id("opp", target["id"], data["start_utc"], data["end_utc"])
    data["target_name"] = target["name"]
    data["is_synthetic"] = target.get("is_synthetic", True)
    return data


def coverage_dates(start: datetime, end: datetime) -> set[date]:
    """返回半开 UTC 区间所覆盖的日历日期。"""
    first = start.astimezone(timezone.utc).date()
    last = (end.astimezone(timezone.utc) - timedelta(microseconds=1)).date()
    return {first + timedelta(days=offset) for offset in range((last - first).days + 1)}


def catalog_target_coverage(catalog: dict[str, Any]) -> dict[str, dict[str, Any]]:
    targets: dict[str, dict[str, Any]] = {}
    for window in catalog["opportunities"]:
        target = targets.setdefault(window["target_id"], {"name": window["target_name"], "dates": set()})
        target["dates"].update(coverage_dates(parse_iso(window["start_utc"]), parse_iso(window["end_utc"])))
    return targets


def utc_day_bounds(day: date) -> tuple[datetime, datetime]:
    start = datetime.combine(day, clock_time.min, timezone.utc)
    return start, start + timedelta(days=1)


def _catalog_window_trace(source_id: str, window: Window) -> dict[str, Any]:
    refined = None
    if window.refined_step_s is not None:
        refined = window.as_dict()
        refined["window_id"] = stable_id(
            "ref", source_id, refined["start_utc"], refined["end_utc"], window.refined_step_s,
        )
    return {"kind": CATALOG_WINDOW_EVIDENCE, "refined_window": refined}


def day_refined_windows(
    catalog: dict[str, Any],
    profile: dict[str, Any],
    target: dict[str, Any],
    day: date,
) -> list[tuple[str, Window]]:
    """返回目标当天相交粗窗细化后的连续可见区段。

    日期图与当天候选共用这一入口，年度目录仍只存小时级粗窗。
    """
    day_start, day_end = utc_day_bounds(day)
    coverage = catalog["coverage"]
    start = max(day_start, parse_iso(coverage["range_start"]))
    end = min(day_end, parse_iso(coverage["range_end"]))
    refined = []
    for source in catalog["opportunities"]:
        if source["target_id"] != target["id"]:
            continue
        source_start, source_end = parse_iso(source["start_utc"]), parse_iso(source["end_utc"])
        lo, hi = max(start, source_start), min(end, source_end)
        if lo >= hi:
            continue
        bounded = Window(lo, hi, source["max_elevation_deg"], source["min_range_au"],
                         source["coarse_step_s"], method=source["method"], quality=source["quality"])
        for window in refine_windows(bounded, target, profile, start, end, coverage["refine_step_s"]):
            refined.append((source["opportunity_id"], window))
    return refined


def build_day_proposals(
    catalog: dict[str, Any],
    profile: dict[str, Any],
    target: dict[str, Any],
    day: date,
    *,
    now: datetime,
    schedule: dict[str, Any] | None = None,
    exclude: set[tuple[str, int]] = frozenset(),
) -> list[dict[str, Any]]:
    """Evaluate the part of each source window that intersects the selected UTC day.

    schedule 是生成时使用的最新已发布日程；为 None 表示还没有日程。exclude
    列出已发布候选的 (window_id, duration_s)，这些组合保持原时段、不重新生成。
    """
    schedule_items = schedule["items"] if schedule is not None else []
    schedule_version_id = schedule["id"] if schedule is not None else None
    proposals = []
    physical = prepare_physical(target["physical"])
    policy = prepare_policy(profile.get("policy"))
    source_refs = catalog["coverage"].get("target_sources", {}).get(target["id"])
    real_catalog = catalog["coverage"].get("target_source") == "real"
    for source_id, window in day_refined_windows(catalog, profile, target, day):
        if not supports_observation_method(profile, window.method):
            continue
        trace = _catalog_window_trace(source_id, window)
        trace["day"] = day.isoformat()
        trace["schedule_version_id"] = schedule_version_id
        if source_refs is not None:
            trace["source_refs"] = source_refs
        window_id = trace["refined_window"]["window_id"]
        for duration in DURATIONS_S:
            if (window_id, duration) in exclude:
                continue
            proposal = build_proposal(
                workspace_id=catalog["workspace_id"], profile=profile, target=target, window=window,
                physical=physical, policy=policy, duration_s=duration, catalog_version_id=catalog["id"],
                now=now, schedule_items=schedule_items,
            )
            if proposal and (not real_catalog or proposal["quality"]["status"] == QUALIFIED):
                proposal["id"] = stable_id(
                    "prop", catalog["id"], day.isoformat(), window_id, duration, proposal["start_utc"])
                proposal["opportunity_id"] = source_id
                proposal["target_snapshot_id"] = (None if source_refs is not None else target.get("source_snapshot_id"))
                if real_catalog:
                    proposal["quality"]["assumptions"].append(RCS_PROXY_LABEL)
                proposal["evidence"].append(trace)
                proposals.append(proposal)
    return proposals


def catalog_window_trace(proposal: dict[str, Any]) -> dict[str, Any] | None:
    return next((item for item in proposal["evidence"]
                 if isinstance(item, dict) and item.get("kind") == CATALOG_WINDOW_EVIDENCE), None)


def _target_revision(target: dict[str, Any]) -> list[str | None]:
    return [target.get("orbit_version"), target_input_fingerprint(target)]


def catalog_target_is_current(catalog: dict[str, Any], target: dict[str, Any]) -> bool:
    return catalog["coverage"]["target_revisions"].get(target["id"]) == _target_revision(target)


def _reference_assessment(catalog: dict[str, Any], profile: dict[str, Any],
                          target: dict[str, Any], dates: set[date]) -> dict[str, Any]:
    if not dates:
        return {"status": "no_geometry", "reason": "no_window", "days": {}}
    physical = prepare_physical(target["physical"])
    setup_s, setup_scope = setup_plan(profile, target)
    preparation = setup_s if setup_scope == "window" else 0
    days: dict[str, list[int]] = {}
    saw_window = False
    checked_quality = False
    for day in sorted(dates):
        qualified = set()
        for _, window in day_refined_windows(catalog, profile, target, day):
            saw_window = True
            if not supports_observation_method(profile, window.method):
                return {"status": "geometry_only", "reason": "method_not_configured", "days": {}}
            if not physical.usable_for_event:
                return {"status": "geometry_only", "reason": "missing_physical", "days": {}}
            for duration in DURATIONS_S:
                if not integration_fits(window, profile, duration, preparation):
                    continue
                selected = integration_start(window, target, profile, duration, [],
                                             now=window.start - timedelta(seconds=setup_s))
                if selected is None:
                    continue
                quality, _ = assess_radar(range_au=selected[1], duration_s=duration,
                                          radar=profile["radar"], physical=physical)
                checked_quality |= quality["status"] in {QUALIFIED, INSUFFICIENT}
                if quality["status"] == QUALIFIED:
                    qualified.add(duration)
        if qualified:
            days[day.isoformat()] = sorted(qualified)
    if days:
        return {"status": "qualified", "reason": "", "days": days}
    if not saw_window:
        return {"status": "no_geometry", "reason": "no_window", "days": {}}
    if checked_quality:
        return {"status": "quality_failed", "reason": "below_snr", "days": {}}
    return {"status": "geometry_only", "reason": "window_too_short", "days": {}}


def rank_day_proposals(proposals: list[dict[str, Any]], catalog: dict[str, Any]) -> list[dict[str, Any]]:
    """Compare windows at the reference duration, then show each window's durations together."""
    sources = {window["opportunity_id"]: window for window in catalog["opportunities"]}
    groups: dict[str, list[dict[str, Any]]] = {}
    for item in proposals:
        trace = catalog_window_trace(item)
        refined = (trace or {}).get("refined_window") or {}
        groups.setdefault(refined.get("window_id") or item["opportunity_id"], []).append(item)

    def order(window_id: str) -> tuple:
        items = groups[window_id]
        reference = next((p for p in items if p["duration_s"] == REFERENCE_DURATION_S), None)
        if reference and reference["g_status"] == KNOWN and reference["u_value"] is not None:
            return (0, -reference["u_value"], -reference["g_nats"], window_id)
        trace = catalog_window_trace(items[0])
        refined = (trace or {}).get("refined_window")
        geometry = refined or sources[items[0]["opportunity_id"]]
        return (1, geometry["min_range_au"], -geometry["max_elevation_deg"], window_id)

    ranked = []
    for key, window_id in sorted((order(window_id), window_id) for window_id in groups):
        items = sorted(groups[window_id], key=lambda item: item["duration_s"])
        reference_duration = REFERENCE_DURATION_S if key[0] == 0 else None
        ranked.extend({**item, "reference_duration_s": reference_duration} for item in items)
    return ranked


def _match_key(opportunity: dict[str, Any]) -> tuple[str, str, str]:
    return (opportunity["target_id"], opportunity["method"], opportunity["start_utc"])


def diff_catalogs(
    previous: dict[str, Any] | None, current: dict[str, Any]
) -> dict[str, list[dict[str, Any]]]:
    if previous is None:
        return {"added": [], "removed": [], "changed": []}
    old = {_match_key(item): item for item in previous["opportunities"]}
    new = {_match_key(item): item for item in current["opportunities"]}
    added = [new[key] for key in new.keys() - old.keys()]
    removed = [old[key] for key in old.keys() - new.keys()]
    changed = []
    for key in old.keys() & new.keys():
        before, after = old[key], new[key]
        if before["end_utc"] != after["end_utc"] or before["quality"] != after["quality"]:
            changed.append({"before": before, "after": after})
    added.sort(key=lambda item: (item["target_id"], item["start_utc"]))
    removed.sort(key=lambda item: (item["target_id"], item["start_utc"]))
    changed.sort(key=lambda item: (item["after"]["target_id"], item["after"]["start_utc"]))
    return {"added": added, "removed": removed, "changed": changed}


def build_catalog(
    *,
    workspace_id: str,
    profile: dict[str, Any],
    targets: list[dict[str, Any]],
    start: datetime,
    end: datetime,
    parent: dict[str, Any] | None,
    change_reason: str,
    coarse_step_s: int,
    refine_step_s: int,
    target_source: str | None = None,
    target_sources: dict[str, dict[str, int]] | None = None,
) -> dict[str, Any]:
    started = time.perf_counter()
    policy = prepare_policy(profile.get("policy"))
    policy_version = policy.version
    opportunities: list[dict[str, Any]] = []
    failures: list[dict[str, Any]] = []
    visible_targets = 0
    generated_at = utcnow()
    range_start = start.astimezone(timezone.utc).isoformat()
    range_end = end.astimezone(timezone.utc).isoformat()
    all_windows = coarse_windows_for_targets(targets, profile, start, end, coarse_step_s)
    for target, windows in zip(targets, all_windows):
        if not windows:
            failures.append({"target_id": target["id"], "target_name": target["name"], "reason": "年度粗筛无可见窗口"})
            continue
        visible_targets += 1
        opportunities.extend(_opportunity(target, window) for window in windows)
    input_payload = {
        "identity": {"id": profile["identity"]["id"], "version": profile["identity"]["version"]},
        "targets": [
            {
                "id": target["id"],
                "orbit_version": target.get("orbit_version"),
                "elements": target.get("elements"),
                "physical": target.get("physical"),
                "covariance": target.get("covariance"),
                "covariance_status": target.get("covariance_status"),
            }
            for target in targets
        ],
        "start": range_start,
        "end": range_end,
        "coarse_step_s": coarse_step_s,
        "refine_step_s": refine_step_s,
        "policy_version": policy_version,
    }
    input_hash = sha256_text(json_dumps(input_payload))
    catalog_id = _catalog_id(workspace_id, generated_at)
    catalog = {
        "id": catalog_id,
        "workspace_id": workspace_id,
        "equipment_profile_id": profile["identity"]["id"],
        "profile_version": profile["identity"]["version"],
        "parent_id": parent["id"] if parent else None,
        "generated_at": iso(generated_at),
        "input_hash": input_hash,
        "policy_version": policy_version,
        "target_count": len(targets),
        "opportunity_count": len(opportunities),
        "n_visible": visible_targets,
        "coverage": {
            "full_windows": True,
            "range_start": range_start,
            "range_end": range_end,
            "coarse_step_s": coarse_step_s,
            "refine_step_s": refine_step_s,
            "target_revisions": {target["id"]: _target_revision(target) for target in targets},
            "evaluated_targets": len(targets),
            "visible_targets": visible_targets,
            "coverage_ratio": round(visible_targets / len(targets), 4) if targets else 0.0,
            "failures": failures,
            "unassessed": [],
            "elapsed_ms": 0,
            "data_nature": "simulation_two_body; not real JPL ephemeris",
        },
        "opportunities": opportunities,
        "change_reason": change_reason,
        "status": PUBLISHED,
    }

    if target_source is not None:
        catalog["coverage"]["target_source"] = target_source
    if target_source == "real":
        catalog["coverage"]["target_sources"] = target_sources
        opportunities_by_target: dict[str, list[dict[str, Any]]] = {}
        for opportunity in opportunities:
            opportunities_by_target.setdefault(opportunity["target_id"], []).append(opportunity)
        dates_by_target = catalog_target_coverage(catalog)
        catalog["coverage"]["target_assessments"] = {
            target["id"]: _reference_assessment(
                {**catalog, "opportunities": opportunities_by_target.get(target["id"], [])}, profile, target,
                dates_by_target[target["id"]]["dates"] if target["id"] in dates_by_target else set(),
            ) for target in targets
        }
    catalog["coverage"]["elapsed_ms"] = int((time.perf_counter() - started) * 1000)
    diff = diff_catalogs(parent, catalog)
    catalog["coverage"]["diff_counts"] = {key: len(value) for key, value in diff.items()}
    return catalog

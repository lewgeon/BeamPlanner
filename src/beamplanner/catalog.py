from __future__ import annotations

import time
import uuid
from dataclasses import replace
from datetime import date, datetime, time as clock_time, timedelta, timezone
from typing import Any

from beamplanner_status import FEASIBILITY_URGENCY, KNOWN, PUBLISHED, UTILITY
from .ephemeris import coarse_windows_for_targets, refine_window
from .models import Window
from .proposals import build_proposal
from .quality import prepare_physical
from .utility import prepare_policy
from .utils import iso, json_dumps, parse_iso, sha256_text, stable_id, utcnow


# 预生成方案按粗筛距离优先细化，并为排序靠前的窗口计算多档观测时长。
WINDOWS_PER_TARGET = 4
REFINE_WINDOW_LIMIT = 40
MULTI_DURATION_WINDOW_LIMIT = 20
CATALOG_WINDOW_EVIDENCE = "catalog_window"
REFERENCE_DURATION_S = 900
DURATIONS_S = (300, REFERENCE_DURATION_S, 1800)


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


def build_day_proposals(catalog: dict[str, Any], profile: dict[str, Any],
                        target: dict[str, Any], day: date, *, now: datetime) -> list[dict[str, Any]]:
    """Evaluate the part of each source window that intersects the selected UTC day."""
    day_start, day_end = utc_day_bounds(day)
    coverage = catalog["coverage"]
    start = max(day_start, parse_iso(coverage["range_start"]))
    end = min(day_end, parse_iso(coverage["range_end"]))
    proposals = []
    physical = prepare_physical(target["physical"])
    policy = prepare_policy(profile.get("policy"))
    for source in catalog["opportunities"]:
        if source["target_id"] != target["id"]:
            continue
        source_start, source_end = parse_iso(source["start_utc"]), parse_iso(source["end_utc"])
        lo, hi = max(start, source_start), min(end, source_end)
        if lo >= hi:
            continue
        source_id = source["opportunity_id"]
        bounded = Window(lo, hi, source["max_elevation_deg"], source["min_range_au"],
                         source["coarse_step_s"], method=source["method"], quality=source["quality"])
        window = refine_window(bounded, target, profile, start, end, coverage["refine_step_s"])
        if window is bounded and (lo != source_start or hi != source_end):
            # A multi-day coarse window's closest approach can belong to a different date.
            continue
        trace = _catalog_window_trace(source_id, window)
        trace["day"] = day.isoformat()
        for duration in DURATIONS_S:
            proposal = build_proposal(
                workspace_id=catalog["workspace_id"], profile=profile, target=target, window=window,
                physical=physical, policy=policy, duration_s=duration, catalog_version_id=catalog["id"], now=now,
            )
            if proposal:
                if proposal["ranking_mode"] == UTILITY and proposal["u_value"] is None:
                    proposal["ranking_mode"] = FEASIBILITY_URGENCY
                proposal["id"] = stable_id("prop", catalog["id"], day.isoformat(), source_id, duration)
                proposal["opportunity_id"] = source_id
                proposal["evidence"].append(trace)
                proposals.append(proposal)
    return proposals


def catalog_window_trace(proposal: dict[str, Any]) -> dict[str, Any] | None:
    return next((item for item in proposal["evidence"]
                 if isinstance(item, dict) and item.get("kind") == CATALOG_WINDOW_EVIDENCE), None)


def _target_revision(target: dict[str, Any]) -> list[str | int | None]:
    return [target.get("orbit_version"), target.get("source_snapshot_id")]


def catalog_target_is_current(catalog: dict[str, Any], target: dict[str, Any]) -> bool:
    revisions = catalog["coverage"].get("target_revisions")
    if revisions is not None:
        return revisions.get(target["id"]) == _target_revision(target)
    # Full snapshots without provenance have only second-resolution timestamps.
    updated = parse_iso(target["updated_at"])
    surveyed = parse_iso(catalog["generated_at"])
    return updated < surveyed or (updated == surveyed and target["source_snapshot_id"] is None)


def rank_day_proposals(proposals: list[dict[str, Any]], catalog: dict[str, Any]) -> list[dict[str, Any]]:
    """Compare windows at the reference duration, then show each window's durations together."""
    sources = {window["opportunity_id"]: window for window in catalog["opportunities"]}
    groups: dict[str, list[dict[str, Any]]] = {}
    for item in proposals:
        groups.setdefault(item["opportunity_id"], []).append(item)

    def order(source_id: str) -> tuple:
        items = groups[source_id]
        reference = next((p for p in items if p["duration_s"] == REFERENCE_DURATION_S), None)
        if reference and reference["g_status"] == KNOWN and reference["u_value"] is not None:
            return (0, -reference["u_value"], -reference["g_nats"], source_id)
        trace = catalog_window_trace(items[0])
        geometry = trace["refined_window"] or sources[source_id]
        return (1, geometry["min_range_au"], -geometry["max_elevation_deg"], source_id)

    ranked = []
    for key, source_id in sorted((order(source_id), source_id) for source_id in groups):
        items = sorted(groups[source_id], key=lambda item: item["duration_s"])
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
    max_proposals: int,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    started = time.perf_counter()
    policy = prepare_policy(profile.get("policy"))
    policy_version = policy.version
    candidates: list[tuple[dict[str, Any], Window, dict[str, Any]]] = []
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
        indexed = [_opportunity(target, window) for window in windows]
        opportunities.extend(indexed)
        if max_proposals:
            candidates.extend((target, window, entry)
                              for window, entry in zip(windows[:WINDOWS_PER_TARGET], indexed))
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
        "max_proposals": max_proposals,
        "windows_per_target": WINDOWS_PER_TARGET,
        "refine_window_limit": REFINE_WINDOW_LIMIT,
        "multi_duration_window_limit": MULTI_DURATION_WINDOW_LIMIT,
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

    proposals: list[dict[str, Any]] = []
    ordered = sorted(
        candidates,
        key=lambda candidate: (round(candidate[1].min_range_au, 6), candidate[1].start.isoformat()),
    )
    physical_by_target = {target["id"]: prepare_physical(target["physical"])
                          for target, windows in zip(targets, all_windows) if windows and max_proposals}
    for index, (target, window, opportunity) in enumerate(ordered):
        # Candidate ranking and unrefined plans use the published coarse precision.
        window = replace(window, start=window.start.astimezone(timezone.utc), end=window.end.astimezone(timezone.utc),
                         max_elevation_deg=round(window.max_elevation_deg, 3), min_range_au=round(window.min_range_au, 6))
        if index < REFINE_WINDOW_LIMIT:
            window = refine_window(window, target, profile, start, end, refine_step_s)
        source_id = opportunity["opportunity_id"]
        trace = _catalog_window_trace(source_id, window)
        durations = DURATIONS_S if index < MULTI_DURATION_WINDOW_LIMIT else (REFERENCE_DURATION_S,)
        for duration in durations:
            proposal = build_proposal(
                workspace_id=workspace_id,
                profile=profile,
                target=target,
                window=window,
                physical=physical_by_target[target["id"]],
                policy=policy,
                duration_s=duration,
                catalog_version_id=catalog_id,
                now=generated_at,
            )
            if proposal:
                proposal["opportunity_id"] = source_id
                proposal["evidence"].append(trace)
                proposals.append(proposal)
            if len(proposals) >= max_proposals:
                break
        if len(proposals) >= max_proposals:
            break
    catalog["coverage"]["elapsed_ms"] = int((time.perf_counter() - started) * 1000)
    catalog["coverage"]["proposal_count"] = len(proposals)
    diff = diff_catalogs(parent, catalog)
    catalog["coverage"]["diff_counts"] = {key: len(value) for key, value in diff.items()}
    return catalog, proposals

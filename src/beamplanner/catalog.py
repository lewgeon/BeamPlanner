from __future__ import annotations

import time
import uuid
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from typing import Any

from beamplanner_status import PUBLISHED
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
                          for target, windows in zip(targets, all_windows) if windows}
    for index, (target, window, opportunity) in enumerate(ordered):
        # Candidate ranking and unrefined plans use the published coarse precision.
        window = replace(window, start=window.start.astimezone(timezone.utc), end=window.end.astimezone(timezone.utc),
                         max_elevation_deg=round(window.max_elevation_deg, 3), min_range_au=round(window.min_range_au, 6))
        if index < REFINE_WINDOW_LIMIT:
            window = refine_window(window, target, profile, start, end, refine_step_s)
        source_id = opportunity["opportunity_id"]
        refined_window = None
        if window.refined_step_s is not None:
            refined_window = window.as_dict()
            refined_window["window_id"] = stable_id(
                "ref", source_id, refined_window["start_utc"], refined_window["end_utc"], window.refined_step_s,
            )
        durations = [900]
        if index < MULTI_DURATION_WINDOW_LIMIT:
            durations = [300, 900, 1800]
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
                proposal["evidence"].append({
                    "kind": CATALOG_WINDOW_EVIDENCE,
                    "refined_window": refined_window,
                })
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

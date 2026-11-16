from __future__ import annotations

import json
import time
import uuid
from datetime import datetime, timedelta
from typing import Any

from .ephemeris import coarse_windows, parse_window, refine_window
from .proposals import build_proposal
from .utils import iso, json_dumps, sha256_text, stable_id, utcnow


def _catalog_id(workspace_id: str, generated_at: datetime) -> str:
    return stable_id("cat", workspace_id, iso(generated_at), uuid.uuid4().hex[:10])


def _opportunity(target: dict[str, Any], window: Any) -> dict[str, Any]:
    data = window.as_dict()
    data["target_id"] = target["id"]
    data["opportunity_id"] = stable_id("opp", target["id"], data["start_utc"], data["end_utc"])
    data["target_name"] = target["name"]
    data["is_synthetic"] = target.get("is_synthetic", True)
    return data


def _match_key(opportunity: dict[str, Any]) -> tuple[str, str, str]:
    return (opportunity["target_id"], opportunity.get("method", "range_rate"), opportunity["start_utc"])


def diff_catalogs(
    previous: dict[str, Any] | None, current: dict[str, Any]
) -> dict[str, list[dict[str, Any]]]:
    if not previous:
        return {"added": [], "removed": [], "changed": []}
    old = {_match_key(item): item for item in previous.get("opportunities", [])}
    new = {_match_key(item): item for item in current.get("opportunities", [])}
    added = [new[key] for key in new.keys() - old.keys()]
    removed = [old[key] for key in old.keys() - new.keys()]
    changed = []
    for key in old.keys() & new.keys():
        before, after = old[key], new[key]
        if before.get("end_utc") != after.get("end_utc") or before.get("quality") != after.get("quality"):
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
    policy_version: str,
    change_reason: str,
    max_targets: int = 100,
    coarse_step_s: int = 3600,
    refine_step_s: int = 60,
    max_proposals: int = 220,
) -> tuple[dict[str, Any], list[dict[str, Any]], dict[str, Any]]:
    started = time.perf_counter()
    selected = targets[:max_targets]
    opportunities: list[dict[str, Any]] = []
    failures: list[dict[str, Any]] = []
    visible_targets = 0
    generated_at = utcnow()
    for target in selected:
        windows = coarse_windows(target, profile, start, end, coarse_step_s)
        if not windows:
            failures.append({"target_id": target["id"], "reason": "年度粗筛无可见窗口"})
            continue
        visible_targets += 1
        for window in windows[:4]:
            opportunities.append(_opportunity(target, window))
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
            for target in selected
        ],
        "start": iso(start),
        "end": iso(end),
        "coarse_step_s": coarse_step_s,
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
        "target_count": len(selected),
        "opportunity_count": len(opportunities),
        "n_visible": visible_targets,
        "coverage": {
            "range_start": iso(start),
            "range_end": iso(end),
            "coarse_step_s": coarse_step_s,
            "refine_step_s": refine_step_s,
            "evaluated_targets": len(selected),
            "visible_targets": visible_targets,
            "coverage_ratio": round(visible_targets / len(selected), 4) if selected else 0.0,
            "failures": failures,
            "unassessed": [],
            "elapsed_ms": 0,
            "data_nature": "simulation_two_body; not real JPL ephemeris",
        },
        "opportunities": opportunities,
        "change_reason": change_reason,
        "status": "published",
    }

    proposals: list[dict[str, Any]] = []
    targets_by_id = {target["id"]: target for target in selected}
    ordered = sorted(
        opportunities,
        key=lambda item: (item["min_range_au"], item["start_utc"]),
    )
    refine_quota = min(40, len(ordered))
    for index, opportunity in enumerate(ordered):
        target = targets_by_id.get(opportunity["target_id"])
        if target is None:
            continue
        window = parse_window(opportunity)
        if index < refine_quota:
            window = refine_window(window, target, profile, start, end, refine_step_s)
        durations = [900]
        if index < 20:
            durations = [300, 900, 1800]
        for duration in durations:
            proposal = build_proposal(
                workspace_id=workspace_id,
                profile=profile,
                target=target,
                window=window,
                duration_s=duration,
                catalog_version_id=catalog_id,
                now=generated_at,
            )
            if proposal:
                proposals.append(proposal)
            if len(proposals) >= max_proposals:
                break
        if len(proposals) >= max_proposals:
            break
    catalog["coverage"]["elapsed_ms"] = int((time.perf_counter() - started) * 1000)
    catalog["coverage"]["proposal_count"] = len(proposals)
    diff = diff_catalogs(parent, catalog)
    catalog["coverage"]["diff_counts"] = {key: len(value) for key, value in diff.items()}
    return catalog, proposals, diff


def summarize_catalog(catalog: dict[str, Any]) -> dict[str, Any]:
    coverage = catalog.get("coverage", {})
    return {
        "id": catalog["id"],
        "generated_at": catalog["generated_at"],
        "target_count": catalog["target_count"],
        "opportunity_count": catalog["opportunity_count"],
        "n_visible": catalog["n_visible"],
        "coverage_ratio": coverage.get("coverage_ratio"),
        "elapsed_ms": coverage.get("elapsed_ms"),
        "coarse_step_s": coverage.get("coarse_step_s"),
        "data_nature": coverage.get("data_nature"),
        "diff_counts": coverage.get("diff_counts", {}),
    }
from __future__ import annotations

from datetime import date
from typing import Any

from beamplanner import storage
from beamplanner.catalog import REAL_MODEL_LABEL, RCS_PROXY_LABEL, catalog_target_is_current, catalog_window_trace
from beamplanner.models import RANGE_RATE_METHOD, supports_observation_method
from beamplanner.target_library import equipment_distance, get_library_target, library_details, library_state, snapshot_sources


class LibraryQueryError(ValueError):
    """Invalid target library view parameters."""


def survey_targets(connection: Any, source: str, limit: int) -> tuple[list[dict], dict[str, dict]]:
    if source == "demo":
        return storage.list_targets(connection, limit, target_source=source), {}
    details = library_details(connection)
    eligible = sorted((entry["sbdb_target"] for entry in details.values() if entry["sbdb_snapshot_id"] is not None),
                      key=lambda target: target["canonical_id"])[:limit]
    return eligible, {target["id"]: references(details[target["id"]]) for target in eligible}


def references(detail: dict[str, Any]) -> dict[str, int | None]:
    return {"cad": detail["cad_snapshot_id"], "sbdb": detail["sbdb_snapshot_id"]}


def catalog_target(connection: Any, target_id: str, catalog: dict[str, Any]) -> dict[str, Any] | None:
    if catalog["coverage"].get("target_source") == "real":
        return get_library_target(connection, target_id)
    return storage.get_target(connection, target_id)


def proposal_target(connection: Any, proposal: dict[str, Any]) -> dict[str, Any] | None:
    trace = catalog_window_trace(proposal)
    if trace is not None and "source_refs" in trace:
        return get_library_target(connection, proposal["target_id"])
    return storage.get_target(connection, proposal["target_id"])


def catalog_planning_error(catalog: dict[str, Any], profile: dict[str, Any] | None, source: str) -> str:
    if source != storage.catalog_source(catalog):
        return "目录的数据来源与当前模式不匹配，请重新生成匹配的目录。"
    if profile is None or (profile["identity"]["id"], profile["identity"]["version"]) != (
        catalog["equipment_profile_id"], catalog["profile_version"],
    ):
        return "设备配置已更新，请生成新目录后再规划。"
    if not supports_observation_method(profile, RANGE_RATE_METHOD):
        return "设备未配置测距/测速方式。"
    return ""


def require_plannable_catalog(catalog: dict[str, Any], profile: dict[str, Any] | None, source: str) -> None:
    if message := catalog_planning_error(catalog, profile, source):
        raise ValueError(message)


def require_catalog_target(catalog: dict[str, Any], target: dict[str, Any] | None,
                           source: str, day: date | None = None) -> None:
    if target is None or not catalog_target_is_current(catalog, target):
        raise ValueError("目标档案已变更，请生成新目录后再规划。")
    if target["is_synthetic"] != (source == "demo"):
        raise ValueError("目标的数据来源与当前模式不匹配，请重新生成匹配的目录。")
    if source == "real" and day is not None:
        assessment = catalog["coverage"]["target_assessments"].get(target["id"])
        if assessment is None or day.isoformat() not in assessment["days"]:
            raise ValueError("所选日期没有达到质量门限的参考候选，请选择达标日期。")


def require_catalog_proposal(connection: Any, workspace: str, profile: dict[str, Any] | None,
                             source: str, proposal: dict[str, Any] | None) -> None:
    if proposal is None or proposal["catalog_version_id"] is None:
        return
    catalog = storage.get_catalog(connection, workspace, proposal["catalog_version_id"])
    if message := catalog_proposal_error(connection, catalog, profile, source, proposal):
        raise ValueError(message)


def catalog_proposal_error(connection: Any, catalog: dict[str, Any] | None, profile: dict[str, Any] | None,
                           source: str, proposal: dict[str, Any]) -> str:
    if catalog is None:
        return "方案的年度目录不可用，请重新生成目录。"
    if message := catalog_planning_error(catalog, profile, source):
        return message
    try:
        require_catalog_target(catalog, catalog_target(connection, proposal["target_id"], catalog), source)
    except ValueError as exc:
        return str(exc)
    return ""


def library_context(connection: Any, workspace: str, profile: dict[str, Any] | None,
                    source: str, query: dict[str, list[str]]) -> dict[str, Any]:
    real = source == "real"
    state = library_state(connection) if real else None
    details = library_details(connection) if real else {}
    catalog = storage.latest_real_catalog(connection, workspace, profile) if real and profile is not None else None
    has_method = profile is not None and supports_observation_method(profile, RANGE_RATE_METHOD)
    requested_target = query.get("library_target", [""])[0]
    selected_status = query.get("library_status", [""])[0]
    search = query.get("library_q", [""])[0].strip()
    try:
        page = int(query.get("library_page", ["1"])[0])
    except ValueError as exc:
        raise LibraryQueryError("目标库页码需要正整数") from exc
    if page < 1:
        raise LibraryQueryError("目标库页码需要正整数")

    rows = []
    selection = None
    evaluated_count = 0
    for target in storage.list_targets(connection, target_source=source):
        target_id = target["id"]
        detail = details.get(target_id)
        if detail is not None:
            if detail["sbdb_target"] is not None:
                target = detail["sbdb_target"]
            else:
                approach = detail["approach"]
                target = {**target, "name": approach["fullname"], "source": "jpl_cad", "elements": {},
                          "physical": {"diameter_km": approach["diameter_km"]}}
        assessment = None
        if catalog is not None and catalog_target_is_current(catalog, target):
            assessment = catalog["coverage"]["target_assessments"].get(target_id)
            if assessment is not None and not has_method and assessment["status"] != "no_geometry":
                assessment = {"status": "geometry_only", "reason": "method_not_configured", "days": {}}
        reason = ""
        if assessment is not None:
            evaluated_count += 1
            status, reason = assessment["status"], assessment["reason"]
        elif not real:
            status = "demo"
        elif detail is not None and state is not None and detail["designation"] in state["failed_designations"]:
            status, reason = "unknown", "sbdb_failed"
        elif detail is not None and state is not None and detail["designation"] in state["zero_result_designations"]:
            status, reason = "unknown", "sbdb_missing"
        elif detail is not None and detail["sbdb_snapshot_id"] is not None and not target["elements"]:
            status, reason = "unknown", "sbdb_missing"
        else:
            status = "unevaluated"
            if detail is None:
                reason = "no_library_record"
            else:
                reason = "cad_only" if detail["sbdb_target"] is None else "needs_catalog"
        row = {"target": target, "detail": detail, "status": status, "reason": reason, "assessment": assessment}
        if requested_target == target_id:
            selection = {**row, "sources": snapshot_sources(connection, references(detail)) if detail else []}
        name = target["name"] if target["name"] is not None else ""
        designation = detail["designation"] if detail is not None else " ".join(target["aliases"])
        if (not selected_status or status == selected_status) and search.casefold() in f"{name} {designation}".casefold():
            rows.append(row)
    page_size = 30
    total = len(rows)
    page_count = max(1, (total + page_size - 1) // page_size)
    page = min(page, page_count)
    configured = equipment_distance(connection) if state is not None and state["threshold_source"] != "cli" else None
    return {
        "source": source, "state": state, "catalog": catalog, "selection": selection, "initialized": state is not None,
        "requested_target": requested_target, "rows": rows[(page - 1) * page_size:page * page_size],
        "search": search, "status": selected_status, "page": page, "page_count": page_count, "total": total,
        "evaluated_count": evaluated_count, "can_evaluate": bool(state and profile and state["sbdb_ready_count"]),
        "model_note": f"{REAL_MODEL_LABEL}。距离、仰角和窗口由简化二体模型计算。{RCS_PROXY_LABEL}",
        "next_page": page + 1 if page * page_size < total else None,
        "needs_refresh": configured is not None and configured > state["dist_max_au"],
    }

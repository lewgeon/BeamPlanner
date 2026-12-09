from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from beamplanner_status import (
    ALREADY_SCHEDULED,
    BLOCKED,
    CONFIRMED,
    IDEMPOTENT,
    KIND_OUTAGE,
    KIND_PROPOSAL,
    KIND_RESERVATION,
    KIND_TASK,
    PROFILE_CHANGED,
    PUBLISHED,
    READY,
    REJECTED,
    RESCHEDULED,
    SUPERSEDED,
    WITHDRAWN,
)
from .models import preparation_start, target_label
from .storage import (
    audit,
    invalid_setup_field,
    find_schedule_by_idempotency,
    get_preview,
    get_target,
    get_proposal,
    insert_decision,
    insert_preview,
    insert_schedule_version,
    latest_schedule,
    update_preview_status,
)
from .utils import iso, parse_iso, stable_id, utcnow

Interval = tuple[datetime, datetime]
SCHEDULE_VALIDATOR = "independent_schedule_validator_v0.4"


def proposal_timing(proposal: dict[str, Any], *, now: datetime) -> tuple[datetime, str | None]:
    """Return the publication deadline and the current time blocker, if any."""
    deadline = preparation_start(parse_iso(proposal["start_utc"]), proposal["setup_seconds"])
    window_end = proposal["expires_at"]
    if window_end is not None and now >= parse_iso(window_end):
        return deadline, "方案的观测窗口已结束，请选择其他方案。"
    if now > deadline:
        return deadline, "方案已超过发布截止（首次设备占用），请选择其他方案。"
    return deadline, None


def preview_timing(preview: dict[str, Any], proposal: dict[str, Any] | None, *, now: datetime) -> tuple[datetime | None, str | None]:
    if proposal is None:
        return None, "预览关联的方案不可用，请重新选择方案。"
    deadline, reason = proposal_timing(proposal, now=now)
    if reason is None and now > parse_iso(preview["expires_at"]):
        reason = "预览已过期，请重新生成预览。"
    return deadline, reason


def _interval(item: dict[str, Any]) -> Interval:
    return parse_iso(item["start_utc"]), parse_iso(item["end_utc"])


def _overlap(first: Interval, second: Interval) -> bool:
    a_start, a_end = first
    b_start, b_end = second
    return a_start < b_end and a_end > b_start


def _occupied_interval(integration: Interval, setup_seconds: int) -> Interval:
    return preparation_start(integration[0], setup_seconds), integration[1]


def schedule_item_timing(item: dict[str, Any]) -> tuple[Interval, Interval, str | None]:
    """Return recorded time, equipment occupancy, and any invalid preparation field."""
    integration = _interval(item)
    if item["kind"] in {KIND_TASK, KIND_PROPOSAL}:
        invalid = invalid_setup_field(item)
        setup_seconds = item["setup_seconds"] if invalid is None else 0
        return integration, _occupied_interval(integration, setup_seconds), invalid
    return integration, integration, None


def _blocks_observation(item: dict[str, Any]) -> bool:
    return item["kind"] == KIND_OUTAGE or (item["kind"] == KIND_RESERVATION and item["locked"])


def has_scheduled_proposal(version: dict[str, Any], proposal_id: str) -> bool:
    return any(item.get("proposal_id") == proposal_id for item in version["items"])


def _task_label(item: dict[str, Any]) -> str:
    return item.get("label") or "未命名任务"


def _reservation_conflict(integration: Interval, occupied: Interval, item: dict[str, Any]) -> tuple[str, str] | None:
    reserved = _interval(item)
    if not _overlap(occupied, reserved):
        return None
    kind = "停机" if item["kind"] == KIND_OUTAGE else "锁定预约"
    message = f"与{kind}“{_task_label(item)}”冲突"
    if _overlap(integration, reserved):
        return "locked_conflict", message
    return "setup_overlap", "准备时段" + message


def _removal_reason(item: dict[str, Any], integration: Interval, max_duration: int) -> str | None:
    if item.get("locked") or item["kind"] not in {KIND_TASK, KIND_PROPOSAL}:
        return None
    start, end = _interval(item)
    if (end - start).total_seconds() > max_duration:
        return f"超过当前设备连续观测上限 {max_duration} 秒，确认后移除该可调整任务"
    if item["kind"] == KIND_TASK and _overlap(integration, (start, end)):
        return "与候选方案冲突，确认后移除该可调整任务"
    return None


def non_removable_schedule_items(items: list[dict[str, Any]],
                                 max_duration: int) -> list[dict[str, Any]]:
    """返回不能被变更预览移除、必须避开的计划项。"""
    result = []
    for item in items:
        if item.get("locked") or item["kind"] not in {KIND_TASK, KIND_PROPOSAL}:
            result.append(item)
        elif item["kind"] == KIND_PROPOSAL:
            integration, _, _ = schedule_item_timing(item)
            if (integration[1] - integration[0]).total_seconds() <= max_duration:
                result.append(item)
    return result



def proposal_schedule_status(proposal: dict[str, Any], items: list[dict[str, Any]],
                             max_duration: int) -> tuple[str, str]:
    """Explain this proposal's relation to the published schedule without writing a preview."""
    if any(item.get("proposal_id") == proposal["id"] for item in items):
        return "scheduled", "本方案已在当前日程中。"
    integration = _interval(proposal)
    occupied = _occupied_interval(integration, proposal["setup_seconds"])
    adjustment = False
    for item in items:
        if _blocks_observation(item) and (conflict := _reservation_conflict(integration, occupied, item)):
            return "blocked", conflict[1] + "。"
        if _removal_reason(item, integration, max_duration):
            adjustment = True
        elif item["kind"] in {KIND_TASK, KIND_PROPOSAL} and _overlap(occupied, schedule_item_timing(item)[1]):
            return "blocked", f"设备占用与「{_task_label(item)}」重叠。"
    if adjustment:
        return "adjustment", "预览会列出拟移除的可调整任务。"
    return "clear", "与当前已发布任务的设备占用无重叠。"


def validate_items(items: list[dict[str, Any]], profile: dict[str, Any]) -> dict[str, Any]:
    violations: list[dict[str, Any]] = []
    max_continuous_s = profile["constraints"]["max_continuous_seconds"]
    active = sorted((item for item in items if item["kind"] in {KIND_TASK, KIND_PROPOSAL}), key=lambda item: item["id"])
    observations = []
    for item in active:
        interval, occupied, invalid = schedule_item_timing(item)
        start, end = interval
        duration = (end - start).total_seconds()
        if item["kind"] == KIND_PROPOSAL and invalid is not None:
            violations.append({"code": "invalid_setup", "item_id": item["id"],
                               "message": f"方案日程项的 {invalid} 缺失或无效"})
        if duration <= 0:
            violations.append({"code": "non_positive_duration", "item_id": item["id"], "message": "计划项时长非正"})
        if duration > max_continuous_s:
            violations.append(
                {"code": "continuous_limit", "item_id": item["id"], "message": "超过连续运行上限"}
            )
        observations.append((item, interval, occupied))
    blocking = [item for item in items if _blocks_observation(item)] if observations else []
    for index, (item, interval, occupied) in enumerate(observations):
        for reservation in blocking:
            if conflict := _reservation_conflict(interval, occupied, reservation):
                code, message = conflict
                violations.append({"code": code, "item_id": item["id"],
                                   "message": f"{message}（计划项“{_task_label(item)}”）"})
        for other, other_interval, other_occupied in observations[index + 1 :]:
            if not _overlap(occupied, other_occupied):
                continue
            pair = f"计划项“{_task_label(item)}”与计划项“{_task_label(other)}”"
            if _overlap(interval, other_interval):
                code, message = "resource_overlap", pair + "资源重叠"
            else:
                code, message = "setup_overlap", pair + "占用重叠，涉及准备时段"
            violations.append({"code": code, "item_id": item["id"], "message": message})
    return {
        "ok": not violations,
        "checked": len(items),
        "violations": violations,
        "validator": SCHEDULE_VALIDATOR,
    }


def seed_schedule(connection: Any, workspace_id: str, profile: dict[str, Any], *,
                  now: datetime | None = None) -> dict[str, Any]:
    latest = latest_schedule(connection, workspace_id)
    if latest:
        return latest
    now = utcnow() if now is None else now
    items = [
        {
            "id": "base-reservation-1",
            "kind": KIND_RESERVATION,
            "label": "既有合作观测（锁定）",
            "start_utc": "2027-01-15T09:00:00+00:00",
            "end_utc": "2027-01-15T13:00:00+00:00",
            "locked": True,
            "source": "simulation",
        },
        {
            "id": "base-outage-1",
            "kind": KIND_OUTAGE,
            "label": "设备维护（停机）",
            "start_utc": "2027-02-01T08:00:00+00:00",
            "end_utc": "2027-02-01T10:00:00+00:00",
            "locked": True,
            "source": "simulation",
        },
        {
            "id": "base-task-1",
            "kind": KIND_TASK,
            "label": "既有机会任务（可调整）",
            "start_utc": "2027-01-20T18:00:00+00:00",
            "end_utc": "2027-01-20T18:30:00+00:00",
            "locked": False,
            "source": "simulation",
        },
    ]
    validation = validate_items(items, profile)
    version = {
        "id": stable_id("sch", workspace_id, "baseline", iso(now)),
        "workspace_id": workspace_id,
        "base_version_id": None,
        "status": PUBLISHED,
        "actor": "seed",
        "idempotency_key": None,
        "items": items,
        "validation": validation,
        "diff": {"added": [], "removed": [], "kept": [], "moved": [], "unschedulable": []},
        "created_at": iso(now),
    }
    insert_schedule_version(connection, version)
    audit(connection, workspace_id, "schedule", version["id"], "baseline_created", "seed", "合成工作区")
    return version


def preview_proposal(
    connection: Any,
    *,
    workspace_id: str,
    profile: dict[str, Any],
    proposal: dict[str, Any],
    base_version: dict[str, Any] | None,
    actor: str,
    now: datetime | None = None,
) -> dict[str, Any]:
    if base_version is not None and has_scheduled_proposal(base_version, proposal["id"]):
        return {"status": ALREADY_SCHEDULED, "version": base_version}
    if proposal.get("status") == SUPERSEDED:
        raise ValueError("轨道已更新，请选择最新事件中的方案")
    if proposal.get("status") == PROFILE_CHANGED:
        raise ValueError("设备参数已更新，请使用当前配置重新规划")
    if proposal.get("status") == RESCHEDULED:
        raise ValueError("日程已变更，请使用新时段候选重新预览")
    if proposal.get("status") == WITHDRAWN:
        raise ValueError("该候选的观测窗口已被新日程占满，不能提交")
    now = utcnow() if now is None else now.astimezone(timezone.utc)
    _, time_error = proposal_timing(proposal, now=now)
    if time_error:
        raise ValueError(time_error)
    base_id = base_version["id"] if base_version is not None else None
    base_items = base_version["items"] if base_version is not None else []
    target = get_target(connection, proposal["target_id"])
    name = target["name"] if target is not None else None
    candidate = {
        "id": "cand-" + proposal["id"],
        "kind": KIND_PROPOSAL,
        "label": target_label(name, proposal["target_id"], fallback="未命名任务"),
        "start_utc": proposal["start_utc"],
        "end_utc": proposal["end_utc"],
        "locked": False,
        "proposal_id": proposal["id"],
        "setup_seconds": proposal["setup_seconds"],
        "setup_scope": proposal["setup_scope"],
        "source": "proposal",
    }
    integration = _interval(candidate)
    occupied = _occupied_interval(integration, candidate["setup_seconds"])
    unschedulable = []
    blocked = None
    for item in base_items:
        if _blocks_observation(item) and (conflict := _reservation_conflict(integration, occupied, item)):
            blocked = conflict[1]
            break
    removed: list[dict[str, Any]] = []
    if blocked is None:
        max_duration = profile["constraints"]["max_continuous_seconds"]
        for item in base_items:
            if reason := _removal_reason(item, integration, max_duration):
                removed.append({"item": item, "reason": reason})
    if blocked:
        unschedulable.append({"proposal_id": proposal["id"], "reason": blocked})
    removed_ids = {item["item"]["id"] for item in removed}
    items_after = [item for item in base_items if item["id"] not in removed_ids]
    if blocked is None:
        items_after.append(candidate)
    validation = validate_items(items_after, profile)
    if blocked:
        validation["ok"] = False
        validation["violations"].append(
            {"code": "unschedulable", "item_id": candidate["id"], "message": blocked}
        )
    diff = {
        "added": [candidate] if blocked is None else [],
        "removed": removed,
        "kept": [item for item in base_items if item["id"] not in removed_ids],
        "moved": [],
        "unschedulable": unschedulable,
        "warnings": (
            ["科学评分低或被标记未知，不影响用户最终科学决定"] if proposal.get("u_value") is None else []
        ),
    }
    preview_id = stable_id("prev", workspace_id, proposal["id"], base_id, iso(now), uuid.uuid4().hex[:8])
    preview = {
        "id": preview_id,
        "workspace_id": workspace_id,
        "base_version_id": base_id,
        "proposal_id": proposal["id"],
        "diff": diff,
        "validation": validation,
        "status": READY if (blocked is None and validation["ok"]) else BLOCKED,
        "created_at": now.isoformat(),
        "expires_at": (now + timedelta(minutes=10)).isoformat(),
    }
    insert_preview(connection, preview)
    audit(connection, workspace_id, "preview", preview_id, "preview_created", actor, proposal["id"])
    return preview


def confirm_preview(
    connection: Any,
    *,
    workspace_id: str,
    profile: dict[str, Any],
    preview_id: str,
    idempotency_key: str,
    actor: str,
    note: str = "",
    now: datetime | None = None,
    validate_proposal: Callable[[dict[str, Any] | None], None] | None = None,
) -> dict[str, Any]:
    # Keep the proposal, preview and base-version checks in the publication transaction.
    if not connection.in_transaction:
        connection.execute("BEGIN IMMEDIATE")
    version_id = stable_id("sch", workspace_id, preview_id, idempotency_key)
    existing = find_schedule_by_idempotency(connection, workspace_id, idempotency_key)
    if existing:
        if existing["id"] != version_id:
            raise ValueError("此确认标识已用于其他预览，请重新打开当前预览。")
        return {"status": IDEMPOTENT, "version": existing}
    preview = get_preview(connection, workspace_id, preview_id)
    if not preview:
        raise ValueError("预览不存在或不属于当前工作区")
    if preview["status"] == REJECTED:
        raise ValueError("该预览已拒绝，无法发布。")
    latest = latest_schedule(connection, workspace_id)
    if latest is not None and has_scheduled_proposal(latest, preview["proposal_id"]):
        return {"status": ALREADY_SCHEDULED, "version": latest}
    if preview["status"] != READY or not preview["validation"].get("ok"):
        raise ValueError("预览未通过独立校验，不能发布")
    current_proposal = get_proposal(connection, workspace_id, preview["proposal_id"])
    if validate_proposal is not None:
        validate_proposal(current_proposal)
    if current_proposal and current_proposal.get("status") == SUPERSEDED:
        raise ValueError("预览中的方案已被轨道更新替代，请打开最新方案重新预览")
    if current_proposal and current_proposal.get("status") == PROFILE_CHANGED:
        raise ValueError("预览中的方案使用历史设备参数，请使用当前配置重新规划")
    if current_proposal and current_proposal.get("status") == RESCHEDULED:
        raise ValueError("预览中的候选已被新时段候选替代，请重新预览")
    if current_proposal and current_proposal.get("status") == WITHDRAWN:
        raise ValueError("预览中的候选已被新日程占满，不能继续提交")
    now = utcnow() if now is None else now.astimezone(timezone.utc)
    _, time_error = preview_timing(preview, current_proposal, now=now)
    if time_error:
        raise ValueError(time_error)
    base_id = latest["id"] if latest is not None else None
    if base_id != preview["base_version_id"]:
        raise ValueError("基准日程版本已变化，必须重新预览")
    diff = preview["diff"]
    if diff is None:
        raise ValueError(preview["diff_error"] + "，请重新生成预览")
    items = apply_schedule_diff(latest["items"] if latest is not None else [], diff)
    validation = validate_items(items, profile)
    if not validation["ok"]:
        raise ValueError("最终计划未通过独立校验：" + validation["violations"][0]["message"])
    version = {
        "id": version_id,
        "workspace_id": workspace_id,
        "base_version_id": base_id,
        "status": PUBLISHED,
        "actor": actor,
        "idempotency_key": idempotency_key,
        "items": items,
        "validation": validation,
        "diff": preview["diff"],
        "created_at": iso(now),
    }
    insert_schedule_version(connection, version)
    insert_decision(
        connection,
        workspace_id=workspace_id,
        proposal_id=preview["proposal_id"],
        action="accepted",
        actor=actor,
        note=note,
    )
    update_preview_status(connection, workspace_id, preview_id, CONFIRMED)
    audit(connection, workspace_id, "schedule", version["id"], "schedule_published", actor, preview["proposal_id"])
    return {"status": PUBLISHED, "version": version}


def apply_schedule_diff(items: list[dict[str, Any]], diff: dict[str, Any]) -> list[dict[str, Any]]:
    removed_ids = {entry["item"]["id"] for entry in diff["removed"]}
    return [item for item in items if item["id"] not in removed_ids] + diff["added"]


def reject_proposal(
    connection: Any,
    *,
    workspace_id: str,
    preview_id: str,
    actor: str,
    note: str = "",
) -> dict[str, Any]:
    if not connection.in_transaction:
        connection.execute("BEGIN IMMEDIATE")
    preview = get_preview(connection, workspace_id, preview_id)
    if not preview:
        raise ValueError("预览不存在或不属于当前工作区")
    if preview["status"] == REJECTED:
        return {"status": REJECTED, "schedule_changed": False}
    if preview["status"] not in {READY, BLOCKED}:
        raise ValueError("预览已结束，请查看已发布的日程")
    current = latest_schedule(connection, workspace_id)
    if current is not None and has_scheduled_proposal(current, preview["proposal_id"]):
        return {"status": ALREADY_SCHEDULED, "version": current, "schedule_changed": False}
    insert_decision(
        connection,
        workspace_id=workspace_id,
        proposal_id=preview["proposal_id"],
        action=REJECTED,
        actor=actor,
        note=note,
    )
    update_preview_status(connection, workspace_id, preview_id, REJECTED)
    audit(connection, workspace_id, "preview", preview_id, "user_rejected", actor, note)
    return {"status": REJECTED, "schedule_changed": False}

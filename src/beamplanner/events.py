from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .models import Window
from .proposals import build_proposal, rank_proposals
from .storage import (
    audit,
    find_event,
    insert_event,
    insert_notification,
    insert_proposals,
    insert_snapshot,
    update_event,
    update_proposals_status,
    upsert_target,
)
from .utils import iso, json_dumps, parse_iso, sha256_text, stable_id, utcnow


def load_fixture_events(path: Path) -> list[dict[str, Any]]:
    with path.open(encoding="utf-8") as handle:
        data = json.load(handle)
    return data.get("events", [])


def _event_window(event: dict[str, Any]) -> Window | None:
    nominal = event.get("nominal_window")
    if not nominal:
        return None
    return Window(
        start=parse_iso(nominal["start_utc"]),
        end=parse_iso(nominal["end_utc"]),
        max_elevation_deg=float(nominal.get("max_elevation_deg", 0.0)),
        min_range_au=float(nominal.get("distance_au", 0.0)),
        coarse_step_s=int(nominal.get("step_s", 3600)),
        method="range_rate",
        quality={"source": "event_nominal", "is_nominal": True},
    )


def _event_target(event: dict[str, Any]) -> dict[str, Any] | None:
    raw = event.get("target")
    if not raw:
        return None
    target = dict(raw)
    target.setdefault("id", stable_id("tgt", target.get("canonical_id", event["key"])))
    target.setdefault("name", target.get("canonical_id", "未命名目标"))
    target.setdefault("aliases", [])
    target.setdefault("object_type", "asteroid")
    target.setdefault("orbit_version", event.get("event_version", 1))
    target.setdefault("elements", {})
    target.setdefault("physical", {})
    target.setdefault("covariance", {})
    target.setdefault("covariance_status", "unknown")
    target.setdefault("source", "fixture")
    target.setdefault("is_synthetic", True)
    return target


def _event_proposals(
    *,
    workspace_id: str,
    profile: dict[str, Any],
    event: dict[str, Any],
    target: dict[str, Any],
) -> list[dict[str, Any]]:
    window = _event_window(event)
    if window is None:
        return []
    proposals = []
    for duration in (300, 900, 1800):
        proposal = build_proposal(
            workspace_id=workspace_id,
            profile=profile,
            target=target,
            window=window,
            duration_s=duration,
            catalog_version_id=None,
            event_id=event["id"],
            nominal=bool(event.get("nominal_only", False)),
            now=utcnow(),
        )
        if proposal:
            proposals.append(proposal)
    return proposals


def _notification_body(event: dict[str, Any], proposals: list[dict[str, Any]]) -> str:
    grouped = rank_proposals(proposals)
    if grouped["utility"]:
        best = grouped["utility"][0]
        return (
            f"收益量化轨：{event['target_name']}，建议 {best['duration_s']} 秒，"
            f"G={best['g_nats']:.4f} nats，U={best['u_value']:.3f}，"
            f"窗口截止 {best['expires_at']}。"
        )
    if grouped["feasibility_urgency"]:
        best = grouped["feasibility_urgency"][0]
        return (
            f"可行性—紧迫性轨：{event['target_name']}，G 不可用，"
            f"机会截止 {best['expires_at']}，建议 {best['duration_s']} 秒；"
            "不提供定量科学收益。"
        )
    return f"待补信息：{event['target_name']} 的几何或关键参数不足，暂不能形成可执行方案。"


def ingest_event(
    connection: Any,
    *,
    workspace_id: str,
    profile: dict[str, Any],
    event: dict[str, Any],
    backfill: bool = False,
    actor: str = "source-sync",
) -> dict[str, Any]:
    dedupe_key = f"{event.get('source', 'fixture')}:{event['key']}:{event.get('event_version', 1)}"
    existing = find_event(connection, workspace_id, dedupe_key)
    if existing:
        return {"status": "duplicate", "event_id": existing["id"], "notifications": 0, "proposals": 0}

    target = _event_target(event)
    if target:
        upsert_target(connection, target)
    fetched_at = event.get("fetched_at") or utcnow().isoformat()
    snapshot_payload = {"event": event}
    snapshot_id = insert_snapshot(
        connection,
        workspace_id=workspace_id,
        source=event.get("source", "fixture"),
        url=event.get("source_url", ""),
        fetched_at=fetched_at,
        http_status=200,
        sha256=sha256_text(json_dumps(snapshot_payload)),
        payload=snapshot_payload,
        license_text=event.get("license", "团队合成测试事件"),
        notes=event.get("notes", ""),
    )
    if target:
        target["source_snapshot_id"] = snapshot_id
        upsert_target(connection, target)
    event_id = "evt-" + stable_id("evt", workspace_id, dedupe_key).split("-", 1)[1]
    row = {
        "id": event_id,
        "workspace_id": workspace_id,
        "target_id": target["id"] if target else None,
        "event_type": event.get("event_type", "new_discovery"),
        "event_version": event.get("event_version", 1),
        "discovered_at": event.get("discovered_at"),
        "published_at": event.get("published_at"),
        "fetched_at": fetched_at,
        "processed_at": utcnow().isoformat(),
        "dedupe_key": dedupe_key,
        "ranking_mode": "information_needed",
        "g_status": "unknown",
        "feasibility_status": "unknown",
        "status": "active",
        "payload": event,
    }
    insert_event(connection, row)
    audit(connection, workspace_id, "event", event_id, "event_ingested", actor, event.get("key", ""))

    proposals: list[dict[str, Any]] = []
    if target:
        proposals = _event_proposals(
            workspace_id=workspace_id,
            profile=profile,
            event={**event, "id": event_id, "target_name": target["name"]},
            target=target,
        )
        if event.get("event_type") == "orbit_update":
            update_proposals_status(
                connection,
                workspace_id,
                [
                    proposal["id"]
                    for proposal in connection.execute(
                        "SELECT id FROM proposals WHERE workspace_id = ? AND target_id = ? AND status = 'active'",
                        (workspace_id, target["id"]),
                    ).fetchall()
                ],
                "superseded",
            )
        insert_proposals(connection, proposals)

    grouped = rank_proposals(proposals)
    if grouped["utility"]:
        ranking_mode = "utility"
        g_status = "known"
        feasibility = "qualified"
    elif grouped["feasibility_urgency"]:
        ranking_mode = "feasibility_urgency"
        g_status = "unknown"
        feasibility = "nominal"
    else:
        ranking_mode = "information_needed"
        g_status = "unknown"
        feasibility = "unknown"
    update_event(
        connection,
        workspace_id,
        event_id,
        ranking_mode=ranking_mode,
        g_status=g_status,
        feasibility_status=feasibility,
        payload={**event, "proposal_ids": [proposal["id"] for proposal in proposals]},
    )

    notifications = 0
    if not backfill:
        target_name = target["name"] if target else event.get("key", "未知事件")
        best = (grouped["utility"] or grouped["feasibility_urgency"] or [None])[0]
        notif_key = f"{dedupe_key}:notify"
        created = insert_notification(
            connection,
            workspace_id=workspace_id,
            event_id=event_id,
            proposal_id=best["id"] if best else None,
            type=event.get("event_type", "new_discovery"),
            dedupe_key=notif_key,
            title=f"新目标响应：{target_name}",
            body=_notification_body({**event, "target_name": target_name}, proposals),
        )
        notifications = 1 if created is not None else 0
        audit(connection, workspace_id, "event", event_id, "notification_created", actor)
    return {
        "status": "inserted",
        "event_id": event_id,
        "proposals": len(proposals),
        "notifications": notifications,
        "ranking_mode": ranking_mode,
        "g_status": g_status,
        "feasibility_status": feasibility,
    }


def ingest_fixture_events(
    connection: Any,
    *,
    workspace_id: str,
    profile: dict[str, Any],
    path: Path,
    backfill: bool = False,
    only_keys: set[str] | None = None,
    actor: str = "fixture",
) -> dict[str, Any]:
    events = load_fixture_events(path)
    created = []
    for event in events:
        if only_keys and event["key"] not in only_keys:
            continue
        if backfill and not event.get("backfill", False):
            continue
        result = ingest_event(
            connection,
            workspace_id=workspace_id,
            profile=profile,
            event=event,
            backfill=backfill,
            actor=actor,
        )
        created.append(result)
    return {
        "attempted": len(created),
        "inserted": sum(1 for item in created if item["status"] == "inserted"),
        "duplicate": sum(1 for item in created if item["status"] == "duplicate"),
        "notifications": sum(item.get("notifications", 0) for item in created),
        "results": created,
    }
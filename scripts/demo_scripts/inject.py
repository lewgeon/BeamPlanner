from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from beamplanner_status import ACTIVE, UNKNOWN
from beamplanner.config import project_path
from beamplanner.demo import synthetic_target
from beamplanner.events import ingest_event
from beamplanner.live_event import build_event_from_target
from beamplanner.models import target_label
from beamplanner.proposals import rank_proposals
from beamplanner.storage import get_event, list_proposals

_BUILTIN_TARGETS: dict[str, tuple[int, str, list[str], str, str]] = {
    "demo-xa1": (2, "2027 XA1", ["XA1"], "2027-01-29T00:00:00Z", "2027-01-31T00:00:00Z"),
    "demo-qb2": (11, "2027 QB2", ["QB2"], "2027-03-14T00:00:00Z", "2027-03-16T00:00:00Z"),
}


def _builtin_target(name: str) -> dict[str, Any]:
    index, display_name, aliases, _, _ = _BUILTIN_TARGETS[name]
    target = dict(synthetic_target(index))
    target.update(
        {
            "id": f"tgt-demo-{name.removeprefix('demo-')}",
            "canonical_id": f"SIM-{name.removeprefix('demo-').upper()}",
            "name": display_name,
            "aliases": aliases,
            "source": "synthetic",
            "is_synthetic": True,
        }
    )
    return target


def _load_target(value: str) -> tuple[str, dict[str, Any]]:
    candidate = project_path(value)
    if candidate.is_file():
        data = json.loads(candidate.read_text(encoding="utf-8"))
        target = data.get("target", data) if isinstance(data, dict) else None
        if not isinstance(target, dict) or not target.get("id"):
            raise ValueError(f"{candidate} 未包含带 id 的 target 对象")
        return target_label(target.get("name"), target["id"]), target
    if value not in _BUILTIN_TARGETS:
        raise ValueError(f"未知目标 {value!r}；可选：" + "、".join(_BUILTIN_TARGETS))
    return value, _builtin_target(value)


def _format_number(value: Any) -> str:
    return UNKNOWN if value is None else f"{float(value):.4f}"


def inject(
    connection,
    workspace_id: str,
    profile: dict[str, Any],
    target_value: str,
    *,
    start: str | None = None,
    end: str | None = None,
    coarse_step: int | None = None,
    refine_step: int | None = None,
) -> dict[str, Any]:
    label, target = _load_target(target_value)
    survey = profile["survey"]
    if start is None and end is None and target_value in _BUILTIN_TARGETS:
        *_, start, end = _BUILTIN_TARGETS[target_value]
    if start is None or end is None:
        raise ValueError("请同时提供搜索区间 --start 和 --end")
    event = build_event_from_target(
        target,
        start,
        end,
        coarse_step_s=int(survey["coarse_step_s"] if coarse_step is None else coarse_step),
        refine_step_s=int(survey["refine_step_s"] if refine_step is None else refine_step),
    )
    result = ingest_event(
        connection,
        workspace_id=workspace_id,
        profile=profile,
        event=event,
        actor="demo/inject",
    )
    proposals = [proposal for proposal in list_proposals(connection, workspace_id, event_id=result["event_id"])
                 if proposal["status"] == ACTIVE]
    grouped = rank_proposals(proposals)
    best = next((items[0] for items in grouped.values() if items), None)
    return {
        "label": label,
        "assessment": get_event(connection, workspace_id, result["event_id"])["payload"],
        "result": result,
        "proposals": proposals,
        "best": best,
    }


def print_result(db_path: Path, workspace_id: str, workspace_name: str, payload: dict[str, Any]) -> None:
    result = payload["result"]
    best = payload["best"]
    assessment = payload["assessment"]
    window = assessment.get("assessment_window")
    print(f"数据库：{db_path}")
    print(f"工作区：{workspace_id}（{workspace_name}）")
    print(f"目标：{payload['label']}（合成）")
    print(f"结果：{result['status']}")
    print(f"event_id={result['event_id']}")
    print(f"proposal_id={best['id'] if best else 'none'}")
    print(f"proposals={len(payload['proposals'])}")
    if window is not None:
        print(f"window={window['start_utc']} ~ {window['end_utc']}")
        print(f"max_elevation_deg={window['max_elevation_deg']:.3f}")
        print(f"distance_au={window['min_range_au']:.6f}")
    if not payload["proposals"]:
        print(f"评估：{assessment['assessment_note']}")
    print(f"g_nats={_format_number(best.get('g_nats')) if best else UNKNOWN}")
    print(f"u_value={_format_number(best.get('u_value')) if best else UNKNOWN}")
    print(f"notifications={result['notifications']}")

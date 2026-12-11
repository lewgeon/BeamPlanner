from __future__ import annotations

import calendar
import json
import math
import time
from dataclasses import dataclass
from datetime import date
from typing import Any

from . import sources, storage
from .utils import json_dumps, sha256_text, stable_id, utcnow_iso

STATE_KEY = "target_library_state"
DEFAULT_DISTANCE_AU = 0.2
DEFAULT_SAMPLE_SIZE = 10
MAX_SAMPLE_SIZE = 20


@dataclass(frozen=True)
class ImportRequest:
    start: date | None
    years: int | None
    distance_au: float | None
    sample_size: int | None
    resume: bool
    refresh_range: bool

    def validate(self) -> None:
        if self.distance_au is not None and (not math.isfinite(self.distance_au) or self.distance_au <= 0):
            raise ValueError("--dist-max 需要大于零的有限数值（AU）")
        if self.years is not None and not 1 <= self.years <= 100:
            raise ValueError("--years 需要 1 至 100 的整数")
        if self.sample_size is not None and not DEFAULT_SAMPLE_SIZE <= self.sample_size <= MAX_SAMPLE_SIZE:
            raise ValueError("--evaluate-limit 需要 10 至 20 的整数")
        if self.resume and (self.refresh_range or any(value is not None for value in (
            self.start, self.years, self.distance_au, self.sample_size,
        ))):
            raise ValueError("--resume 使用已保存的查询范围和样本批次，请去掉范围与配额选项")
        if self.refresh_range and (self.start is not None or self.years is not None or self.sample_size is not None):
            raise ValueError("--refresh-range 沿用已保存的日期和样本配额")


def library_state(connection: Any) -> dict[str, Any] | None:
    row = connection.execute(
        "SELECT value, (SELECT COUNT(*) FROM target_library_details WHERE sbdb_snapshot_id IS NOT NULL) "
        "AS sbdb_ready_count FROM meta WHERE key = ?", (STATE_KEY,),
    ).fetchone()
    if row is None:
        return None
    return {**json.loads(row["value"]), "sbdb_ready_count": row["sbdb_ready_count"]}


def _save_state(connection: Any, state: dict[str, Any]) -> None:
    connection.execute(
        "INSERT INTO meta(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (STATE_KEY, json_dumps(state)),
    )


def equipment_distance(connection: Any) -> float | None:
    profiles = [storage.latest_profile(connection, row["id"])
                for row in connection.execute("SELECT id FROM workspaces")]
    return max((profile["station"]["max_range_au"] for profile in profiles if profile is not None), default=None)


def prepare_batch(connection: Any | None, request: ImportRequest, *, today: date) -> tuple[dict[str, Any], bool]:
    """Resolve query parameters once, then record them before requesting data."""
    previous = library_state(connection) if connection is not None else None
    if request.resume:
        if previous is None or previous["status"] == "complete":
            raise ValueError("没有待续跑批次，请运行初始化或 --refresh-range")
        return previous, False
    if previous is not None and previous["status"] != "complete":
        raise ValueError("已有未完成批次，请使用 --resume")

    if request.distance_au is not None:
        distance, threshold_source = request.distance_au, "cli"
    else:
        configured = equipment_distance(connection) if connection is not None else None
        distance, threshold_source = ((configured, "equipment") if configured is not None
                                      else (DEFAULT_DISTANCE_AU, "default"))

    if request.refresh_range:
        if previous is None or distance <= previous["dist_max_au"]:
            raise ValueError("--refresh-range 需要已完成批次及更大的 CAD 查询距离")
        start = date.fromisoformat(previous["cad_year_start"])
        end = date.fromisoformat(previous["cad_year_end"])
        sample_size = previous["evaluate_limit"]
    elif previous is not None and request.start is None and request.years is None:
        if distance <= previous["dist_max_au"] and (
            request.sample_size is None or request.sample_size == previous["evaluate_limit"]
        ):
            return previous, True
        raise ValueError("扩大 CAD 查询距离请使用 --refresh-range；已有批次保留原样本配额")
    else:
        start = request.start if request.start is not None else today
        years = request.years if request.years is not None else 1
        if start.year + years > date.max.year:
            raise ValueError("--start 与 --years 超出支持的日期范围")
        end_day = min(start.day, calendar.monthrange(start.year + years, start.month)[1])
        end = start.replace(year=start.year + years, day=end_day)
        sample_size = request.sample_size if request.sample_size is not None else DEFAULT_SAMPLE_SIZE

    batch_id = stable_id("cad-library", start.isoformat(), end.isoformat(), distance, sample_size)
    if previous is not None and previous["batch_id"] == batch_id:
        return previous, True
    if previous is not None and not request.refresh_range:
        raise ValueError("已有真实目标库；本期可通过 --refresh-range 扩大原区间的查询距离")
    return {
        "batch_id": batch_id, "status": "partial", "source": "real", "initialized_at": utcnow_iso(),
        "dist_max_au": distance, "threshold_source": threshold_source,
        "cad_year_start": start.isoformat(), "cad_year_end": end.isoformat(), "evaluate_limit": sample_size,
        "cad_snapshot_sha256": None, "cad_event_count": 0, "unique_target_count": 0,
        "selected_target_count": 0, "sbdb_ready_count": previous["sbdb_ready_count"] if previous is not None else 0,
        "selected_designations": [],
        "completed_designations": [], "failed_designations": {}, "zero_result_designations": [],
        "cad_query_empty": False, "cad_error": None,
        "cad_elapsed_s": 0.0, "sbdb_elapsed_s": 0.0,
    }, False


def _snapshot(connection: Any, source: str, url: str, raw: str, status: int) -> tuple[int, str]:
    digest = sha256_text(raw)
    connection.execute(
        "INSERT INTO global_source_snapshots(source, url, fetched_at, http_status, sha256, license, payload) "
        "VALUES(?, ?, ?, ?, ?, ?, ?) ON CONFLICT(source, url, sha256) DO NOTHING",
        (source, url, utcnow_iso(), status, digest, "JPL SSD API Fair Use Policy", raw),
    )
    row = connection.execute("SELECT id FROM global_source_snapshots WHERE source=? AND url=? AND sha256=?",
                             (source, url, digest)).fetchone()
    return row["id"], digest


def _target_id(designation: str) -> str:
    return stable_id("tgt", "jpl", designation)


def _save_cad_target(connection: Any, row: dict[str, Any], snapshot_id: int) -> None:
    target_id = _target_id(row["designation"])
    target = storage.get_target(connection, target_id)
    if target is None:
        storage.upsert_target(connection, {
            "id": target_id, "canonical_id": target_id, "name": row["fullname"], "aliases": [row["designation"]],
            "object_type": "asteroid", "orbit_version": "", "elements": {}, "covariance": {},
            "covariance_status": "unknown", "physical": {"diameter_km": row["diameter_km"]},
            "source": "jpl_cad", "is_synthetic": False,
        })
    elif target["source"] == "jpl_cad":
        target.update(name=row["fullname"], physical={"diameter_km": row["diameter_km"]})
        storage.upsert_target(connection, target)
    connection.execute(
        "INSERT INTO target_library_details(target_id, designation, cad_snapshot_id, approach) VALUES(?, ?, ?, ?) "
        "ON CONFLICT(target_id) DO UPDATE SET cad_snapshot_id=excluded.cad_snapshot_id, approach=excluded.approach "
        "WHERE target_library_details.sbdb_snapshot_id IS NULL",
        (target_id, row["designation"], snapshot_id, json_dumps(row)),
    )


def _fetch_cad(connection: Any, state: dict[str, Any]) -> None:
    started = time.perf_counter()
    end = date.fromisoformat(state["cad_year_end"])
    url = (sources.cad_url(state["cad_year_start"], end.isoformat(), state["dist_max_au"])
           + "&kind=a&body=Earth&neo=true")
    try:
        payload, raw, http_status = sources.fetch_json(url)
        count, rows = sources.parse_cad_response(payload, before_date=end)
    except ValueError as exc:
        state.update(status="failed", cad_error=str(exc))
        state["cad_elapsed_s"] += time.perf_counter() - started
        with storage.write_transaction(connection):
            _save_state(connection, state)
        return

    with storage.write_transaction(connection):
        snapshot_id, digest = _snapshot(connection, "jpl_cad", url, raw, http_status)
        for row in rows:
            _save_cad_target(connection, row, snapshot_id)
        ready = {row["designation"] for row in connection.execute(
            "SELECT designation FROM target_library_details WHERE sbdb_snapshot_id IS NOT NULL"
        )}
        candidates = sorted((row for row in rows if row["designation"] not in ready), key=lambda row: (
            row["diameter_km"] is None, row["distance_au"] if row["distance_au"] is not None else math.inf,
            row["designation"],
        ))
        remaining = max(0, state["evaluate_limit"] - len(ready))
        selected = [row["designation"] for row in candidates[:remaining]]
        state.update(status="partial", cad_error=None, cad_snapshot_sha256=digest, cad_query_empty=count == 0,
                     cad_event_count=count, unique_target_count=len(rows),
                     selected_designations=selected, selected_target_count=len(selected), sbdb_ready_count=len(ready))
        state["cad_elapsed_s"] += time.perf_counter() - started
        _save_state(connection, state)


def _fetch_detail(connection: Any, state: dict[str, Any], designation: str) -> None:
    started = time.perf_counter()
    url = sources.sbdb_url(designation)
    try:
        payload, raw, http_status = sources.fetch_json(url)
        missing = payload.get("message") == "specified object was not found"
        if not missing:
            target = sources.parse_sbdb_target(payload, designation=designation, snapshot_id=None, source_url=url)
    except ValueError as exc:
        state["failed_designations"][designation] = str(exc)
        state["sbdb_elapsed_s"] += time.perf_counter() - started
        with storage.write_transaction(connection):
            _save_state(connection, state)
        return

    with storage.write_transaction(connection):
        snapshot_id, _ = _snapshot(connection, "jpl_sbdb", url, raw, http_status)
        if missing:
            state["zero_result_designations"].append(designation)
        else:
            _save_sbdb_target(connection, target, snapshot_id)
            state["sbdb_ready_count"] += 1
        state["completed_designations"].append(designation)
        state["failed_designations"].pop(designation, None)
        state["sbdb_elapsed_s"] += time.perf_counter() - started
        _save_state(connection, state)


def import_library(connection: Any, state: dict[str, Any]) -> dict[str, Any]:
    with storage.write_transaction(connection):
        _save_state(connection, state)
    if state["cad_snapshot_sha256"] is None:
        _fetch_cad(connection, state)
        if state["status"] == "failed":
            return state
    for designation in state["selected_designations"]:
        if designation not in state["completed_designations"]:
            _fetch_detail(connection, state, designation)
    state["status"] = "partial" if state["failed_designations"] else "complete"
    with storage.write_transaction(connection):
        _save_state(connection, state)
    return state


def _save_sbdb_target(connection: Any, target: dict[str, Any], snapshot_id: int) -> None:
    target_id = target["id"]
    current = storage.get_target(connection, target_id)
    target.update(canonical_id=current["canonical_id"], aliases=current["aliases"], source="jpl_cad+sbdb",
                  source_snapshot_id=current["source_snapshot_id"])
    if target["physical"]["diameter_km"] is None:
        cad = connection.execute("SELECT approach FROM target_library_details WHERE target_id=?", (target_id,)).fetchone()
        target["physical"]["diameter_km"] = json.loads(cad["approach"])["diameter_km"]
    # An existing event retains its workspace snapshot as the event input.
    if current["source_snapshot_id"] is None:
        storage.upsert_target(connection, target)
    connection.execute("UPDATE target_library_details SET sbdb_snapshot_id=?, sbdb_target=? WHERE target_id=?",
                       (snapshot_id, json_dumps(target), target_id))


def backfill_orbits(connection: Any, *, dry_run: bool = False) -> dict[str, Any]:
    state = library_state(connection)
    if state is None or state["status"] != "complete":
        raise ValueError("请先完成 CAD 目标库初始化")
    pending = [row["designation"] for row in connection.execute(
        "SELECT designation FROM target_library_details WHERE sbdb_snapshot_id IS NULL ORDER BY designation"
    )]
    result = {"pending_count": len(pending), "imported_count": 0, "sbdb_ready_count": state["sbdb_ready_count"],
              "failed_designations": {}, "zero_result_designations": []}
    if dry_run or not pending:
        return result

    url = sources.sbdb_query_url()
    payload, raw, status = sources.fetch_json(url)
    rows = sources.sbdb_query_rows(payload)
    targets = {}
    for designation in pending:
        if designation not in rows:
            result["zero_result_designations"].append(designation)
            continue
        try:
            targets[designation] = sources.parse_sbdb_query_target(rows[designation], designation=designation,
                                                                  source_url=url)
        except ValueError as exc:
            result["failed_designations"][designation] = str(exc)

    with storage.write_transaction(connection):
        state = library_state(connection)
        if state["status"] != "complete":
            raise ValueError("CAD 目标库正在更新，请完成更新后再补取轨道")
        pending_now = {row["designation"] for row in connection.execute(
            "SELECT designation FROM target_library_details WHERE sbdb_snapshot_id IS NULL"
        )}
        targets = {key: target for key, target in targets.items() if key in pending_now}
        snapshot_id, _ = _snapshot(connection, "jpl_sbdb", url, raw, status)
        for target in targets.values():
            _save_sbdb_target(connection, target, snapshot_id)
        result["imported_count"] = len(targets)
        result["sbdb_ready_count"] = state["sbdb_ready_count"] + len(targets)
        state["sbdb_ready_count"] = result["sbdb_ready_count"]
        state["zero_result_designations"] = [key for key in state["zero_result_designations"] if key not in targets]
        _save_state(connection, state)
    return result


def library_details(connection: Any) -> dict[str, dict[str, Any]]:
    return {row["target_id"]: {**dict(row), "approach": json.loads(row["approach"]),
                              "sbdb_target": json.loads(row["sbdb_target"]) if row["sbdb_target"] is not None else None}
            for row in connection.execute("SELECT * FROM target_library_details")}


def get_library_target(connection: Any, target_id: str) -> dict[str, Any] | None:
    row = connection.execute("SELECT sbdb_target FROM target_library_details WHERE target_id=?", (target_id,)).fetchone()
    return json.loads(row["sbdb_target"]) if row is not None and row["sbdb_target"] is not None else None


def snapshot_sources(connection: Any, references: dict[str, int | None]) -> list[dict[str, Any]]:
    records = []
    for snapshot_id in references.values():
        if snapshot_id is None:
            continue
        row = connection.execute(
            "SELECT id, source, url, fetched_at, sha256 FROM global_source_snapshots WHERE id=?", (snapshot_id,),
        ).fetchone()
        if row is not None:
            records.append(dict(row))
    return records

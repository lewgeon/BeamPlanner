from __future__ import annotations

import json
import math
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from . import __version__
from .storage import insert_snapshot
from .utils import iso, json_dumps, sha256_text, stable_id, utcnow

CAD_URL = "https://ssd-api.jpl.nasa.gov/cad.api"
SBDB_URL = "https://ssd-api.jpl.nasa.gov/sbdb.api"
SCOUT_DOC_URL = "https://ssd-api.jpl.nasa.gov/doc/scout.html"
J2000_JD = 2451545.0


def fetch_json(url: str) -> tuple[dict[str, Any], str, int]:
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": f"beamplanner/{__version__} (+https://github.com/lewgeon/BeamPlanner)",
            "Accept": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            body = response.read().decode("utf-8", errors="replace")
            status = response.status
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")[:2000]
        status = exc.code
        raise ValueError(f"HTTP {status}: {body[:300]}") from exc
    except (urllib.error.URLError, TimeoutError) as exc:
        raise ValueError(f"来源连接失败：{type(exc).__name__}") from exc
    try:
        payload = json.loads(body)
    except ValueError as exc:
        raise ValueError("来源返回不是 JSON") from exc
    if not isinstance(payload, dict):
        raise ValueError("来源 JSON 顶层不是对象")
    return payload, body, status


def cad_url(start: str, end: str, dist_max_au: float = 0.2) -> str:
    return (
        f"{CAD_URL}?date-min={start}&date-max={end}&diameter=true"
        f"&fullname=true&sort=date&dist-max={dist_max_au}"
    )


def sbdb_url(designation: str) -> str:
    return (
        f"{SBDB_URL}?sstr={urllib.parse.quote(str(designation))}"
        "&full-prec=true&phys-par=1"
    )


def fetch_cad_snapshot(
    connection: Any,
    *,
    workspace_id: str,
    start: str,
    end: str,
    dist_max_au: float = 0.2,
) -> dict[str, Any]:
    url = cad_url(start, end, dist_max_au=dist_max_au)
    payload, raw, status = fetch_json(url)
    fetched_at = iso(utcnow())
    digest = sha256_text(raw)
    snapshot_id = insert_snapshot(
        connection,
        workspace_id=workspace_id,
        source="jpl_cad",
        url=url,
        fetched_at=fetched_at,
        http_status=status,
        sha256=digest,
        payload_json=json_dumps(payload),
        license_text="JPL SSD API 使用政策；仅保存响应快照，不转售",
        notes="CAD 接近事件，不等于雷达可测性或威胁结论",
    )
    return {
        "dry_run": False,
        "snapshot_id": snapshot_id,
        "url": url,
        "http_status": status,
        "fetched_at": fetched_at,
        "sha256": digest,
        "count": len(payload.get("data", [])),
        "fields": payload.get("fields", []),
        "rows": parse_cad_rows(payload),
    }


def _optional_float(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def _finite_float(value: Any, field: str) -> float:
    number = _optional_float(value)
    if number is None:
        raise ValueError(f"SBDB 字段 {field} 缺失或不是有限数值")
    return number


def j2000_mean_anomaly(ma_deg: float, epoch_jd: float, period_days: float) -> float:
    """把 SBDB 在历元时刻的平近点角换算到 J2000。"""
    return (float(ma_deg) - 360.0 * (float(epoch_jd) - J2000_JD) / float(period_days)) % 360.0


def parse_cad_rows(payload: dict[str, Any]) -> list[dict[str, Any]]:
    fields = payload.get("fields")
    rows = payload.get("data")
    if not isinstance(fields, list) or not isinstance(rows, list):
        raise ValueError("CAD 响应缺少 fields 或 data")
    index = {name: i for i, name in enumerate(fields)}
    for key in ("des", "jd", "cd", "dist"):
        if key not in index:
            raise ValueError(f"CAD 响应缺少字段 {key}")
    chosen: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    for row in rows:
        if not isinstance(row, list) or len(row) < len(fields):
            continue
        des = str(row[index["des"]] or "").strip()
        if not des:
            continue
        entry = {
            "designation": des,
            "orbit_id": row[index["orbit_id"]] if "orbit_id" in index else None,
            "tdb_jd": _optional_float(row[index["jd"]]),
            "approach_tdb": row[index["cd"]],
            "distance_au": _optional_float(row[index["dist"]]),
            "v_rel_kms": _optional_float(row[index["v_rel"]]) if "v_rel" in index else None,
            "h_mag": _optional_float(row[index["h"]]) if "h" in index else None,
            "diameter_km": _optional_float(row[index["diameter"]]) if "diameter" in index else None,
            "fullname": str(row[index["fullname"]]).strip() if "fullname" in index else des,
        }
        previous = chosen.get(des)
        if previous is None:
            chosen[des] = entry
            order.append(des)
        elif _cad_anchor_is_closer(entry, previous):
            chosen[des] = entry
    return [chosen[des] for des in order]


def _cad_anchor_is_closer(candidate: dict[str, Any], current: dict[str, Any]) -> bool:
    distance, previous = candidate["distance_au"], current["distance_au"]
    if distance is None:
        return False
    if previous is None:
        return True
    if distance != previous:
        return distance < previous
    moment, previous_moment = candidate["tdb_jd"], current["tdb_jd"]
    if moment is None:
        return False
    if previous_moment is None:
        return True
    return moment < previous_moment


def parse_sbdb_target(payload: dict[str, Any], *, designation: str, snapshot_id: int,
                      source_url: str) -> dict[str, Any]:
    """把 SBDB 轨道根数与物理参数转成项目目标结构，并换算 J2000 平近点角。"""
    obj = payload.get("object") or {}
    orbit = payload.get("orbit") or {}
    elements = orbit.get("elements")
    if not isinstance(elements, list):
        raise ValueError("SBDB 响应缺少 orbit.elements")
    values = {item.get("name"): item.get("value") for item in elements if isinstance(item, dict)}
    for key in ("a", "e", "i", "om", "w", "ma", "per"):
        if values.get(key) in (None, ""):
            raise ValueError(f"SBDB 缺少轨道根数 {key}")
    epoch_jd = _finite_float(orbit.get("epoch"), "orbit.epoch")
    period_days = _finite_float(values["per"], "per")
    a_au = _finite_float(values["a"], "a")
    phys = {item.get("name"): item.get("value") for item in (payload.get("phys_par") or [])
            if isinstance(item, dict)}
    diameter = _optional_float(phys.get("diameter"))
    albedo = _optional_float(phys.get("albedo"))
    orbit_id = obj.get("orbit_id") or orbit.get("orbit_id") or "sbdb"
    formula_period = 365.2568983 * a_au ** 1.5
    return {
        "id": stable_id("tgt", "jpl", designation),
        "name": str(obj.get("fullname") or designation).strip(),
        "object_type": "asteroid",
        "orbit_version": f"jpl-{orbit_id}",
        "covariance_status": "unknown",
        "covariance": {},
        "physical": {"diameter_km": diameter, "albedo": albedo},
        "elements": {
            "a_au": a_au,
            "e": _finite_float(values["e"], "e"),
            "i_deg": _finite_float(values["i"], "i"),
            "raan_deg": _finite_float(values["om"], "om"),
            "argp_deg": _finite_float(values["w"], "w"),
            "mean_anomaly_deg": j2000_mean_anomaly(
                _finite_float(values["ma"], "ma"), epoch_jd, period_days),
        },
        "source": "jpl_sbdb",
        "source_snapshot_id": snapshot_id,
        "source_url": source_url,
        "is_synthetic": False,
        "data_nature": "jpl_sbdb",
        "period_days": period_days,
        "period_formula_days": round(formula_period, 6),
        "period_delta_days": round(period_days - formula_period, 6),
        "epoch_tdb_jd": epoch_jd,
    }


def fetch_sbdb_snapshot(
    connection: Any,
    *,
    workspace_id: str,
    designation: str,
) -> dict[str, Any]:
    url = sbdb_url(designation)
    payload, raw, status = fetch_json(url)
    fetched_at = iso(utcnow())
    digest = sha256_text(raw)
    snapshot_id = insert_snapshot(
        connection,
        workspace_id=workspace_id,
        source="jpl_sbdb",
        url=url,
        fetched_at=fetched_at,
        http_status=status,
        sha256=digest,
        payload_json=json_dumps(payload),
        license_text="JPL SSD API 使用政策；仅保存响应快照，不转售",
        notes="SBDB 轨道根数与物理参数；历元与 tp 为 TDB",
    )
    target = parse_sbdb_target(
        payload, designation=designation, snapshot_id=snapshot_id, source_url=url)
    target["fetched_at"] = fetched_at
    target["source_sha256"] = digest
    return {
        "snapshot_id": snapshot_id,
        "url": url,
        "http_status": status,
        "fetched_at": fetched_at,
        "sha256": digest,
        "target": target,
    }

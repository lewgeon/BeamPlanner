from __future__ import annotations

import json
import math
import urllib.error
import urllib.parse
import urllib.request
from datetime import date
from http.client import IncompleteRead
from typing import Any

from . import __version__
from .storage import insert_snapshot
from .utils import iso, json_dumps, sha256_text, stable_id, utcnow

CAD_URL = "https://ssd-api.jpl.nasa.gov/cad.api"
SBDB_URL = "https://ssd-api.jpl.nasa.gov/sbdb.api"
SBDB_QUERY_URL = "https://ssd-api.jpl.nasa.gov/sbdb_query.api"
SBDB_QUERY_FIELDS = ("pdes", "spkid", "full_name", "orbit_id", "epoch", "a", "e", "i", "om", "w", "ma", "per",
                     "diameter", "albedo")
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
    except IncompleteRead as exc:
        raise ValueError("来源响应未完整接收") from exc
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


def sbdb_query_url() -> str:
    params = {"sb-group": "neo", "sb-kind": "a", "fields": ",".join(SBDB_QUERY_FIELDS), "full-prec": "1"}
    return SBDB_QUERY_URL + "?" + urllib.parse.urlencode(params)


def sbdb_query_rows(payload: dict[str, Any]) -> dict[str, dict[str, Any]]:
    fields = payload.get("fields")
    rows = payload.get("data")
    if (not isinstance(fields, list) or fields != list(SBDB_QUERY_FIELDS)
            or not isinstance(rows, list) or str(payload.get("count")) != str(len(rows))):
        raise ValueError("SBDB Query 响应的字段或条数与请求不一致")
    result = {}
    for values in rows:
        if not isinstance(values, list) or len(values) != len(fields):
            raise ValueError("SBDB Query 响应包含列数不一致的记录")
        row = dict(zip(fields, values))
        designation = row["pdes"]
        if not isinstance(designation, str) or not designation.strip() or designation.strip() in result:
            raise ValueError("SBDB Query 响应包含无效或重复的目标编号")
        result[designation.strip()] = row
    return result


def parse_sbdb_query_target(row: dict[str, Any], *, designation: str, source_url: str) -> dict[str, Any]:
    payload = {
        "object": {"fullname": row["full_name"], "orbit_id": row["orbit_id"]},
        "orbit": {"epoch": row["epoch"], "elements": [
            {"name": key, "value": row[key]} for key in ("a", "e", "i", "om", "w", "ma", "per")]},
        "phys_par": [{"name": key, "value": row[key]} for key in ("diameter", "albedo")],
    }
    return parse_sbdb_target(payload, designation=designation, snapshot_id=None, source_url=source_url)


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
    count, rows = parse_cad_response(payload)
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
        "count": count,
        "fields": payload.get("fields", []),
        "rows": rows,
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


def parse_cad_response(payload: dict[str, Any], *, before_date: date | None = None) -> tuple[int, list[dict[str, Any]]]:
    count = payload.get("count")
    if type(count) is not int or count < 0:
        raise ValueError("CAD 字段 count 需要非负整数")
    if count == 0 and ("data" not in payload or payload["data"] == []):
        return 0, []
    # J2000 is noon on 2000-01-01. A CAD date boundary is midnight in its TDB calendar.
    before_jd = J2000_JD - 0.5 + (before_date - date(2000, 1, 1)).days if before_date is not None else None
    rows = parse_cad_rows(payload, before_jd=before_jd)
    if len(payload["data"]) != count:
        raise ValueError("CAD 字段 count 与 data 的接近事件条数不一致")
    return count, rows


def parse_cad_rows(payload: dict[str, Any], *, before_jd: float | None = None) -> list[dict[str, Any]]:
    fields = payload.get("fields")
    rows = payload.get("data")
    if not isinstance(fields, list) or not isinstance(rows, list):
        raise ValueError("CAD 响应缺少 fields 或 data")
    if any(not isinstance(name, str) for name in fields):
        raise ValueError("CAD 字段 fields 需要列名列表")
    index = {name: i for i, name in enumerate(fields)}
    for key in ("des", "jd", "cd", "dist"):
        if key not in index:
            raise ValueError(f"CAD 响应缺少字段 {key}")
    chosen: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    for number, row in enumerate(rows, start=1):
        if not isinstance(row, list) or len(row) < len(fields):
            raise ValueError(f"CAD data 第 {number} 行与 fields 的列定义不匹配")
        des = str(row[index["des"]] or "").strip()
        if not des:
            raise ValueError(f"CAD data 第 {number} 行缺少 des")
        tdb_jd = _optional_float(row[index["jd"]])
        if before_jd is not None:
            if tdb_jd is None:
                raise ValueError(f"CAD data 第 {number} 行的 jd 需要有限数值")
            if tdb_jd >= before_jd:
                continue
        entry = {
            "designation": des,
            "orbit_id": row[index["orbit_id"]] if "orbit_id" in index else None,
            "tdb_jd": tdb_jd,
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


def _sbdb_values(rows: Any, field: str) -> dict[str, Any]:
    if not isinstance(rows, list):
        raise ValueError(f"SBDB 字段 {field} 需要参数列表")
    values = {}
    for item in rows:
        if not isinstance(item, dict) or not isinstance(item.get("name"), str):
            raise ValueError(f"SBDB 字段 {field} 包含无有效名称的参数")
        values[item["name"]] = item.get("value")
    return values


def parse_sbdb_target(payload: dict[str, Any], *, designation: str, snapshot_id: int | None,
                      source_url: str) -> dict[str, Any]:
    """把 SBDB 轨道根数与物理参数转成项目目标结构，并换算 J2000 平近点角。"""
    obj = payload.get("object")
    orbit = payload.get("orbit")
    if not isinstance(obj, dict):
        raise ValueError("SBDB 字段 object 需要目标对象")
    if not isinstance(orbit, dict):
        raise ValueError("SBDB 字段 orbit 需要轨道对象")
    values = _sbdb_values(orbit.get("elements"), "orbit.elements")
    for key in ("a", "e", "i", "om", "w", "ma", "per"):
        if values.get(key) in (None, ""):
            raise ValueError(f"SBDB 缺少轨道根数 {key}")
    epoch_jd = _finite_float(orbit.get("epoch"), "orbit.epoch")
    period_days = _finite_float(values["per"], "per")
    a_au = _finite_float(values["a"], "a")
    eccentricity = _finite_float(values["e"], "e")
    if a_au <= 0 or period_days <= 0 or not 0 <= eccentricity < 1:
        raise ValueError("SBDB 轨道须满足 a > 0、per > 0 且 0 ≤ e < 1")
    physical = payload.get("phys_par")
    phys = {} if physical is None else _sbdb_values(physical, "phys_par")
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
            "e": eccentricity,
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

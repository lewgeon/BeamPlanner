from __future__ import annotations

import json
import urllib.error
import urllib.request
from typing import Any

from .config import Settings
from .storage import insert_snapshot
from .utils import iso, sha256_text, utcnow

CAD_URL = "https://ssd-api.jpl.nasa.gov/cad.api"
SCOUT_DOC_URL = "https://ssd-api.jpl.nasa.gov/doc/scout.html"


def fetch_json(url: str, settings: Settings) -> tuple[dict[str, Any], str, int]:
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": "beamplanner/0.2 (+https://github.com/lewgeon/BeamPlanner)",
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


def cad_url(start: str, end: str) -> str:
    return (
        f"{CAD_URL}?date-min={start}&date-max={end}&diameter=true"
        "&fullname=true&sort=date"
    )


def fetch_cad_snapshot(
    connection: Any,
    *,
    workspace_id: str,
    settings: Settings,
    start: str,
    end: str,
    dry_run: bool = False,
) -> dict[str, Any]:
    url = cad_url(start, end)
    if dry_run:
        return {"dry_run": True, "url": url, "method": "GET", "expected": "JPL CAD JSON"}
    payload, raw, status = fetch_json(url, settings)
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
        payload=payload,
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
    }


def fixture_events(settings: Settings) -> dict[str, Any]:
    path = settings.fixture_dir / "events.json"
    with path.open(encoding="utf-8") as handle:
        return json.load(handle)
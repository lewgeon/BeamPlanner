from __future__ import annotations

import hmac
import json
import secrets
import sys
import traceback
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from beamplanner import __version__
from beamplanner.catalog import build_catalog, diff_catalogs
from beamplanner.config import Settings, load_settings
from beamplanner.events import ingest_fixture_events
from beamplanner.models import FEASIBILITY_LABELS, MODE_LABELS, RANKING_LABELS
from beamplanner.schedule import confirm_preview, preview_proposal, reject_proposal
from beamplanner.storage import (
    get_catalog,
    get_event,
    get_preview,
    get_proposal,
    get_schedule,
    get_target,
    insert_catalog,
    insert_proposals,
    is_member,
    latest_catalog,
    latest_profile,
    latest_schedule,
    list_audit,
    list_catalogs,
    list_events,
    list_notifications,
    list_proposals,
    list_schedules,
    list_targets,
    list_workspaces,
    previous_catalog,
    session,
    stats,
    unread_notifications,
)
from beamplanner.utils import parse_iso

from .render import render_page
from .ui.tokens import DEFAULT_THEME, resolve_theme

STATIC = Path(__file__).resolve().parent / "static"
CSRF_TOKEN = secrets.token_urlsafe(32)
MAX_BODY = 1_048_576


class BeamHandler(BaseHTTPRequestHandler):
    settings: Settings
    server_version = "Beamplanner/0.2"

    def log_message(self, format: str, *args: Any) -> None:
        sys.stderr.write("%s - %s\n" % (self.address_string(), format % args))

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        query = urllib.parse.parse_qs(parsed.query)
        if parsed.path == "/health":
            self._send_json(
                {
                    "status": "ok",
                    "version": __version__,
                    "release_id": self.settings.release_id,
                    "storage": "sqlite",
                }
            )
            return
        if parsed.path in {"/static/style.css", "/static/theme.css", "/static/app.js"}:
            name = parsed.path.rsplit("/", 1)[-1]
            self._send_bytes((STATIC / name).read_bytes(), "text/css; charset=utf-8" if name.endswith(".css") else "application/javascript; charset=utf-8")
            return
        if parsed.path == "/api/notifications":
            self._api_notifications(query)
            return
        if parsed.path not in {"/", "/index.html"}:
            self._send_html("<h1>404</h1>", status=404)
            return
        try:
            self._send_html(render_page(self._context(query)))
        except PermissionError as exc:
            self._send_html(f"<h1>403</h1><p>{exc}</p>", status=403)
        except Exception:
            traceback.print_exc()
            self._send_html("<h1>页面渲染失败</h1><p>请查看服务端日志。</p>", status=500)

    def do_POST(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        if not parsed.path.startswith("/actions/"):
            self._send_html("<h1>404</h1>", status=404)
            return
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0 or length > MAX_BODY:
            self._send_html("<h1>请求体为空或过大</h1>", status=400)
            return
        raw = self.rfile.read(length).decode("utf-8", errors="replace")
        form = {key: values[0] for key, values in urllib.parse.parse_qs(raw).items()}
        if not hmac.compare_digest(str(form.get("csrf", "")), CSRF_TOKEN):
            self._send_html("<h1>CSRF 校验失败</h1>", status=403)
            return
        action = parsed.path.rsplit("/", 1)[-1]
        workspace_id = (form.get("workspace") or self.settings.default_workspace).strip()
        try:
            with session(self.settings.db_path) as connection:
                if not is_member(connection, workspace_id, self.settings.demo_user):
                    raise PermissionError("当前用户不属于该工作区")
                tab, message, level = self._dispatch(action, form, connection, workspace_id)
        except PermissionError as exc:
            tab, message, level = "equipment", str(exc), "error"
        except (ValueError, KeyError) as exc:
            tab, message, level = self._fallback(action), str(exc), "error"
        except Exception as exc:
            traceback.print_exc()
            tab, message, level = self._fallback(action), f"操作失败：{type(exc).__name__}：{exc}", "error"
        query = {"workspace": workspace_id, "tab": tab, "msg": message[:500], "msg_level": level}
        preview_id = getattr(self, "_last_preview_id", None)
        if preview_id and tab == "schedule":
            query["preview"] = preview_id
        self.send_response(303)
        self.send_header("Location", "/?" + urllib.parse.urlencode(query))
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _dispatch(self, action: str, form: dict[str, str], connection: Any, workspace_id: str) -> tuple[str, str, str]:
        if action == "survey":
            profile = latest_profile(connection, workspace_id)
            if not profile:
                raise ValueError("设备配置不存在")
            catalog = latest_catalog(connection, workspace_id)
            survey = profile["survey"]
            built, proposals, diff = build_catalog(
                workspace_id=workspace_id,
                profile=profile,
                targets=list_targets(connection, int(survey["max_targets"])),
                start=parse_iso(survey["annual_start"]),
                end=parse_iso(survey["annual_end"]),
                parent=catalog,
                policy_version=profile["policy"]["version"],
                change_reason="用户手动刷新年度目录",
                max_targets=int(survey["max_targets"]),
                coarse_step_s=int(survey["coarse_step_s"]),
                refine_step_s=int(survey["refine_step_s"]),
                max_proposals=int(survey["max_proposals"]),
            )
            insert_catalog(connection, built)
            insert_proposals(connection, proposals)
            return (
                "catalog",
                f"目录 {built['id']} 已生成：{built['n_visible']}/{built['target_count']} 个目标可见，"
                f"{built['opportunity_count']} 个粗筛窗口，{len(proposals)} 个方案，"
                f"耗时 {built['coverage']['elapsed_ms']} ms；新增/移除/变化 "
                f"{len(diff['added'])}/{len(diff['removed'])}/{len(diff['changed'])}。",
                "info",
            )

        if action == "inject_event":
            profile = latest_profile(connection, workspace_id)
            if not profile:
                raise ValueError("设备配置不存在")
            key = (form.get("event_key") or "").strip()
            result = ingest_fixture_events(
                connection,
                workspace_id=workspace_id,
                profile=profile,
                path=self.settings.fixture_dir / "events.json",
                backfill=False,
                only_keys={key},
                actor="ui/inject",
            )
            item = result["results"][0] if result["results"] else {"status": "missing"}
            return (
                "events",
                f"事件注入 {key}：{item['status']}；生成方案 {item.get('proposals', 0)} 个，"
                f"通知 {item.get('notifications', 0)} 个，轨道 {item.get('ranking_mode', '—')}。",
                "info" if item["status"] != "duplicate" else "warn",
            )

        if action == "preview":
            proposal = get_proposal(connection, workspace_id, form.get("proposal_id", ""))
            if not proposal:
                raise ValueError("方案不存在或不属于当前工作区")
            base = latest_schedule(connection, workspace_id)
            if not base:
                raise ValueError("没有基准日程")
            profile = latest_profile(connection, workspace_id)
            preview = preview_proposal(
                connection,
                workspace_id=workspace_id,
                profile=profile,
                proposal=proposal,
                base_version=base,
                actor="研究者（demo）",
            )
            self._last_preview_id = preview["id"]
            return (
                "schedule",
                f"预览 {preview['id']} 已生成：{'可确认' if preview['status'] == 'ready' else '存在锁定冲突，保留待处理'}。",
                "info" if preview["status"] == "ready" else "warn",
            )

        if action == "confirm":
            profile = latest_profile(connection, workspace_id)
            result = confirm_preview(
                connection,
                workspace_id=workspace_id,
                profile=profile,
                preview_id=form.get("preview_id", ""),
                idempotency_key=form.get("idempotency_key", ""),
                actor="研究者（demo）",
                note=(form.get("note") or "").strip(),
            )
            return (
                "schedule",
                f"日程 {result['status']}：版本 {result['version']['id']}。",
                "info",
            )

        if action == "reject":
            result = reject_proposal(
                connection,
                workspace_id=workspace_id,
                preview_id=form.get("preview_id", ""),
                actor="研究者（demo）",
                note=(form.get("note") or "").strip(),
            )
            return "schedule", "已拒绝/暂缓；正式日程未改变。", "info"

        raise ValueError(f"未知操作：{action}")

    def _fallback(self, action: str) -> str:
        if action == "survey":
            return "catalog"
        if action == "inject_event":
            return "events"
        return "schedule"

    def _context(self, query: dict[str, list[str]]) -> dict[str, Any]:
        workspace_id = (query.get("workspace", [self.settings.default_workspace])[0] or "").strip()
        with session(self.settings.db_path) as connection:
            workspaces = list_workspaces(connection, self.settings.demo_user)
            if not any(item["id"] == workspace_id for item in workspaces):
                raise PermissionError("当前用户不属于该工作区")
            workspace = next(item for item in workspaces if item["id"] == workspace_id)
            profile = latest_profile(connection, workspace_id)
            catalogs = list_catalogs(connection, workspace_id)
            requested_catalog = query.get("catalog", [""])[0]
            catalog = get_catalog(connection, workspace_id, requested_catalog) if requested_catalog else None
            if catalog is None:
                catalog = catalogs[0] if catalogs else None
            previous = previous_catalog(connection, workspace_id, catalog) if catalog else None
            proposals = list_proposals(connection, workspace_id, catalog["id"]) if catalog else list_proposals(connection, workspace_id)
            events = list_events(connection, workspace_id)
            notifications = list_notifications(connection, workspace_id, 0, 50)
            schedules = list_schedules(connection, workspace_id)
            requested_version = query.get("version", [""])[0]
            schedule = get_schedule(connection, workspace_id, requested_version) if requested_version else None
            if schedule is None:
                schedule = latest_schedule(connection, workspace_id)
            preview_id = query.get("preview", [""])[0]
            preview = get_preview(connection, workspace_id, preview_id) if preview_id else None
            selected_event_id = query.get("event", [""])[0]
            selected_event = get_event(connection, workspace_id, selected_event_id) if selected_event_id else None
            proposal_id = query.get("proposal", [""])[0]
            proposal = get_proposal(connection, workspace_id, proposal_id) if proposal_id else None
            target = get_target(connection, proposal["target_id"]) if proposal else None
            event_proposals: dict[str, list[dict[str, Any]]] = {}
            for item in list_proposals(connection, workspace_id):
                if item.get("event_id"):
                    event_proposals.setdefault(item["event_id"], []).append(item)
            for values in event_proposals.values():
                values.sort(key=lambda item: (-(item.get("u_value") or -999.0), item.get("expires_at") or ""))
            catalog_diff = diff_catalogs(previous, catalog) if catalog else {"added": [], "removed": [], "changed": []}
            current_stats = stats(connection, workspace_id)
            audit = list_audit(connection, workspace_id, 20)
            unread = unread_notifications(connection, workspace_id)
            cursor = max((item["id"] for item in notifications), default=0)
        tab = (query.get("tab", ["equipment"])[0] or "equipment").strip()
        if tab not in {key for key, _ in (("equipment", ""), ("catalog", ""), ("events", ""), ("proposal", ""), ("schedule", ""))}:
            tab = "equipment"
        if query.get("msg"):
            message = query["msg"][0]
            level = query.get("msg_level", ["info"])[0]
        else:
            message = ""
            level = "info"
        theme = resolve_theme((query.get("theme") or [""])[0])
        return {
            "settings": self.settings,
            "csrf": CSRF_TOKEN,
            "workspaces": workspaces,
            "workspace": workspace,
            "tab": tab,
            "msg": message,
            "msg_level": level,
            "profile": profile,
            "catalogs": catalogs,
            "catalog": catalog,
            "previous_catalog": previous,
            "catalog_diff": catalog_diff,
            "proposals": proposals,
            "events": events,
            "notifications": notifications,
            "notification_cursor": cursor,
            "unread": unread,
            "schedules": schedules,
            "schedule": schedule,
            "preview": preview,
            "selected_event": selected_event,
            "event_proposals": event_proposals,
            "proposal": proposal,
            "proposal_target": target,
            "stats": current_stats,
            "audit": audit,
            "llm_enabled": self.settings.llm_enabled,
            "cloud_configured": self.settings.cloud_configured,
            "theme": theme or DEFAULT_THEME,
            "labels": {
                "ranking": RANKING_LABELS,
                "feasibility": FEASIBILITY_LABELS,
                "mode": MODE_LABELS,
            },
        }

    def _api_notifications(self, query: dict[str, list[str]]) -> None:
        workspace_id = (query.get("workspace", [self.settings.default_workspace])[0] or "").strip()
        try:
            since = int(query.get("since", ["0"])[0] or 0)
        except ValueError:
            since = 0
        with session(self.settings.db_path) as connection:
            if not is_member(connection, workspace_id, self.settings.demo_user):
                self._send_json({"error": "forbidden"}, status=403)
                return
            items = list_notifications(connection, workspace_id, since, 30)
            unread = unread_notifications(connection, workspace_id)
        cursor = max((item["id"] for item in items), default=since)
        self._send_json({"items": items, "cursor": cursor, "unread": unread})

    def _send_html(self, body: str, status: int = 200) -> None:
        self._send_bytes(body.encode("utf-8"), "text/html; charset=utf-8", status)

    def _send_json(self, payload: dict[str, Any], status: int = 200) -> None:
        self._send_bytes(
            json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            "application/json; charset=utf-8",
            status,
        )

    def _send_bytes(self, payload: bytes, content_type: str, status: int = 200) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; script-src 'self'",
        )
        self.end_headers()
        self.wfile.write(payload)


def serve(host: str = "127.0.0.1", port: int = 8000, settings: Settings | None = None) -> None:
    settings = settings or load_settings()
    from beamplanner.demo import ensure_seeded
    from beamplanner.storage import init_db

    init_db(settings.db_path)
    with session(settings.db_path) as connection:
        if settings.auto_seed:
            ensure_seeded(connection, settings)
    BeamHandler.settings = settings
    httpd = ThreadingHTTPServer((host, port), BeamHandler)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()

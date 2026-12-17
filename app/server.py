from __future__ import annotations

import hmac
import json
import secrets
import sys
import time
import traceback
import urllib.parse
from datetime import date, datetime, timedelta
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from beamplanner_status import (
    ACTIVE,
    ALREADY_SCHEDULED,
    DISABLED,
    DUPLICATE,
    IDEMPOTENT,
    PUBLISHED,
    READY,
    REJECTED,
    RESCHEDULED,
    WITHDRAWN,
)
from beamplanner import __version__, ai
from beamplanner.auth import (
    SESSION_TTL_SECONDS,
    create_session,
    resolve_session,
    revoke_session,
    validate_login_username,
)
from beamplanner.catalog import (
    REAL_MODEL_LABEL, RCS_PROXY_LABEL, build_day_proposals, catalog_target_coverage,
    catalog_target_is_current, catalog_window_trace,
    day_refined_windows, rank_day_proposals,
)
from beamplanner.config import EquipmentProfileError, Settings
from beamplanner.events import ingest_fixture_events, reconcile_event_proposals
from beamplanner.live_event import event_window_evidence
from beamplanner.models import FEASIBILITY_LABELS, MODE_LABELS, RANKING_LABELS, supports_observation_method
from beamplanner.proposals import rank_proposals, reference_proposal_view, target_input_fingerprint
from beamplanner.schedule import (
    SCHEDULE_VALIDATOR, apply_schedule_diff, confirm_preview, has_scheduled_proposal, preview_proposal,
    preview_timing, proposal_schedule_status, proposal_timing, reject_proposal, schedule_item_timing, validate_items,
)
from beamplanner.storage import (
    EquipmentProfileReadError,
    EXPLANATION_FAILED,
    EXPLANATION_READY,
    LegacyCatalogError,
    StoredRecordError,
    catalog_source,
    explanation_for_key,
    get_catalog,
    get_event,
    get_preview,
    get_profile_version,
    get_proposal,
    get_schedule,
    get_target,
    insert_catalog,
    insert_proposals,
    is_member,
    latest_catalog_for_source,
    latest_explanation,
    latest_profile,
    latest_profile_for_edit,
    latest_schedule,
    list_catalogs,
    list_events,
    list_notifications,
    list_proposals,
    list_schedule_history,
    list_workspaces,
    mark_notifications_read,
    notification_cursor,
    save_explanation,
    session,
    survey_target_selections,
    unread_notifications,
    update_proposal_status,
)
from beamplanner.target_library import snapshot_sources
from beamplanner.utils import parse_iso, stable_id, utcnow
from beamplanner.window_cache import RedisWindowCache

from .admin import (
    add_member_as_admin,
    change_member_role_as_admin,
    create_user_as_admin,
    create_workspace_as_admin,
    overview,
    remove_member_as_admin,
    set_user_status_as_admin,
)
from .accounts import LoginThrottled, check_login, login_source, update_own_account
from .feedback import remember_feedback, take_feedback
from .onboarding import WorkspaceAlreadyAssigned, create_profile, create_station
from .planning_request import CATALOG_FILTERS, PROPOSAL_RETURN_FIELDS, proposal_return_fields
from .recommendation_request import (
    DEFAULT_MARGIN_DB, RECOMMENDATION_FIELDS, coverage_span, recommendation_query, recommendation_view_rows,
    search_recommendations,
)
from .render import render_page
from .ui import render_planning_fragment
from .ui.format import esc, parse_iso_utc
from .ui.components import button, csrf_field, form, hidden_fields
from .ui.nav import BRAND_NAME, DEFAULT_TAB
from .equipment_edit import save_equipment_edit
from .equipment_fields import EquipmentFormError
from .target_library import (
    LIBRARY_FILTERS, LibraryQueryError, build_survey_catalog, catalog_planning_error, catalog_proposal_error,
    catalog_target, library_context, proposal_target, require_catalog_proposal, require_catalog_target,
    require_plannable_catalog,
    update_survey_selection,
)
from .ui.pages.catalog import render_browser_fragment, render_results
from .ui.tokens import resolve_theme
from .ui.pages.events import render_inbox, render_inspector
from .ui.pages.admin import render_admin_page
from .ui.pages.account import render_account
from .ui.pages.login import render_login
from .ui.pages.onboarding import render_document as render_onboarding
from .ui.pages.schedule import render_calendar, render_schedule_view

STATIC = Path(__file__).resolve().parent / "static"
STATIC_TYPES = {
    **{f"/static/{name}.css": "text/css; charset=utf-8" for name in ("theme", "style", "catalog", "operations", "equipment", "login", "account", "onboarding", "admin")},
    **{f"/static/{name}.js": "application/javascript; charset=utf-8"
       for name in ("app", "admin", "entry", "layout", "local-nav", "catalog", "operations", "planning", "time-tooltip")},
    "/static/desktop.webmanifest": "application/manifest+json",
    "/static/mark.svg": "image/svg+xml",
    "/static/icon-192.png": "image/png",
    "/static/icon-512.png": "image/png",
}
_CSRF_SECRET = secrets.token_bytes(32)
MAX_BODY = 1_048_576
WORKBENCH_VIEW_FIELDS = {
    "catalog": ("catalog", *CATALOG_FILTERS, "library", "library_target", *LIBRARY_FILTERS, "library_page",
                *RECOMMENDATION_FIELDS, "search_recommendations"),
    "schedule": ("version", "preview", "agenda_year", "agenda_day", "agenda_layout", *PROPOSAL_RETURN_FIELDS),
    "events": ("event",),
    "proposal": ("proposal", "preview", *PROPOSAL_RETURN_FIELDS),
    "equipment": ("edit",),
}
COOKIE_NAME = "beam_session"


def _iso_day(raw: str) -> date | None:
    try:
        value = date.fromisoformat(raw)
    except ValueError:
        return None
    return value if value.isoformat() == raw else None


def _proposal_origin(query: dict[str, list[str]]) -> dict[str, str]:
    return proposal_return_fields({key: query[key][0] for key in PROPOSAL_RETURN_FIELDS if key in query})


def _planning_selection(form: dict[str, str]) -> tuple[str, date]:
    format_error = "规划请求格式不正确，请从年度目录重新选择"
    if "plan" in form:
        raw_day, separator, target = form["plan"].partition(":")
        if not separator:
            raise ValueError(format_error)
    else:
        raw_day, target = form.get("day", ""), form.get("target", "")
    raw_day, target = raw_day.strip(), target.strip()
    form.update(day=raw_day, target=target)
    if not target:
        raise ValueError("请选择要规划的目标")
    if not raw_day:
        raise ValueError("请选择要规划的 UTC 日期")
    day = _iso_day(raw_day)
    if day is None:
        raise ValueError(format_error)
    return target, day


def _form_token(browser_token: str) -> str:
    if not browser_token:
        return ""
    return hmac.digest(_CSRF_SECRET, browser_token.encode("utf-8"), "sha256").hex()


def _can_open_workspace(connection: Any, user: dict[str, Any], workspace_id: str) -> bool:
    return (user["role"] == "member" and not user.get("must_change_password")
            and is_member(connection, workspace_id, user["id"]))


def _workspaces_for(connection: Any, user: dict[str, Any] | None) -> list[dict[str, Any]]:
    if user is None or user["role"] != "member" or user["must_change_password"]:
        return []
    return list_workspaces(connection, user["id"])


def _landing(user: dict[str, Any] | None, workspaces: list[dict[str, Any]]) -> str:
    if not user:
        return "/login"
    if user.get("must_change_password"):
        return "/account"
    if user["role"] == "admin":
        return "/admin"
    return "/" if workspaces else "/onboarding"


def _workbench_location(workspace: str, tab: str, fields: dict[str, list[str]]) -> str:
    params = {"workspace": workspace, "tab": tab}
    for key in (*WORKBENCH_VIEW_FIELDS[tab], "theme"):
        if fields.get(key):
            params[key] = fields[key][0]
    return "/?" + urllib.parse.urlencode(params)


def _account_back(connection: Any, user: dict[str, Any], origin: str) -> str:
    """Rebuild a return link from the user's current access and known navigation fields."""
    landing = _landing(user, _workspaces_for(connection, user))
    path, _, search = origin.partition("?")
    if path != landing:
        return landing
    query = urllib.parse.parse_qs(search)
    fields = {key: values[0] for key, values in query.items()}
    if path == "/":
        workspace, tab = fields.get("workspace", ""), fields.get("tab", "")
        if tab in WORKBENCH_VIEW_FIELDS and is_member(connection, workspace, user["id"]):
            return _workbench_location(workspace, tab, query)
    if path == "/admin" and fields.get("view") in {"users", "workspaces", "audit"}:
        view = {"view": fields["view"]}
        if view["view"] == "users" and fields.get("status") in {ACTIVE, DISABLED}:
            view["status"] = fields["status"]
        if view["view"] == "workspaces" and fields.get("expanded"):
            view["expanded"] = fields["expanded"]
        return "/admin?" + urllib.parse.urlencode(view)
    return landing


def _catalog_filters(catalog: dict[str, Any] | None, query: dict[str, list[str]]) -> dict[str, Any]:
    filters = {key: query.get(key, [""])[0] for key in CATALOG_FILTERS}
    targets = catalog_target_coverage(catalog) if catalog is not None else {}
    selected = targets.get(filters["target"])
    picking = "coverage" in query
    by_date = catalog is not None and filters["mode"] == "day"
    draft = filters["day"].strip() if by_date else filters["day"]
    day = _iso_day(draft) if selected or picking or by_date else None
    date_error = ""
    if by_date:
        coverage = catalog["coverage"]
        first = parse_iso_utc(coverage["range_start"]).date()
        last = (parse_iso_utc(coverage["range_end"]) - timedelta(microseconds=1)).date()
        if day is not None and not first <= day <= last:
            date_error = f"请选择 {first} 至 {last} 内的日期。"
            day = None
        elif day is None and (draft or "lookup" in query):
            date_error = f"请输入有效的 UTC 日期，例如 {first}。" if draft else "请输入观测日期。"
    wait_days = None
    if selected and day in selected["dates"]:
        wait_days = min(((visible - day).days for visible in selected["dates"] if visible > day), default=None)
    filters.update(target=filters["target"] if selected else "", day=day if selected or by_date else None,
                   catalog_target_error=picking and selected is None,
                   catalog_day_draft=day if picking and selected is None else None,
                   catalog_date_error=date_error, catalog_date_draft=draft,
                   catalog_targets=targets, catalog_wait_days=wait_days)
    return filters


def _day_proposals(connection: Any, catalog: dict[str, Any], target: str, day: date) -> list[dict[str, Any]]:
    """返回当天仍在有效期内的目录候选；已替换或撤回的方案只留历史。"""
    active = []
    for proposal in list_proposals(connection, catalog["workspace_id"], catalog["id"],
                                   target_id=target, observing_day=day):
        if proposal["status"] != ACTIVE:
            continue
        trace = catalog_window_trace(proposal)
        if trace is not None and trace.get("day") == day.isoformat() and not trace.get("recommendation"):
            active.append(proposal)
    return active


def _reconcile_day_proposals(
    connection: Any,
    workspace_id: str,
    catalog: dict[str, Any],
    profile: dict[str, Any],
    target: dict[str, Any],
    day: date,
    *,
    now: datetime,
) -> tuple[int, int, int]:
    """按最新日程重算当天候选，并标记被替换或撤回的旧候选。"""
    schedule = latest_schedule(connection, workspace_id)
    schedule_items = schedule["items"] if schedule is not None else []
    published = {item.get("proposal_id") for item in schedule_items if item.get("proposal_id")}
    saved = _day_proposals(connection, catalog, target["id"], day)
    exclude = set()
    for proposal in saved:
        trace = catalog_window_trace(proposal)
        if proposal["id"] in published and trace is not None:
            exclude.add((trace["refined_window"]["window_id"], proposal["duration_s"]))
    proposals = build_day_proposals(
        catalog, profile, target, day, now=now, schedule=schedule, exclude=exclude,
    )
    insert_proposals(connection, proposals)
    current = {}
    for proposal in proposals:
        trace = catalog_window_trace(proposal)
        current[(trace["refined_window"]["window_id"], proposal["duration_s"])] = proposal["id"]
    replaced = []
    withdrawn = []
    for proposal in saved:
        if proposal["id"] in published:
            continue
        trace = catalog_window_trace(proposal)
        if trace is None:
            continue
        pair = (trace["refined_window"]["window_id"], proposal["duration_s"])
        current_id = current.get(pair)
        if current_id is None:
            withdrawn.append(proposal["id"])
        elif current_id != proposal["id"]:
            replaced.append(proposal["id"])
    update_proposal_status(connection, workspace_id, replaced, RESCHEDULED)
    update_proposal_status(connection, workspace_id, withdrawn, WITHDRAWN)
    return len(proposals), len(replaced), len(withdrawn)


def _catalog_reference_proposals(connection: Any, catalog: dict[str, Any] | None,
                                 proposals: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if (catalog is None or catalog_source(catalog) != "real"
            or all("reference_prior" in item["components"] for item in proposals)):
        return proposals
    try:
        profile = get_profile_version(connection, catalog["workspace_id"], catalog["equipment_profile_id"],
                                      catalog["profile_version"])
    except EquipmentProfileError:
        return proposals
    return [reference_proposal_view(item, profile) for item in proposals] if profile else proposals


def _catalog_results_context(connection: Any, catalog: dict[str, Any] | None,
                             query: dict[str, list[str]], target_source: str = "demo",
                             window_cache: RedisWindowCache | None = None) -> dict[str, Any]:
    filters = _catalog_filters(catalog, query)
    proposals = []
    day_windows = {}
    profile = latest_profile(connection, catalog["workspace_id"]) if catalog is not None else None
    planning_error = catalog_planning_error(catalog, profile, target_source) if catalog is not None else ""
    current_profile = (
        profile is not None
        and profile["identity"]["id"] == catalog["equipment_profile_id"]
        and profile["identity"]["version"] == catalog["profile_version"]
    )
    if current_profile and filters["day"] is not None:
        target_ids = [filters["target"]] if filters["target"] else list(filters["catalog_targets"])
        for target_id in target_ids:
            info = filters["catalog_targets"].get(target_id)
            if info is None or filters["day"] not in info["dates"]:
                continue
            target = catalog_target(connection, target_id, catalog)
            if target is None or not catalog_target_is_current(catalog, target):
                continue
            day = filters["day"]

            def build_windows():
                return [
                    {**window.as_dict(), "target_id": target_id, "target_name": info["name"], "opportunity_id": source_id}
                    for source_id, window in day_refined_windows(catalog, profile, target, day)
                ]

            day_windows[target_id] = (window_cache.get_windows(catalog, profile, target, day, build_windows)
                                      if window_cache else build_windows())
    if filters["target"] and filters["day"] in filters["catalog_targets"][filters["target"]]["dates"]:
        plans = _day_proposals(connection, catalog, filters["target"], filters["day"])
        if current_profile:
            plans = [proposal for proposal in plans if supports_observation_method(profile, proposal["method"])]
        proposals = rank_day_proposals(_catalog_reference_proposals(connection, catalog, plans), catalog)
    return {**filters, "proposals": proposals, "catalog_day_windows": day_windows,
            "catalog_planning_error": planning_error}


def _catalog_schedule_context(connection: Any, workspace: str, ctx: dict[str, Any], *, planning_only: bool = False) -> dict:
    published = latest_schedule(connection, workspace)
    items = published["items"] if published else []
    plans = ctx["proposals"] if ctx["view"] != "windows" else []
    related = {}
    if plans and (profile := (ctx.get("profile") or latest_profile(connection, workspace))):
        limit = profile["constraints"]["max_continuous_seconds"]
        related = {plan["id"]: proposal_schedule_status(plan, items, limit) for plan in plans}
    return {"candidate_schedule": related, "catalog_has_schedule": published is not None,
            "catalog_agenda": [] if planning_only else [
                (integration, occupied, item) for item in items
                for integration, occupied, _ in (schedule_item_timing(item),)
            ]}


def _proposal_with_catalog_windows(
    proposal: dict[str, Any], catalog: dict[str, Any] | None,
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    trace = catalog_window_trace(proposal)
    if trace is None:
        return proposal, None
    source = next((window for window in catalog["opportunities"]
                   if window["opportunity_id"] == proposal["opportunity_id"]), None) if catalog else None
    display_proposal = {**proposal, "evidence": [item for item in proposal["evidence"] if item is not trace]}
    return display_proposal, {"source": source, "refined": trace["refined_window"], "day": trace.get("day")}


def _event_detail_context(connection: Any, workspace_id: str, event: dict[str, Any] | None) -> dict[str, Any]:
    if event is None:
        return {"event_proposals": {}}
    event_id = event["id"]
    proposals = list_proposals(connection, workspace_id, event_id=event_id)
    return {"event_proposals": {event_id: [item for group in rank_proposals(proposals).values() for item in group]}}


class BeamHandler(BaseHTTPRequestHandler):
    settings: Settings
    server_version = f"{BRAND_NAME}/{__version__}"

    def log_message(self, format: str, *args: Any) -> None:
        sys.stderr.write("%s - %s\n" % (self.address_string(), format % args))

    def _session_token(self) -> str:
        return self._cookie(COOKIE_NAME)

    def _cookie(self, name: str) -> str:
        raw = getattr(self, "headers", {}).get("Cookie") or ""
        jar = SimpleCookie()
        try:
            jar.load(raw)
        except Exception:
            return ""
        morsel = jar.get(name)
        return morsel.value if morsel else ""

    def _schedule_preferences(self, user: str, workspace: str, query: dict[str, list[str]]) -> dict[str, Any]:
        key = "beam_schedule_" + urllib.parse.quote(f"{user}.{workspace}", safe="")
        saved_day, _, saved_layout = self._cookie(key).partition("~")
        today = utcnow().date()
        requested_day = _iso_day(query.get("agenda_day", [""])[0])
        selected = requested_day or _iso_day(saved_day) or today
        year_text = query.get("agenda_year", [""])[0]
        year = int(year_text) if year_text.isascii() and year_text.isdecimal() and len(year_text) <= 4 else 0
        year = year or selected.year
        asked_layout = query.get("agenda_layout", [""])[0]
        layout = asked_layout if asked_layout in {"numbered", "matrix"} else ("matrix" if saved_layout == "matrix" else "numbered")
        remember = query.get("remember", [""])[0]
        cookie = ""
        if (remember == "day" and requested_day) or (remember == "layout" and asked_layout in {"numbered", "matrix"}):
            day_value = requested_day.isoformat() if remember == "day" else saved_day
            layout_value = layout if remember == "layout" else saved_layout
            if (day_value, layout_value) != (saved_day, saved_layout):
                stored_day = _iso_day(day_value)
                cookie = f"{key}={stored_day or ''}~{'matrix' if layout_value == 'matrix' else 'numbered'}; Path=/; Max-Age=31536000; HttpOnly; SameSite=Lax"
                if self.settings.environment not in {"local", "dev"}:
                    cookie += "; Secure"
        return dict(today=today, agenda_day=selected, agenda_year=year, agenda_layout=layout, schedule_cookie=cookie)

    def _current_user(self, connection: Any) -> dict[str, Any] | None:
        override = getattr(self, "_user", None)
        if override is not None:
            return override
        return resolve_session(connection, self._session_token())

    def _begin_authorized_write(self, connection: Any, actor: str, role: str,
                                workspace: str | None = None) -> None:
        # Revocation or reassignment can finish after do_POST first reads the cookie.
        # This lock is held through the mutation and commit by the surrounding session.
        connection.execute("BEGIN IMMEDIATE")
        self._check_authorized_write(connection, actor, role, workspace)

    def _check_authorized_write(self, connection: Any, actor: str, role: str,
                                workspace: str | None = None) -> None:
        current = resolve_session(connection, self._session_token())
        if not current or current["id"] != actor or current["role"] != role or current["must_change_password"]:
            raise PermissionError("登录状态或账号权限已变更，请重新进入平台")
        if workspace is not None and not is_member(connection, workspace, actor):
            raise PermissionError("当前用户不属于该工作区")

    def _redirect(self, location: str, status: int = 303) -> None:
        self.send_response(status)
        self.send_header("Location", location)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _set_session_cookie(self, token: str) -> None:
        parts = [
            f"{COOKIE_NAME}={token}",
            "Path=/",
            "HttpOnly",
            "SameSite=Lax",
            f"Max-Age={SESSION_TTL_SECONDS}",
        ]
        if self.settings.environment not in {"local", "dev"}:
            parts.append("Secure")
        self.send_header("Set-Cookie", "; ".join(parts))

    def _clear_session_cookie(self) -> None:
        self.send_header(
            "Set-Cookie",
            f"{COOKIE_NAME}=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0",
        )

    def _redirect_login_error(self, username: str, status: int, **messages: str) -> None:
        # Never retain passwords or arbitrarily large submitted names between requests.
        attempt = remember_feedback(_form_token(self._session_token()), "/login", status=status,
                                    username=username if len(username) <= 256 else "", **messages)
        self._redirect("/login?attempt=" + attempt)

    def _show_login(self, attempt: str) -> None:
        cookie = self._session_token()
        nonce = cookie or secrets.token_urlsafe(32)
        csrf = _form_token(nonce)
        feedback = take_feedback(csrf, "/login", attempt)
        page = render_login(csrf, account_contact=self.settings.account_contact,
                            recovery_contact=self.settings.recovery_contact,
                            **(feedback.fields if feedback else {}))
        self._send_html(page, status=feedback.status if feedback else 200,
                        session_cookie=nonce if not cookie else "")

    def _login(self, form: dict[str, str]) -> None:
        raw_username = form.get("username") or ""
        username = raw_username.strip()
        password = form.get("password") or ""
        if not username or not password:
            self._redirect_login_error(username, 422, username_error="" if username else "请输入用户名。",
                                       password_error="" if password else "请输入密码。")
            return
        try:
            validate_login_username(raw_username)
        except ValueError as exc:
            self._redirect_login_error(raw_username, 422, username_error=str(exc))
            return
        with session(self.settings.database_target) as connection:
            try:
                source = login_source(self.client_address[0], self.settings.trusted_proxy, self.headers.get("X-Real-IP", ""))
                user = check_login(connection, source, username, password)
            except LoginThrottled:
                self._redirect_login_error(username, 429, notice="登录尝试过于频繁，请在五分钟后重试。")
                return
            if user:
                revoke_session(connection, self._session_token())
                token, _ = create_session(connection, user["id"])
                location = _landing(user, _workspaces_for(connection, user))
        if not user:
            self._redirect_login_error(username, 422, password_error="用户名或密码不正确。")
            return
        self.send_response(303)
        self._set_session_cookie(token)
        self.send_header("Location", location)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _logout(self) -> None:
        token = self._session_token()
        if token:
            with session(self.settings.database_target) as connection:
                revoke_session(connection, token)
        self.send_response(303)
        self._clear_session_cookie()
        self.send_header("Location", "/login")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _handle_onboarding(self, user: dict[str, Any], form: dict[str, str]) -> None:
        draft = dict(form)
        try:
            with session(self.settings.database_target) as connection:
                self._begin_authorized_write(connection, user["id"], "member")
                result = create_station(
                    connection,
                    user["id"],
                    form.get("workspace_name", ""),
                    form,
                )
        except WorkspaceAlreadyAssigned:
            self._redirect("/")
            return
        except PermissionError:
            self._send_html("<h1>需要已启用的业务账号</h1>", status=403)
            return
        except (ValueError, KeyError) as exc:
            self._send_html(
                render_onboarding(_form_token(self._session_token()), error=str(exc), draft=draft,
                                  field_errors=exc.fields if isinstance(exc, EquipmentFormError) else {},
                                  username=user["username"], display_name=user["display_name"]),
                status=422,
            )
            return
        workspace_id = result["workspace"]["id"]
        self._redirect("/?" + urllib.parse.urlencode({"workspace": workspace_id, "tab": "equipment"}))

    def _handle_equipment_create(self, user: dict[str, Any], form: dict[str, str], workspace_id: str) -> None:
        draft = dict(form)
        try:
            with session(self.settings.database_target) as connection:
                self._begin_authorized_write(connection, user["id"], "member", workspace_id)
                create_profile(connection, workspace_id, user["id"], form)
        except PermissionError:
            self._send_html("<h1>403</h1><p>当前用户不属于该工作区</p>", status=403)
            return
        except (ValueError, KeyError) as exc:
            try:
                ctx = self._context({"workspace": [workspace_id], "tab": ["equipment"]})
            except PermissionError:
                self._send_html("<h1>此工作区的访问权限已变更</h1>", status=403)
                return
            ctx.update(equipment_draft=draft, equipment_error=str(exc),
                       equipment_field_errors=exc.fields if isinstance(exc, EquipmentFormError) else {})
            if ctx["profile"]:
                ctx.update(msg=str(exc), msg_level="error")
            self._send_html(render_page(ctx), status=422)
            return
        self._redirect("/?" + urllib.parse.urlencode({"workspace": workspace_id, "tab": "equipment"}))

    def _handle_admin(self, action: str, user: dict[str, Any], form: dict[str, str]) -> None:
        if user.get("role") != "admin":
            self._send_html("<h1>需要平台管理员权限</h1>", status=403)
            return
        view = "users" if action in {"admin_create_user", "admin_user_status"} else "workspaces"
        try:
            with session(self.settings.database_target) as connection:
                self._begin_authorized_write(connection, user["id"], "admin")
                if action == "admin_create_user":
                    created = create_user_as_admin(
                        connection,
                        user["id"],
                        form.get("username", ""),
                        form.get("password", ""),
                        display_name=(form.get("display_name") or "").strip() or None,
                        role=form.get("role", "member"),
                    )
                    message = f'用户 {created["username"]} 已创建。'
                elif action == "admin_user_status":
                    updated = set_user_status_as_admin(
                        connection,
                        user["id"],
                        form.get("user_id", ""),
                        form.get("status", ""),
                        expected_impact=form.get("owner_impact", ""),
                    )
                    message = f'用户 {updated["username"]} 状态已更新。'
                elif action == "admin_create_workspace":
                    workspace = create_workspace_as_admin(
                        connection,
                        user["id"],
                        form.get("name", ""),
                        form.get("owner", ""),
                    )
                    message = f'工作区 {workspace["name"]} 已创建。'
                elif action == "admin_add_member":
                    add_member_as_admin(
                        connection,
                        user["id"],
                        form.get("workspace", ""),
                        form.get("username", ""),
                        form.get("role", "member"),
                    )
                    message = "已分配工作区成员。"
                elif action == "admin_change_member":
                    change_member_role_as_admin(connection, user["id"], form.get("workspace", ""),
                                                form.get("username", ""), form.get("role", ""))
                    message = "工作区角色已更新。"
                elif action == "admin_remove_member":
                    remove_member_as_admin(connection, user["id"], form.get("workspace", ""), form.get("username", ""))
                    message = "已移出工作区。"
                else:
                    self._send_html("<h1>未知管理操作</h1>", status=404)
                    return
        except PermissionError:
            self._send_html("<h1>403</h1><p>需要平台管理员权限</p>", status=403)
            return
        except (ValueError, KeyError) as exc:
            draft = {key: form[key] for key in ("username", "display_name", "workspace", "name", "owner", "role", "user_id", "status") if key in form}
            self._admin_page(user, view, status=422, action=action, draft=draft, msg=str(exc), msg_level="error",
                             status_filter=form.get("status_filter", "all"))
            return
        ticket = remember_feedback(_form_token(self._session_token()), "/admin", message=message)
        target = {"view": view, "notice": ticket}
        if action == "admin_user_status" and form.get("status_filter") in {ACTIVE, DISABLED}:
            target["status"] = form["status_filter"]
        if action in {"admin_add_member", "admin_change_member", "admin_remove_member"}:
            target["expanded"] = form["workspace"]
        self._redirect("/admin?" + urllib.parse.urlencode(target))

    def _admin_page(self, user: dict[str, Any], view: str, *, status: int = 200, **feedback: Any) -> None:
        if view not in {"users", "workspaces", "audit"}:
            view = "users"
        with session(self.settings.database_target, read_snapshot=True) as connection:
            current = self._current_user(connection)
            if current is None or current["id"] != user["id"]:
                self._redirect("/login")
                return
            user = current
            try:
                data = overview(connection, user["id"], view=view)
            except PermissionError:
                self._send_html("<h1>需要平台管理员权限</h1>", status=403)
                return
        body = render_admin_page({
            **data, **feedback, "view": view, "user": user, "csrf": _form_token(self._session_token()),
        })
        self._send_html(body, status=status)

    def _change_account(self, action: str, user: dict[str, Any], form: dict[str, str]) -> None:
        cookie = self._session_token()
        try:
            with session(self.settings.database_target) as db:
                previous, rotated = update_own_account(db, cookie, action, form)
                if previous["must_change_password"]:
                    user = {**previous, "must_change_password": False}
                    location = _landing(user, _workspaces_for(db, user))
                else:
                    message = "密码已更新，其他会话已退出。" if rotated else "显示名已保存。"
                    ticket = remember_feedback(_form_token(rotated or cookie), "/account", message=message)
                    params = {"notice": ticket}
                    if form.get("return_to"):
                        params["return_to"] = _account_back(db, previous, form["return_to"])
                    location = "/account?" + urllib.parse.urlencode(params)
        except PermissionError:
            self._redirect("/")
            return
        except ValueError as exc:
            with session(self.settings.database_target) as db:
                back = _account_back(db, user, form.get("return_to", ""))
            self._send_html(render_account(user, _form_token(cookie), back=back, error=str(exc),
                                           section="password" if action == "account_password" else "name",
                                           draft_name=form.get("display_name")), status=422)
            return
        self.send_response(303)
        if rotated:
            self._set_session_cookie(rotated)
        self.send_header("Location", location)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        query = urllib.parse.parse_qs(parsed.query)
        if parsed.path == "/health":
            self._send_json(
                {
                    "status": "ok",
                    "version": __version__,
                    "release_id": self.settings.release_id,
                    "storage": "postgresql" if self.settings.rds_url else "sqlite",
                }
            )
            return
        if parsed.path in {"/login", "/onboarding", "/", "/index.html"}:
            current = "/" if parsed.path == "/index.html" else parsed.path
            planning_fragment = current == "/" and self.headers.get("X-Beam-Planning") == "1"
            try:
                with session(self.settings.database_target, read_snapshot=True) as connection:
                    user = self._current_user(connection)
                    workspaces = _workspaces_for(connection, user)
                    landing = _landing(user, workspaces)
                    if current == landing == "/":
                        context = self._workbench_context(connection, user, workspaces, query,
                                                          planning_fragment=planning_fragment)
                if current != landing:
                    self._redirect(landing)
                elif landing == "/login":
                    self._show_login(query.get("attempt", [""])[0])
                elif landing == "/onboarding":
                    self._send_html(render_onboarding(_form_token(self._session_token()), username=user["username"],
                                                      display_name=user["display_name"],
                                                      awaiting_assignment=bool(user["awaiting_assignment"])))
                elif planning_fragment:
                    panel = render_planning_fragment(context)
                    self._send_html(panel, status=200 if panel else 204)
                else:
                    self._send_html(render_page(context), preference_cookie=context.get("schedule_cookie", ""))
            except PermissionError as exc:
                self._send_html(f"<h1>403</h1><p>{exc}</p>", status=403)
            except EquipmentProfileReadError as exc:
                self._send_html(f"<h1>设备配置无法读取</h1><p>{esc(str(exc))}</p>", status=422)
            except EquipmentProfileError as exc:
                repair_url = "/?" + urllib.parse.urlencode({
                    "workspace": query.get("workspace", [""])[0], "tab": "equipment", "edit": "1",
                })
                self._send_html(f'<h1>设备配置需要补全</h1><p>{esc(str(exc))}</p>'
                                f'<a href="{esc(repair_url)}">打开设备配置</a>', status=422)
            except StoredRecordError as exc:
                self._send_html(f"<h1>{esc(str(exc))}</h1>", status=422)
            except LibraryQueryError as exc:
                self._send_html(f"<h1>{esc(str(exc))}</h1>", status=400)
            except Exception:
                traceback.print_exc()
                self._send_html("<h1>页面渲染失败</h1><p>请查看服务端日志。</p>", status=500)
            return
        if parsed.path in {"/admin", "/account"}:
            with session(self.settings.database_target) as connection:
                user = self._current_user(connection)
                if user is None:
                    self._redirect("/login")
                    return
                if parsed.path == "/account":
                    back = _account_back(connection, user, query.get("return_to", [""])[0])
                    csrf = _form_token(self._session_token())
                    notice = take_feedback(csrf, "/account", query.get("notice", [""])[0])
                    self._send_html(render_account(user, csrf, back=back, message=notice.fields["message"] if notice else ""))
                    return
            if user["must_change_password"]:
                self._redirect("/account")
                return
            notice = take_feedback(_form_token(self._session_token()), "/admin", query.get("notice", [""])[0])
            self._admin_page(user, query.get("view", ["users"])[0], msg=notice.fields["message"] if notice else "",
                             status_filter=query.get("status", ["all"])[0],
                             expanded_workspace=query.get("expanded", [""])[0])
            return
        if parsed.path in STATIC_TYPES:
            name = parsed.path.rsplit("/", 1)[-1]
            self._send_bytes((STATIC / name).read_bytes(), STATIC_TYPES[parsed.path])
            return
        if parsed.path == "/api/notifications":
            self._api_notifications(query)
            return
        if parsed.path == "/api/target-snapshot":
            self._target_snapshot(query)
            return
        if parsed.path in {"/api/operations/events", "/api/operations/schedule"}:
            try:
                self._api_operations(parsed.path.rsplit("/", 1)[-1], query)
            except StoredRecordError as exc:
                self._send_json({"error": str(exc)}, status=422)
            except Exception:
                traceback.print_exc()
                self._send_json({"error": "视图读取失败"}, status=500)
            return
        if parsed.path == "/api/catalog/results":
            try:
                self._api_catalog_results(query)
            except StoredRecordError as exc:
                self._send_json({"error": str(exc)}, status=422)
            except Exception:
                traceback.print_exc()
                self._send_json({"error": "目录读取失败"}, status=500)
            return
        self._send_html("<h1>404</h1>", status=404)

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
        form = {key: values[0] for key, values in urllib.parse.parse_qs(raw, keep_blank_values=True).items()}
        expected = _form_token(self._session_token())
        if not expected or not hmac.compare_digest(form.get("csrf", "").encode("utf-8"), expected.encode("ascii")):
            self._send_html('<h1>表单已失效</h1><p>请重新打开页面后提交。</p><a href="/">返回平台</a>', status=403)
            return
        action = parsed.path.rsplit("/", 1)[-1]
        if action == "login":
            self._login(form)
            return
        if action == "logout":
            self._logout()
            return
        with session(self.settings.database_target) as connection:
            user = self._current_user(connection)
        if user is None:
            self._redirect("/login")
            return
        if action in {"account_name", "account_password"}:
            self._change_account(action, user, form)
            return
        if user["must_change_password"]:
            self._redirect("/account")
            return
        if action.startswith("admin_"):
            self._handle_admin(action, user, form)
            return
        if user["role"] != "member":
            self._send_html('<h1>此操作需要业务账号</h1><a href="/admin">返回平台管理</a>', status=403)
            return
        if action == "onboarding":
            self._handle_onboarding(user, form)
            return
        workspace_id = form.get("workspace", "").strip()
        if not workspace_id:
            self._send_html('<h1>提交缺少工作区</h1><p>请打开要操作的工作区后重新提交。</p>'
                            '<a href="/">返回工作台</a>', status=422)
            return
        if action == "explain_proposal":
            self._handle_explain_proposal(user, form, workspace_id)
            return
        if action == "interpret_planning_request":
            self._handle_planning_request(user, form)
            return
        if parsed.path == "/actions/equipment_create":
            self._handle_equipment_create(user, form, workspace_id)
            return
        try:
            with session(self.settings.database_target) as connection:
                if action not in {"survey", "update_equipment", "inject_event"}:
                    self._begin_authorized_write(connection, user["id"], "member", workspace_id)
                elif not _can_open_workspace(connection, user, workspace_id):
                    raise PermissionError("当前用户不属于该工作区")
                tab, message, level = self._dispatch(action, form, connection, workspace_id, user["id"], now=utcnow())
        except PermissionError as exc:
            self._send_html(f'<h1>操作未获授权</h1><p>{exc}</p><a href="/">返回平台</a>', status=403)
            return
        except (ValueError, KeyError) as exc:
            if action == "update_equipment":
                try:
                    ctx = self._context({"workspace": [workspace_id], "tab": ["equipment"], "edit": ["1"]})
                except PermissionError:
                    self._send_html("<h1>此工作区的访问权限已变更</h1>", status=403)
                    return
                except EquipmentProfileError as read_error:
                    self._send_html(f"<h1>设备配置无法读取</h1><p>{esc(str(read_error))}</p>", status=422)
                    return
                ctx.update(equipment_draft=form, equipment_error=str(exc),
                           equipment_field_errors=exc.fields if isinstance(exc, EquipmentFormError) else {})
                self._send_html(render_page(ctx), status=422)
                return
            tab, message, level = self._fallback(action), str(exc), "error"
        except Exception as exc:
            traceback.print_exc()
            tab, message, level = self._fallback(action), f"操作失败：{type(exc).__name__}：{exc}", "error"
        query = {"workspace": workspace_id, "tab": tab, "msg": message[:500], "msg_level": level}
        preview_id = getattr(self, "_last_preview_id", None)
        if level == "error" and action in {"confirm", "reject"}:
            preview_id = form.get("preview_id")
        if preview_id:
            query.update(tab="proposal", preview=preview_id)
        elif level == "error" and action == "preview" and form.get("proposal_id"):
            query.update(tab="proposal", proposal=form["proposal_id"])
        elif tab == "proposal" and action == "reject":
            query["proposal"] = self._result_proposal_id
        elif action == "open_recommendation" and level == "info":
            query["proposal"] = self._result_proposal_id
        elif action == "open_recommendation":
            query.update({key: form[key] for key in RECOMMENDATION_FIELDS if key in form},
                         catalog=form.get("catalog", ""), search_recommendations="1")
        origin = proposal_return_fields(form)
        if query["tab"] == "proposal" or (tab == "schedule" and origin.get("from_tab")):
            query.update(origin)
        version_id = getattr(self, "_result_version_id", None)
        if version_id and tab == "schedule":
            query["version"] = version_id
        if tab == "schedule" and getattr(self, "_result_schedule_day", None):
            query["agenda_day"] = self._result_schedule_day
        if tab == "events" and getattr(self, "_last_event_id", None):
            query["event"] = self._last_event_id
        if action == "set_survey_target" or (action == "survey" and form.get("library") == "1"):
            query.update(library="1", **{key: form[key] for key in (*LIBRARY_FILTERS, "library_page") if key in form})
            if action == "set_survey_target":
                query["library_target"] = form.get("target", "").strip()
        if action == "generate_day_proposals":
            query.update({key: form.get(key, "") for key in ("catalog", "target", "day", "mode", "chart_month", "q")})
            query["view"] = "windows" if level == "error" and not form.get("mode") else "proposals"
        self.send_response(303)
        anchor = ("#catalog-browser" if form.get("mode") and query["tab"] != "schedule"
                  else "#catalog-results" if action == "generate_day_proposals"
                  else "#catalog-recommendations" if action == "open_recommendation" and tab == "catalog" else "")
        self.send_header("Location", "/?" + urllib.parse.urlencode(query) + anchor)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _dispatch(self, action: str, form: dict[str, str], connection: Any, workspace_id: str, actor: str,
                  *, now: datetime) -> tuple[str, str, str]:
        if action == "update_equipment":
            base_version = form.get("base_version", "")
            profile = save_equipment_edit(
                connection, workspace_id, base_version, form, actor,
                authorize_write=lambda: self._check_authorized_write(connection, actor, "member", workspace_id),
            )
            if profile["identity"]["version"] == base_version:
                return "equipment", "参数与当前配置相同。", "info"
            return "equipment", "已保存设备参数。请在年度机会目录中生成适用于新配置的目录。", "info"
        if action == "read_notifications":
            mark_notifications_read(connection, workspace_id, int(form["until_id"]))
            return "events", "已将当前通知标为已读。", "info"
        if action == "set_survey_target":
            message = update_survey_selection(connection, workspace_id, self.settings.target_source,
                                              form.get("target", "").strip(), form.get("selected", ""), actor)
            return "catalog", message, "info"

        if action == "survey":
            profile = latest_profile(connection, workspace_id)
            if not profile:
                raise ValueError("设备配置不存在")
            choices = survey_target_selections(connection, workspace_id) if self.settings.target_source == "real" else {}
            built = build_survey_catalog(connection, workspace_id, profile, self.settings.target_source, "用户手动刷新年度目录")
            self._begin_authorized_write(connection, actor, "member", workspace_id)
            if latest_profile(connection, workspace_id)["identity"]["version"] != profile["identity"]["version"]:
                raise ValueError("计算期间设备参数已更新，请重新生成目录")
            if self.settings.target_source == "real" and survey_target_selections(connection, workspace_id) != choices:
                raise ValueError("计算期间目标清单已更新，请重试")
            insert_catalog(connection, built)
            counts = built["coverage"]["diff_counts"]
            return (
                "catalog",
                f"目录 {built['id']} 已生成：{built['n_visible']}/{built['target_count']} 个目标可见，"
                f"{built['opportunity_count']} 个目录窗口，"
                f"耗时 {built['coverage']['elapsed_ms']} ms；新增/移除/变化 "
                f"{counts['added']}/{counts['removed']}/{counts['changed']}。",
                "info",
            )

        if action == "generate_day_proposals":
            target_id, day = _planning_selection(form)
            catalog = get_catalog(connection, workspace_id, form.get("catalog", ""))
            if catalog is None:
                raise ValueError("指定的年度目录不可用。")
            profile = latest_profile(connection, workspace_id)
            require_plannable_catalog(catalog, profile, self.settings.target_source)
            selected = catalog_target_coverage(catalog).get(target_id)
            if selected is None:
                raise ValueError("请选择目录中的目标")
            if day not in selected["dates"]:
                raise ValueError("所选日期没有可见窗口。")
            target = catalog_target(connection, target_id, catalog)
            require_catalog_target(catalog, target, self.settings.target_source, day)
            count, replaced, withdrawn = _reconcile_day_proposals(
                connection, workspace_id, catalog, profile, target, day, now=now,
            )
            if count:
                message = f"已按最新日程生成当天的 {count} 个候选方案"
                if replaced:
                    message += f"，替换 {replaced} 个"
                if withdrawn:
                    message += f"，撤回 {withdrawn} 个"
                return "catalog", message + "。", "info"
            message = ("按当前日程未能生成达标候选，请查看设备占用或选择其他日期。"
                       if self.settings.target_source == "real"
                       else "当天没有可生成候选方案的时段。请核对计算窗口、设备准备和积分时长。")
            return "catalog", message, "warn"

        if action == "open_recommendation":
            catalog = get_catalog(connection, workspace_id, form.get("catalog", ""))
            if catalog is None:
                raise ValueError("指定的年度目录不可用。")
            original = recommendation_query(form, catalog)
            day = form.get("selection_day", "")
            selection = recommendation_query({
                **original.fields(), "recommend": "target", "recommend_target": form.get("selection_target", ""),
                "recommend_start": day, "recommend_end": day,
            }, catalog)
            if not original.start <= selection.start <= original.end or (
                original.target and original.target != selection.target
            ):
                raise ValueError("方案已超出本次查询范围，请重新查询。")
            profile = latest_profile(connection, workspace_id)
            rows = search_recommendations(connection, catalog, profile, self.settings.target_source, selection, now=now)
            options = [option for row in rows for option in (row.preferred, row.shortest) if option is not None]
            proposal_id = form.get("proposal_id", "")
            proposal = next((option for option in options if option["id"] == proposal_id), None)
            if proposal is None:
                raise ValueError("推荐已随日程或时间更新，请重新选择。")
            proposal["id"] = stable_id("prop", "recommendation", proposal_id)
            catalog_window_trace(proposal)["recommendation"] = True
            insert_proposals(connection, [proposal])
            self._result_proposal_id = proposal["id"]
            return "proposal", "", "info"

        if action == "reconcile_event_proposals":
            profile = latest_profile(connection, workspace_id)
            event_id = (form.get("event") or "").strip()
            if not profile:
                raise ValueError("设备配置不存在")
            if not event_id:
                raise ValueError("缺少事件标识")

            created, replaced, withdrawn, note = reconcile_event_proposals(
                connection=connection, workspace_id=workspace_id,
                event_id=event_id, profile=profile, now=now,
            )
            self._last_event_id = event_id
            message = f"已按最新日程重算真实事件候选：生成 {created} 个"
            if replaced:
                message += f"，替换 {replaced} 个"
            if withdrawn:
                message += f"，撤回 {withdrawn} 个"
            if note:
                message += f"。{note}"
            return "events", message + "。", "info" if created else "warn"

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
                authorize_write=lambda: self._check_authorized_write(connection, actor, "member", workspace_id),
            )
            item = result["results"][0] if result["results"] else {"status": "missing"}
            self._last_event_id = item.get("event_id")
            return (
                "events",
                f"事件注入 {key}：{item['status']}；生成方案 {item.get('proposals', 0)} 个，"
                f"通知 {item.get('notifications', 0)} 个，轨道 {item.get('ranking_mode', '—')}。",
                "info" if item["status"] != DUPLICATE else "warn",
            )

        if action == "preview":
            proposal = get_proposal(connection, workspace_id, form.get("proposal_id", ""))
            if not proposal:
                raise ValueError("方案不存在或不属于当前工作区")
            base = latest_schedule(connection, workspace_id)
            trace = catalog_window_trace(proposal)
            if trace and trace.get("recommendation") and trace["schedule_version_id"] != (base["id"] if base else None):
                raise ValueError("已发布日程有更新，请返回观测推荐重新查询。")
            profile = latest_profile(connection, workspace_id)
            require_catalog_proposal(connection, workspace_id, profile, self.settings.target_source, proposal)
            preview = preview_proposal(
                connection,
                workspace_id=workspace_id,
                profile=profile,
                proposal=proposal,
                base_version=base,
                actor=actor,
                now=now,
            )
            if preview["status"] == ALREADY_SCHEDULED:
                return self._schedule_result(preview, proposal)
            self._last_preview_id = preview["id"]
            if preview["status"] == READY:
                return "proposal", "", "info"
            reason = preview["validation"]["violations"][0]["message"]
            return "proposal", f"预览暂不可确认：{reason}。", "warn"

        if action == "confirm":
            profile = latest_profile(connection, workspace_id)
            preview_id = form.get("preview_id", "")
            result = confirm_preview(
                connection,
                workspace_id=workspace_id,
                profile=profile,
                preview_id=preview_id,
                idempotency_key=form.get("idempotency_key", ""),
                actor=actor,
                note=(form.get("note") or "").strip(),
                now=now,
                validate_proposal=lambda proposal: require_catalog_proposal(
                    connection, workspace_id, profile, self.settings.target_source, proposal,
                ),
            )
            preview = get_preview(connection, workspace_id, preview_id)
            proposal = get_proposal(connection, workspace_id, preview["proposal_id"])
            return self._schedule_result(result, proposal)

        if action == "reject":
            preview_id = form.get("preview_id", "")
            result = reject_proposal(
                connection,
                workspace_id=workspace_id,
                preview_id=preview_id,
                actor=actor,
                note=(form.get("note") or "").strip(),
            )
            preview = get_preview(connection, workspace_id, preview_id)
            proposal = get_proposal(connection, workspace_id, preview["proposal_id"])
            if result["status"] == ALREADY_SCHEDULED:
                return self._schedule_result(result, proposal)
            self._result_proposal_id = preview["proposal_id"]
            return "proposal", "已拒绝此次变更，未发布新的日程版本。", "info"

        raise ValueError(f"未知操作：{action}")

    def _schedule_result(self, result: dict[str, Any], proposal: dict[str, Any] | None) -> tuple[str, str, str]:
        self._result_version_id = result["version"]["id"]
        if proposal is not None:
            self._result_schedule_day = parse_iso_utc(proposal["start_utc"]).date().isoformat()
        message = {
            PUBLISHED: "日程已发布",
            IDEMPOTENT: "该确认已发布，已打开原版本",
            ALREADY_SCHEDULED: "方案已在当前日程中",
        }[result["status"]]
        return "schedule", f"{message}。", "info"

    def _handle_explain_proposal(self, user: dict[str, Any], form: dict[str, str], workspace_id: str) -> None:
        proposal_id = (form.get("proposal_id") or "").strip()
        if not proposal_id:
            self._send_html('<h1>缺少方案参数</h1><a href="/">返回平台</a>', status=400)
            return
        query: dict[str, Any] = {
            "workspace": workspace_id,
            "tab": "proposal",
            "proposal": proposal_id,
            **proposal_return_fields(form),
        }
        if not self.settings.llm_enabled:
            query.update(msg="未配置模型服务，请设置 BEAM_LLM_ENDPOINT / BEAM_LLM_API_KEY / BEAM_LLM_MODEL。",
                         msg_level="warn")
            self._redirect("/?" + urllib.parse.urlencode(query))
            return
        try:
            with session(self.settings.database_target, read_snapshot=True) as connection:
                if not _can_open_workspace(connection, user, workspace_id):
                    self._send_html('<h1>操作未获授权</h1><a href="/">返回平台</a>', status=403)
                    return
                proposal = get_proposal(connection, workspace_id, proposal_id)
                target = proposal_target(connection, proposal) if proposal else None
                if proposal is None or target is None:
                    self._send_html('<h1>方案不可用</h1><a href="/">返回平台</a>', status=404)
                    return
                row = connection.execute(
                    "SELECT record_id FROM proposals WHERE workspace_id = ? AND id = ?",
                    (workspace_id, proposal_id),
                ).fetchone()
                expected_record_id = row["record_id"] if row is not None else None
                if self._target_state(connection, proposal, target) != "current":
                    query.update(msg="该方案计算后目标轨道已更新，请重新生成方案后再解释。", msg_level="warn")
                    self._redirect("/?" + urllib.parse.urlencode(query))
                    return
                state = self._explanation_context(connection, workspace_id, proposal, target)
        except ValueError as exc:
            self._send_html(f"<h1>{esc(str(exc))}</h1>", status=422)
            return
        attempt = state["attempt"]
        if attempt is not None and attempt["status"] == EXPLANATION_READY and form.get("regenerate") != "1":
            query.update(msg="已载入已保存的解释。", msg_level="info")
            self._redirect("/?" + urllib.parse.urlencode(query))
            return
        started = time.monotonic()
        try:
            result = ai.explain(self.settings, state["facts"])
        except ai.ModelError as exc:
            status, output, usage, error = EXPLANATION_FAILED, None, None, str(exc)
            latency_ms = int((time.monotonic() - started) * 1000)
        else:
            status, output, usage, error = EXPLANATION_READY, result["output"], result["usage"], ""
            latency_ms = result["latency_ms"]
        try:
            with session(self.settings.database_target) as connection:
                self._begin_authorized_write(connection, user["id"], "member", workspace_id)
                row = connection.execute(
                    "SELECT record_id FROM proposals WHERE workspace_id = ? AND id = ?",
                    (workspace_id, proposal_id),
                ).fetchone()
                if row is None or expected_record_id is None or row["record_id"] != expected_record_id:
                    query.update(msg="方案已更新或已清空，请重新生成解释。", msg_level="warn")
                    self._redirect("/?" + urllib.parse.urlencode(query))
                    return
                save_explanation(
                    connection,
                    workspace_id=workspace_id,
                    entity_type="proposal",
                    entity_id=proposal_id,
                    model=self.settings.llm_model,
                    endpoint_host=ai.endpoint_host(self.settings),
                    prompt_version=ai.PROMPT_VERSION,
                    input_hash=state["hash"],
                    status=status,
                    output=output,
                    usage=usage,
                    error=error,
                    latency_ms=latency_ms,
                )
        except PermissionError as exc:
            self._send_html(f'<h1>操作未获授权</h1><p>{esc(str(exc))}</p>', status=403)
            return
        except Exception:
            traceback.print_exc()
            self._send_html('<h1>解释记录保存失败</h1><p>请查看服务端日志后重试。</p>', status=500)
            return
        if status == EXPLANATION_FAILED:
            query.update(msg=f"解释生成失败：{error}", msg_level="error")
        else:
            query.update(msg="已生成科学解释。", msg_level="info")
        self._redirect("/?" + urllib.parse.urlencode(query))

    def _handle_planning_request(self, user: dict[str, Any], form: dict[str, str]) -> None:
        workspace = form.get("workspace", "")
        catalog_id = form.get("catalog", "")
        query = {"workspace": workspace, "tab": "catalog", "catalog": catalog_id, "recommend": "target"}
        now = utcnow()
        try:
            with session(self.settings.database_target, read_snapshot=True) as connection:
                if not _can_open_workspace(connection, user, workspace):
                    self._send_html("<h1>操作未获授权</h1>", status=403)
                    return
                catalog = get_catalog(connection, workspace, catalog_id)
                if catalog is None:
                    raise ValueError("请先生成年度目录。")
                profile = latest_profile(connection, workspace)
                require_plannable_catalog(catalog, profile, self.settings.target_source)
            if not self.settings.llm_enabled:
                raise ValueError("请配置模型服务，或使用下方按目标、按日期查询。")
            prompt = form.get("planning_request", "").strip()
            if not prompt or len(prompt) > 500:
                raise ValueError("请输入 1 至 500 字的观测需求。")
            first, last = coverage_span(catalog)
            targets = catalog_target_coverage(catalog)
            default_target = form.get("planning_target", "")
            if default_target and default_target not in targets:
                raise ValueError("请选择当前年度目录中的目标。")
            previous = {key: form[key] for key in RECOMMENDATION_FIELDS if key in form}
            intent = ai.interpret_planning_request(self.settings, prompt, {
                "today_utc": now.date().isoformat(),
                "start": max(first, min(now.date(), last)).isoformat(),
                "end": last.isoformat(),
                "selected_target": default_target,
                "previous_query": previous,
                "targets": {key: value["name"] for key, value in targets.items()},
            })
            if intent["clarification"]:
                raise ValueError(intent["clarification"][:300])
            if intent["method"] != "range_rate":
                raise ValueError("当前推荐支持测距测速定轨，请选择这一观测方式。")
            parsed = recommendation_query(intent, catalog)
            query.update(parsed.fields(), search_recommendations="1")
        except (ValueError, ai.ModelError) as exc:
            query.update(msg=str(exc), msg_level="warn")
        self._redirect("/?" + urllib.parse.urlencode(query) + "#catalog-recommendations")

    def _fallback(self, action: str) -> str:
        if action in {"survey", "set_survey_target", "generate_day_proposals", "open_recommendation"}:
            return "catalog"
        if action == "update_equipment":
            return "equipment"
        if action in {"inject_event", "read_notifications"}:
            return "events"
        return "schedule"

    def _context(self, query: dict[str, list[str]]) -> dict[str, Any]:
        with session(self.settings.database_target, read_snapshot=True) as connection:
            user = self._current_user(connection)
            if user is None or user["role"] != "member" or user["must_change_password"]:
                raise PermissionError("需要业务账号")
            return self._workbench_context(connection, user, list_workspaces(connection, user["id"]), query)

    def _workbench_context(self, connection: Any, user: dict[str, Any], workspaces: list[dict[str, Any]],
                           query: dict[str, list[str]], *, planning_fragment: bool = False) -> dict[str, Any]:
        tab = query.get("tab", [DEFAULT_TAB])[0].strip()
        if tab not in WORKBENCH_VIEW_FIELDS:
            tab = DEFAULT_TAB
        requested_workspace = query.get("workspace", [""])[0].strip()
        workspace = next((item for item in workspaces if item["id"] == requested_workspace), None)
        if not requested_workspace and workspaces:
            workspace = workspaces[0]
        if workspace is None:
            raise PermissionError("当前用户不属于该工作区")
        workspace_id = workspace["id"]
        preview_id = query.get("preview", [""])[0] if tab in {"proposal", "schedule"} else ""
        preview = get_preview(connection, workspace_id, preview_id) if preview_id else None
        if preview is not None:
            tab = "proposal"

        ctx = {
            "settings": self.settings,
            "user": user,
            "csrf": _form_token(self._session_token()),
            "workspaces": workspaces,
            "workspace": workspace,
            "account_origin": _workbench_location(workspace_id, tab, query),
            "account_view_fields": (*WORKBENCH_VIEW_FIELDS[tab], "theme"),
            "tab": tab,
            "msg": query.get("msg", [""])[0],
            "msg_level": query.get("msg_level", ["info"])[0],
            "unread": unread_notifications(connection, workspace_id),
            "theme": resolve_theme(query.get("theme", [""])[0]),
            "labels": {"ranking": RANKING_LABELS, "feasibility": FEASIBILITY_LABELS, "mode": MODE_LABELS},
        }
        if tab == "events":
            notifications = list_notifications(connection, workspace_id, limit=50, latest=True)
            events = list_events(connection, workspace_id)
            requested = query.get("event", [""])[0]
            selected = get_event(connection, workspace_id, requested) if requested else next(iter(events), None)
            ctx.update(events=events, selected_event=selected,
                       notifications=notifications, notification_cursor=notifications[-1]["id"] if notifications else 0,
                       **_event_detail_context(connection, workspace_id, selected))
        else:
            ctx["notification_cursor"] = notification_cursor(connection, workspace_id)

        if tab == "catalog":
            if not planning_fragment and query.get("library") == ["1"]:
                profile = latest_profile(connection, workspace_id)
                ctx["library"] = library_context(connection, workspace_id, profile, self.settings.target_source, query)
                return ctx
            requested = query.get("catalog", [""])[0]
            catalog = get_catalog(connection, workspace_id, requested) if requested else None
            if planning_fragment:
                if catalog is None:
                    return ctx
                target = query.get("target", [""])[0]
                catalog = {**catalog,
                           "coverage": {**catalog["coverage"], "target_source": catalog_source(catalog)},
                           "opportunities": [window for window in catalog["opportunities"]
                                             if window["target_id"] == target]}
            else:
                catalogs = list_catalogs(connection, workspace_id)
                if catalog is None:
                    catalog = latest_catalog_for_source(connection, workspace_id, self.settings.target_source)
                ctx.update(profile=latest_profile(connection, workspace_id), catalogs=catalogs)
            catalog_query = query
            if catalog and not planning_fragment:
                today = utcnow()
                first, last = coverage_span(catalog)
                draft = {key: query[key][0] for key in RECOMMENDATION_FIELDS if key in query}
                selected_day = _iso_day(query.get("day", [""])[0])
                if selected_day is None or not first <= selected_day <= last:
                    selected_day = max(first, min(today.date(), last))
                defaults = {"recommend": "day" if query.get("mode", [""])[0] == "day" else "target",
                            "recommend_start": selected_day.isoformat(),
                            "recommend_end": last.isoformat(), "recommend_margin": str(DEFAULT_MARGIN_DB),
                            "recommend_priority": "balanced"}
                ctx.update(recommendation_draft={**defaults, **draft}, recommendation_span=(first, last))
                if query.get("search_recommendations", [""])[0] == "1":
                    try:
                        requested_query = recommendation_query(draft, catalog)
                        rows = search_recommendations(
                            connection, catalog, ctx["profile"], self.settings.target_source, requested_query, now=today,
                        )
                    except ValueError as exc:
                        ctx["recommendation_error"] = str(exc)
                    else:
                        ctx.update(recommendation_rows=recommendation_view_rows(rows),
                                   recommendation_query=requested_query)
                        browse_day = requested_query.start.isoformat() if requested_query.start == requested_query.end else ""
                        catalog_query = {**query, "mode": [requested_query.mode], "target": [requested_query.target],
                                         "day": [browse_day], "view": [""]}
            ctx.update(catalog=catalog, **_catalog_results_context(
                connection, catalog, catalog_query, self.settings.target_source,
                getattr(getattr(self, "server", None), "window_cache", None),
            ))
            if catalog:
                ctx.update(_catalog_schedule_context(connection, workspace_id, ctx, planning_only=planning_fragment))
            if requested and (catalog is None or catalog["id"] != requested):
                ctx.update(msg="指定的目录版本不可用。此页显示当前工作区的最新目录。", msg_level="warn")
        elif tab == "equipment":
            ctx.update(profile=latest_profile_for_edit(connection, workspace_id),
                       edit_equipment=query.get("edit", [""])[0] == "1")
        elif tab == "proposal":
            proposal_id = preview["proposal_id"] if preview else query.get("proposal", [""])[0]
            proposal = get_proposal(connection, workspace_id, proposal_id) if proposal_id else None
            ctx["proposal"] = proposal
            ctx["proposal_return"] = _proposal_origin(query)
            ctx.update(ctx["proposal_return"])
            if proposal is not None:
                version = None
                if proposal["catalog_version_id"] is not None:
                    try:
                        version = get_catalog(connection, workspace_id, proposal["catalog_version_id"])
                    except LegacyCatalogError:
                        pass  # 详情仍可使用方案自身的计算证据。
                ctx.update(self._proposal_details(connection, workspace_id, proposal, version))
                self._planning_catalog(connection, ctx, proposal, version, planning_fragment=planning_fragment)
            if preview is not None:
                current = ctx["proposal_schedule"] if proposal else latest_schedule(connection, workspace_id)
                deadline, time_error = preview_timing(preview, proposal, now=utcnow())
                if (preview["status"] == READY and preview["diff"] is not None
                        and preview["validation"].get("validator") != SCHEDULE_VALIDATOR
                        and current is not None and current["id"] == preview["base_version_id"]):
                    profile = latest_profile(connection, workspace_id)
                    items = apply_schedule_diff(current["items"], preview["diff"])
                    preview = {**preview, "validation": validate_items(items, profile)}
                ctx.update(preview=preview, preview_base_latest=current,
                           preview_publish_deadline=deadline.isoformat() if deadline is not None else None,
                           preview_time_error=time_error,
                           preview_window_end=proposal["expires_at"] if proposal is not None else None,
                           preview_proposal_status=proposal["status"] if proposal is not None else None,
                           preview_proposal_scheduled=current is not None and has_scheduled_proposal(current, preview["proposal_id"]))
                if preview["status"] == REJECTED:
                    ctx["msg"] = ""
            elif preview_id:
                ctx.update(msg="日程变更预览不可用。", msg_level="warn")
        elif tab == "schedule":
            requested = query.get("version", [""])[0]
            schedule = (get_schedule(connection, workspace_id, requested) if requested else None
                        ) or latest_schedule(connection, workspace_id)
            ctx.update(schedule=schedule, schedules=list_schedule_history(connection, workspace_id),
                       proposal_return=_proposal_origin(query),
                       **self._schedule_preferences(user["id"], workspace_id, query))
            if requested and (schedule is None or schedule["id"] != requested):
                ctx.update(msg="指定的日程版本不可用。此页显示当前工作区的最新日程。", msg_level="warn")
        return ctx

    def _planning_catalog(self, connection: Any, ctx: dict[str, Any], proposal: dict[str, Any],
                          version: dict[str, Any] | None, *, planning_fragment: bool) -> None:
        trace = ctx.get("proposal_catalog_windows")
        mode = ctx.get("mode")
        if not trace or not trace["day"] or mode not in {"day", "target"}:
            return
        if version is None:
            return
        opening = {"catalog": version, "mode": mode, "chart_month": ctx.get("chart_month", ""), "q": ctx.get("q", "")}
        ctx["planning_catalog"] = opening
        if planning_fragment:
            return
        workspace = ctx["workspace"]["id"]
        source = {"mode": [mode], "chart_month": [ctx.get("chart_month", "")], "q": [ctx.get("q", "")]}
        if mode == "day":
            source["day"] = [trace["day"]]
        else:
            source["target"] = [proposal["target_id"]]
        profile = latest_profile(connection, workspace)
        opening.update(catalogs=list_catalogs(connection, workspace), profile=profile,
                       catalog_planning_error=catalog_planning_error(version, profile, self.settings.target_source),
                       **_catalog_filters(version, source))
        opening.update(_catalog_schedule_context(connection, workspace, {**opening, "proposals": []}))

    def _proposal_profile_version(self, connection: Any, workspace_id: str,
                                  proposal: dict[str, Any]) -> str | None:
        """取方案计算时的设备版本：事件方案看证据，目录方案看目录版本。"""
        if proposal.get("event_id"):
            for item in proposal.get("evidence") or []:
                if isinstance(item, dict) and item.get("profile_version"):
                    return str(item["profile_version"])
            return None
        catalog_id = proposal.get("catalog_version_id")
        if not catalog_id:
            return None
        try:
            catalog = get_catalog(connection, workspace_id, catalog_id)
        except LegacyCatalogError:
            return None
        return str(catalog["profile_version"]) if catalog and catalog.get("profile_version") else None

    def _snapshot_sha(self, connection: Any, snapshot_id: int | None) -> str | None:
        if snapshot_id is None:
            return None
        row = connection.execute("SELECT sha256 FROM source_snapshots WHERE id = ?", (snapshot_id,)).fetchone()
        return row["sha256"] if row is not None else None

    def _target_state(self, connection: Any, proposal: dict[str, Any],
                      target: dict[str, Any] | None) -> str:
        """current / stale / unknown：比较方案实际使用的目标修订（版本与快照内容哈希）。

        快照行 ID 只标识一次接收记录，同一内容被不同工作区重复接收会得到不同行 ID；
        因此这里比较快照内容哈希，行 ID 不同但内容相同仍判 current。
        """
        stored_version = proposal.get("target_orbit_version")
        current_version = target.get("orbit_version") if target is not None else None
        if stored_version is None:
            return "unknown"
        if current_version is None or str(stored_version) != str(current_version):
            return "stale"
        stored_hash = proposal.get("target_input_hash")
        if stored_hash is not None and target is not None:
            return "current" if target_input_fingerprint(target) == stored_hash else "stale"
        stored_snapshot = proposal.get("target_snapshot_id")
        current_snapshot = target.get("source_snapshot_id") if target is not None else None
        if stored_snapshot is None and current_snapshot is None:
            return "current"
        if stored_snapshot is None or current_snapshot is None:
            return "stale"
        stored_sha = self._snapshot_sha(connection, stored_snapshot)
        current_sha = self._snapshot_sha(connection, current_snapshot)
        if stored_sha is None or current_sha is None:
            return "current" if stored_snapshot == current_snapshot else "stale"
        return "current" if stored_sha == current_sha else "stale"

    def _explanation_context(self, connection: Any, workspace_id: str, proposal: dict[str, Any],
                             target: dict[str, Any]) -> dict[str, Any]:
        day = parse_iso(proposal["start_utc"]).date()
        rows = list_proposals(
            connection, workspace_id,
            catalog_version_id=proposal.get("catalog_version_id"),
            event_id=proposal.get("event_id"),
            target_id=proposal["target_id"],
            observing_day=day,
        )
        rows = [row for row in rows if row.get("status") == ACTIVE]
        current_profile = self._proposal_profile_version(connection, workspace_id, proposal)
        if current_profile is not None:
            rows = [row for row in rows
                    if self._proposal_profile_version(connection, workspace_id, row) == current_profile]
        if proposal.get("catalog_version_id"):
            try:
                catalog = get_catalog(connection, workspace_id, proposal["catalog_version_id"])
            except LegacyCatalogError:
                catalog = None
            proposal, *rows = _catalog_reference_proposals(connection, catalog, [proposal, *rows])
        facts = ai.build_facts(proposal, target, ai.trim_alternatives(rows, proposal["id"]))
        key_hash = ai.input_hash(self.settings, facts)
        state = explanation_for_key(
            connection, workspace_id, "proposal", proposal["id"], ai.PROMPT_VERSION, key_hash,
        )
        history = latest_explanation(connection, workspace_id, "proposal", proposal["id"])
        if history and ai.contains_internal_terms(history["output_json"]):
            history = None
        return {
            "facts": facts,
            "hash": key_hash,
            "success": state["success"],
            "attempt": state["attempt"],
            "history": history,
        }

    def _proposal_details(self, connection: Any, workspace_id: str, proposal: dict[str, Any],
                          version: dict[str, Any] | None) -> dict[str, Any]:
        deadline, time_error = proposal_timing(proposal, now=utcnow())
        current = latest_schedule(connection, workspace_id)
        items = current["items"] if current else []
        target = proposal_target(connection, proposal)
        details = {
            "proposal": proposal,
            "proposal_target": target,
            "proposal_schedule": current,
            "proposal_agenda": [(schedule_item_timing(item)[1], item) for item in items],
            "proposal_scheduled": current is not None and has_scheduled_proposal(current, proposal["id"]),
            "proposal_setup_start": deadline.isoformat(),
            "proposal_time_error": time_error,
        }
        profile = latest_profile(connection, workspace_id)
        if items and profile is not None:
            details["proposal_schedule_status"] = proposal_schedule_status(
                proposal, items, profile["constraints"]["max_continuous_seconds"]
            )
        if proposal["catalog_version_id"] is not None:
            details["proposal_planning_error"] = catalog_proposal_error(
                connection, version, profile, self.settings.target_source, proposal,
            )
            proposal, = _catalog_reference_proposals(connection, version, [proposal])
            details["proposal"], trace = _proposal_with_catalog_windows(proposal, version)
            details["proposal_catalog_windows"] = trace
            saved_trace = catalog_window_trace(proposal)
            if saved_trace is not None and "source_refs" in saved_trace:
                details["proposal_library_sources"] = snapshot_sources(connection, saved_trace["source_refs"])
                details["proposal_library_model"] = f"{REAL_MODEL_LABEL}。{RCS_PROXY_LABEL}"
            if trace:
                calculation = trace["refined"] or trace["source"]
                if calculation:
                    details["proposal_quality_distance_au"] = calculation["min_range_au"]
        elif proposal["event_id"] is not None:
            if trace := event_window_evidence(proposal):
                details["proposal"] = {**proposal, "evidence": [item for item in proposal["evidence"] if item is not trace]}
                details["proposal_event_trace"] = trace
                details["proposal_quality_distance_au"] = trace["window"]["min_range_au"]
        if proposal["event_id"] is not None:
            source_event = get_event(connection, workspace_id, proposal["event_id"])
            source_payload = (source_event or {}).get("payload")
            if isinstance(source_payload, dict):
                details["proposal_source"] = source_payload.get("source")
                details["proposal_source_refs"] = source_payload.get("source_refs")
                details["proposal_data_nature"] = source_payload.get("data_nature")
        details["explanation_configured"] = self.settings.llm_enabled
        details["proposal_target_state"] = self._target_state(connection, proposal, target)
        details["proposal_target_stored"] = proposal.get("target_orbit_version")
        details["proposal_target_current"] = target.get("orbit_version") if target is not None else None
        if proposal["catalog_version_id"] is None:
            event_row = connection.execute(
                "SELECT id FROM events WHERE workspace_id = ? AND target_id = ? "
                "ORDER BY event_version DESC, (event_type='orbit_update') DESC, rowid DESC LIMIT 1",
                (workspace_id, proposal["target_id"]),
            ).fetchone()
            details["proposal_target_event_id"] = event_row["id"] if event_row else None
        if target is not None:
            try:
                explanation = self._explanation_context(connection, workspace_id, proposal, target)
            except ValueError as exc:
                details["explanation_error"] = str(exc)
            else:
                details.update(
                    explanation=explanation["success"],
                    explanation_attempt=explanation["attempt"],
                    explanation_history=explanation["history"],
                    explanation_hash=explanation["hash"],
                )
        return details


    def _target_snapshot(self, query: dict[str, list[str]]) -> None:
        workspace = query.get("workspace", [""])[0]
        with session(self.settings.database_target, read_snapshot=True) as connection:
            user = self._current_user(connection)
            if user is None:
                self._send_json({"error": "unauthorized"}, status=401)
                return
            if not _can_open_workspace(connection, user, workspace):
                self._send_json({"error": "forbidden"}, status=403)
                return
            row = connection.execute("SELECT payload FROM global_source_snapshots WHERE id=?",
                                     (query.get("id", [""])[0],)).fetchone()
        if row is None:
            self._send_json({"error": "快照不存在"}, status=404)
        else:
            self._send_bytes(row["payload"].encode("utf-8"), "application/json; charset=utf-8")

    def _api_catalog_results(self, query: dict[str, list[str]]) -> None:
        """Read results for the requested workspace and catalogue version."""
        workspace_id = query.get("workspace", [""])[0]
        catalog_id = query.get("catalog", [""])[0]
        if not workspace_id or not catalog_id:
            self._send_json({"error": "需要指定工作区与目录版本"}, status=400)
            return
        with session(self.settings.database_target, read_snapshot=True) as connection:
            user = self._current_user(connection)
            if user is None:
                self._send_json({"error": "unauthorized"}, status=401)
                return
            if not _can_open_workspace(connection, user, workspace_id):
                self._send_json({"error": "forbidden"}, status=403)
                return
            catalog = get_catalog(connection, workspace_id, catalog_id)
            if not catalog:
                self._send_json({"error": "目录版本不可用"}, status=404)
                return
            ctx = _catalog_results_context(connection, catalog, query, self.settings.target_source,
                                           getattr(getattr(self, "server", None), "window_cache", None))
            ctx.update(_catalog_schedule_context(connection, workspace_id, ctx))
        view = render_browser_fragment if query.get("region", [""])[0] == "browser" else render_results
        self._send_html(view({
            "workspace": {"id": workspace_id}, "catalog": catalog, "csrf": _form_token(self._session_token()),
            "labels": {"feasibility": FEASIBILITY_LABELS},
            **ctx,
        }))

    def _api_operations(self, tab: str, query: dict[str, list[str]]) -> None:
        workspace = query.get("workspace", [""])[0]
        if not workspace:
            self._send_json({"error": "需要指定工作区"}, status=400)
            return
        preference_cookie = ""
        with session(self.settings.database_target, read_snapshot=True) as db:
            user = self._current_user(db)
            if user is None:
                self._send_json({"error": "unauthorized"}, status=401)
                return
            if not _can_open_workspace(db, user, workspace):
                self._send_json({"error": "forbidden"}, status=403)
                return
            ctx = {"workspace": {"id": workspace}}
            if tab == "events":
                event_id = query.get("event", [""])[0]
                inspector_only = bool(event_id) and query.get("region", [""])[0] == "inspector"
                events = [] if inspector_only else list_events(db, workspace)
                selected = get_event(db, workspace, event_id) if event_id else next(iter(events), None)
                if event_id and not selected:
                    self._send_json({"error": "事件不可用"}, status=404)
                    return
                ctx.update(events=events, selected_event=selected,
                           labels={"feasibility": FEASIBILITY_LABELS, "ranking": RANKING_LABELS},
                           **_event_detail_context(db, workspace, selected))
                content = render_inspector(ctx) if inspector_only else render_inbox(ctx)
            else:
                version = query.get("version", [""])[0]
                preview_id = query.get("preview", [""])[0]
                schedule = get_schedule(db, workspace, version) if version else latest_schedule(db, workspace)
                preview = get_preview(db, workspace, preview_id) if preview_id else None
                if (version and not schedule) or (preview_id and not preview):
                    self._send_json({"error": "日程或预览不可用"}, status=404)
                    return
                ctx.update(schedule=schedule, preview=preview, **self._schedule_preferences(user["id"], workspace, query))
                ctx["proposal_return"] = _proposal_origin(query)
                preference_cookie = ctx["schedule_cookie"]
                if query.get("region", [""])[0] == "calendar":
                    content = render_calendar(ctx)
                else:
                    ctx["schedules"] = list_schedule_history(db, workspace)
                    content = render_schedule_view(ctx)
        self._send_html(content, preference_cookie=preference_cookie)

    def _api_notifications(self, query: dict[str, list[str]]) -> None:
        """前端每 30 秒来取一次新通知。

        只返回 since 之后的通知（最多 30 条），并告诉页面还有几条未读，
        让页面把新通知插进列表、更新“事件”上的角标。

        Args:
            query: URL 参数。workspace 是工作区，since 是上次取到的通知
                编号；没带或不是数字时当作 0，从头取。

        Returns:
            无返回值。
            结果直接以 JSON 发给浏览器：通知列表、新的编号、未读条数。
        """
        workspace_id = query.get("workspace", [""])[0].strip()
        try:
            since = int(query.get("since", ["0"])[0] or 0)
        except ValueError:
            since = 0
        with session(self.settings.database_target, read_snapshot=True) as connection:
            user = self._current_user(connection)
            if user is None:
                self._send_json({"error": "unauthorized"}, status=401)
                return
            if not workspace_id:
                self._send_json({"error": "需要工作区 ID（workspace）"}, status=400)
                return
            if not _can_open_workspace(connection, user, workspace_id):
                self._send_json({"error": "forbidden"}, status=403)
                return
            items = list_notifications(connection, workspace_id, since, 30)
            unread = unread_notifications(connection, workspace_id)
        cursor = max((item["id"] for item in items), default=since)
        self._send_json({"items": items, "cursor": cursor, "unread": unread})

    def _send_html(self, body: str, status: int = 200, *, session_cookie: str = "", preference_cookie: str = "") -> None:
        self._send_bytes(body.encode("utf-8"), "text/html; charset=utf-8", status,
                         session_cookie=session_cookie, preference_cookie=preference_cookie)

    def _send_json(self, payload: dict[str, Any], status: int = 200) -> None:
        self._send_bytes(
            json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            "application/json; charset=utf-8",
            status,
        )

    def _send_bytes(self, payload: bytes, content_type: str, status: int = 200, *, session_cookie: str = "",
                    preference_cookie: str = "") -> None:
        self.send_response(status)
        if session_cookie:
            self._set_session_cookie(session_cookie)
        if preference_cookie:
            self.send_header("Set-Cookie", preference_cookie)
        if content_type.startswith(("text/html", "application/json")):
            self.send_header("Cache-Control", "no-store")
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


def prepare_database(settings: Settings) -> None:
    from beamplanner.storage import init_db

    init_db(settings.database_target)


class ListenError(ValueError):
    """监听地址或端口无法绑定。"""


def serve(*, settings: Settings) -> None:
    try:
        server = ThreadingHTTPServer((settings.host, settings.port), BeamHandler)
    except OSError as exc:
        raise ListenError(f"BEAM_HOST={settings.host} / BEAM_PORT={settings.port} 无法监听：{exc}") from exc
    with server:
        prepare_database(settings)
        server.window_cache = RedisWindowCache(settings.redis_url) if settings.redis_url else None
        BeamHandler.settings = settings
        print(f"{BRAND_NAME} v{__version__} 运行于 http://{settings.host}:{server.server_port}")
        database = "PostgreSQL" if settings.rds_url else settings.db_path
        print(f"数据库：{database}，窗口缓存：{'Redis' if server.window_cache else '关闭'}")
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            if server.window_cache:
                server.window_cache.close()

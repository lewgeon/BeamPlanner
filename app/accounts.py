"""账户设置与本机密码恢复。调用方持有写事务。"""
from __future__ import annotations

import secrets
import sqlite3
import time
from ipaddress import ip_address
from typing import Any

from beamplanner_status import ACTIVE
from beamplanner.auth import (
    authenticate, create_session, get_user_by_username, hash_password, resolve_session, revoke_user_sessions,
    normalize_username, validated_display_name, verify_password,
)
from beamplanner.storage import audit
from beamplanner.utils import sha256_text


class LoginThrottled(ValueError):
    pass


def login_source(peer: str, trusted_proxy: str, forwarded_ip: str) -> str:
    if peer == trusted_proxy and forwarded_ip:
        try:
            return str(ip_address(forwarded_ip.strip()))
        except ValueError:
            pass
    return peer


def check_login(db: sqlite3.Connection, source: str, username: str, password: str) -> dict[str, Any] | None:
    # Serialize counting and authentication so a burst cannot pass the limit in parallel.
    db.execute("BEGIN IMMEDIATE")
    now = int(time.time())
    key = sha256_text(normalize_username(username))
    db.execute("DELETE FROM login_failures WHERE attempted_at <= ?", (now - 300,))
    total, same_account = db.execute(
        "SELECT COUNT(*), COALESCE(SUM(CASE WHEN account_key=? THEN 1 ELSE 0 END), 0) "
        "FROM login_failures WHERE source=?", (key, source)
    ).fetchone()
    if total >= 50 or same_account >= 10:
        raise LoginThrottled()
    user = authenticate(db, username, password)
    if user:
        db.execute("DELETE FROM login_failures WHERE source=? AND account_key=?", (source, key))
    else:
        db.execute("INSERT INTO login_failures VALUES(?, ?, ?)", (source, key, now))
    return user


def update_own_account(db: sqlite3.Connection, token: str, action: str, form: dict[str, str]) -> tuple[dict[str, Any], str]:
    db.execute("BEGIN IMMEDIATE")
    user = resolve_session(db, token)
    if not user:
        raise PermissionError("登录已失效")
    actor = user["id"]
    if action == "account_name":
        if user["must_change_password"]:
            raise PermissionError("请先设置个人密码")
        label = validated_display_name(form.get("display_name"), user["username"])
        if user["display_name"] != label:
            db.execute("UPDATE users SET display_name=? WHERE id=?", (label, actor))
            audit(db, None, "user", actor, "display_name_changed", actor, user["username"])
        return user, ""

    if action != "account_password":
        raise ValueError("未知账号操作")
    encoded = db.execute("SELECT password_hash FROM users WHERE id=?", (actor,)).fetchone()[0]
    if not user["must_change_password"] and not verify_password(form.get("current_password", ""), encoded):
        raise ValueError("当前密码不正确")
    password = form.get("new_password", "")
    if password != form.get("confirm_password", ""):
        raise ValueError("两次输入的新密码不一致")
    if verify_password(password, encoded):
        raise ValueError("新密码需要和当前密码不同")
    db.execute("UPDATE users SET password_hash=?, must_change_password=0 WHERE id=?", (hash_password(password), actor))
    revoke_user_sessions(db, actor)
    new_token, _ = create_session(db, actor)
    audit(db, None, "user", actor, "password_changed", actor, user["username"])
    return user, new_token


def reset_password(db: sqlite3.Connection, username: str) -> tuple[str, str]:
    db.execute("BEGIN IMMEDIATE")
    user = get_user_by_username(db, username)
    if not user or user["status"] != ACTIVE:
        raise ValueError("请选择已启用的账号")
    temporary = secrets.token_urlsafe(18)
    db.execute("UPDATE users SET password_hash=?, must_change_password=1 WHERE id=?", (hash_password(temporary), user["id"]))
    revoke_user_sessions(db, user["id"])
    audit(db, None, "user", user["id"], "password_reset", "cli", user["username"])
    return user["username"], temporary

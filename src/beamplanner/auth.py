from __future__ import annotations

import base64
import hashlib
import hmac
import re
import secrets
import sqlite3
import unicodedata
from datetime import timedelta
from typing import Any, Mapping

from .utils import iso, sha256_text, utcnow, utcnow_iso

PASSWORD_SCHEME = "scrypt"
SCRYPT_N = 2**14
SCRYPT_R = 8
SCRYPT_P = 1
SCRYPT_DKLEN = 32
SESSION_TTL_SECONDS = 12 * 3600
USER_COLUMNS = "id, username, display_name, role, status, created_at, last_login_at, must_change_password, awaiting_assignment"
USERNAME_PATTERN = re.compile(r"^[^\s]{1,32}$")


def normalize_username(value: str) -> str:
    return (value or "").strip().lower()


def username_key(value: str) -> str:
    """Caseless compatibility key shared by lookup, registration and throttling."""
    normalized = unicodedata.normalize("NFKC", value or "").strip()
    return unicodedata.normalize("NFKC", normalized.casefold()).strip()


def validate_username(value: str) -> str:
    # Preserve the readable lowercase spelling (e.g. straße) as the login name.
    name = normalize_username(unicodedata.normalize("NFKC", value or ""))
    if not USERNAME_PATTERN.fullmatch(name):
        raise ValueError("用户名需为 1 至 32 个非空白字符")
    if not all(char.isalnum() or char in "_-" for char in name):
        raise ValueError("用户名只允许字母、数字、下划线、连字符")
    return name


def validate_password(value: str) -> str:
    if len(value or "") < 6:
        raise ValueError("密码至少 6 个字符")
    return value


def validated_display_name(value: str | None, username: str) -> str:
    label = (value or "").strip() or username
    if len(label) > 60 or not label.isprintable():
        raise ValueError("显示名最多 60 个字符，不能包含换行或控制字符")
    return label


def hash_password(password: str) -> str:
    validate_password(password)
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=SCRYPT_N,
        r=SCRYPT_R,
        p=SCRYPT_P,
        dklen=SCRYPT_DKLEN,
    )
    return "$".join(
        (
            PASSWORD_SCHEME,
            str(SCRYPT_N),
            str(SCRYPT_R),
            str(SCRYPT_P),
            base64.b64encode(salt).decode("ascii"),
            base64.b64encode(digest).decode("ascii"),
        )
    )


def verify_password(password: str, encoded: str) -> bool:
    try:
        scheme, n, r, p, salt_text, digest_text = (encoded or "").split("$", 5)
        if scheme != PASSWORD_SCHEME:
            return False
        salt = base64.b64decode(salt_text)
        expected = base64.b64decode(digest_text)
        actual = hashlib.scrypt(
            (password or "").encode("utf-8"),
            salt=salt,
            n=int(n),
            r=int(r),
            p=int(p),
            dklen=len(expected),
        )
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(actual, expected)


def is_platform_admin(user: Mapping[str, Any] | None) -> bool:
    return bool(user and user.get("role") == "admin")


def _public_user(row: sqlite3.Row | None) -> dict[str, Any] | None:
    return dict(row) if row else None


def get_user(connection: sqlite3.Connection, user_id: str) -> dict[str, Any] | None:
    row = connection.execute(
        f"SELECT {USER_COLUMNS} FROM users WHERE id = ?", (user_id,)
    ).fetchone()
    return _public_user(row)


def _find_login(connection: sqlite3.Connection, username: str, columns: str) -> sqlite3.Row | None:
    exact = connection.execute(
        f"SELECT {columns} FROM users WHERE username = ?",
        (normalize_username(username),),
    ).fetchone()
    if exact is not None:
        return exact
    # Older accounts can have distinct stored spellings of the same NFKC key.
    # A third spelling must never pick one of those users by row order.
    connection.create_function("beam_username_key", 1, username_key, deterministic=True)
    matches = connection.execute(
        f"SELECT {columns} FROM users WHERE beam_username_key(username) = ? LIMIT 2",
        (username_key(username),),
    ).fetchall()
    return matches[0] if len(matches) == 1 else None


def get_user_by_username(connection: sqlite3.Connection, username: str) -> dict[str, Any] | None:
    return _public_user(_find_login(connection, username, USER_COLUMNS))


def create_user(
    connection: sqlite3.Connection,
    username: str,
    password: str,
    *,
    display_name: str | None = None,
    role: str = "member",
    user_id: str | None = None,
    temporary_password: bool = False,
) -> dict[str, Any]:
    name = validate_username(username)
    label = validated_display_name(display_name, name)
    if role not in {"member", "admin"}:
        raise ValueError("无效的账号角色")
    password_hash = hash_password(password)
    user_id = user_id or f"usr-{secrets.token_hex(8)}"
    connection.create_function("beam_username_key", 1, username_key, deterministic=True)
    try:
        inserted = connection.execute(
            "INSERT INTO users(id, username, display_name, password_hash, role, status, created_at, must_change_password) "
            "SELECT ?, ?, ?, ?, ?, 'active', ?, ? "
            "WHERE NOT EXISTS (SELECT 1 FROM users WHERE username = ? OR beam_username_key(username) = ?)",
            (
                user_id,
                name,
                label,
                password_hash,
                role,
                utcnow_iso(),
                int(temporary_password),
                normalize_username(username),
                username_key(name),
            ),
        )
    except sqlite3.IntegrityError as exc:
        raise ValueError("用户名已存在") from exc
    if not inserted.rowcount:
        raise ValueError("用户名已存在")
    user = get_user(connection, user_id)
    if user is None:
        raise RuntimeError("用户创建失败")
    return user


def authenticate(
    connection: sqlite3.Connection, username: str, password: str
) -> dict[str, Any] | None:
    row = _find_login(connection, username, USER_COLUMNS + ", password_hash")
    if row is None or row["status"] != "active":
        return None
    if not verify_password(password, row["password_hash"]):
        return None
    now = utcnow_iso()
    # Status can change while scrypt is running. This write also holds the lock
    # until the caller has issued the session in the same transaction.
    updated = connection.execute(
        "UPDATE users SET last_login_at = ? WHERE id = ? AND status = 'active' AND password_hash = ?",
        (now, row["id"], row["password_hash"]),
    )
    return get_user(connection, row["id"]) if updated.rowcount else None


def set_user_status(connection: sqlite3.Connection, user_id: str, status: str) -> None:
    if status not in {"active", "disabled"}:
        raise ValueError("用户状态只能是 active 或 disabled")
    connection.execute("UPDATE users SET status = ? WHERE id = ?", (status, user_id))
    if status == "disabled":
        revoke_user_sessions(connection, user_id)


def create_session(
    connection: sqlite3.Connection, user_id: str, ttl_seconds: int = SESSION_TTL_SECONDS
) -> tuple[str, str]:
    token = secrets.token_urlsafe(32)
    expires_at = iso(utcnow() + timedelta(seconds=ttl_seconds))
    issued = connection.execute(
        "INSERT INTO sessions(token_hash, user_id, created_at, expires_at) "
        "SELECT ?, id, ?, ? FROM users WHERE id = ? AND status = 'active'",
        (sha256_text(token), utcnow_iso(), expires_at, user_id),
    )
    if not issued.rowcount:
        raise ValueError("账号无法登录")
    return token, expires_at


def resolve_session(connection: sqlite3.Connection, token: str) -> dict[str, Any] | None:
    if not token:
        return None
    row = connection.execute(
        f"SELECT u.{USER_COLUMNS.replace(', ', ', u.')} "
        "FROM sessions s JOIN users u ON u.id = s.user_id "
        "WHERE s.token_hash = ? AND s.revoked_at IS NULL "
        "AND s.expires_at > ? AND u.status = 'active'",
        (sha256_text(token), utcnow_iso()),
    ).fetchone()
    return _public_user(row)


def revoke_session(connection: sqlite3.Connection, token: str) -> None:
    connection.execute(
        "UPDATE sessions SET revoked_at = ? WHERE token_hash = ? AND revoked_at IS NULL",
        (utcnow_iso(), sha256_text(token)),
    )


def revoke_user_sessions(connection: sqlite3.Connection, user_id: str) -> None:
    connection.execute(
        "UPDATE sessions SET revoked_at = ? WHERE user_id = ? AND revoked_at IS NULL",
        (utcnow_iso(), user_id),
    )

from __future__ import annotations

import shutil
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import tests.support  # noqa: F401

from beamplanner_status import DISABLED
from beamplanner.auth import (
    authenticate,
    create_session,
    create_user,
    get_user_by_username,
    hash_password,
    normalize_username,
    resolve_session,
    revoke_session,
    revoke_user_sessions,
    set_user_status,
    validate_login_username,
    validate_password,
    validate_username,
    verify_password,
)
from beamplanner.storage import init_db, session


class AuthTests(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = Path(tempfile.mkdtemp(prefix="beamplanner-auth-"))
        self.db_path = self.directory / "auth.db"
        init_db(self.db_path)

    def tearDown(self) -> None:
        shutil.rmtree(self.directory, ignore_errors=True)

    def test_password_hash_roundtrip(self) -> None:
        encoded = hash_password("secret123")
        self.assertTrue(encoded.startswith("scrypt$"))
        self.assertTrue(verify_password("secret123", encoded))
        self.assertFalse(verify_password("secret124", encoded))
        self.assertFalse(verify_password("secret123", "broken"))

    def test_password_minimum_length(self) -> None:
        self.assertEqual(validate_password("123456"), "123456")
        with self.assertRaises(ValueError):
            validate_password("12345")

    def test_username_normalization_and_validation(self) -> None:
        self.assertEqual(normalize_username("  Alice  "), "alice")
        self.assertEqual(validate_username("a"), "a")
        self.assertEqual(validate_username("Observer-01"), "observer-01")
        with self.assertRaises(ValueError):
            validate_username("   ")
        with self.assertRaises(ValueError):
            validate_username("a" * 33)
        with self.assertRaises(ValueError):
            validate_username("bad name")
        for name in ("观测员-01", "ＡＢＣ", "straße", "bad!"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                validate_username(name)

    def test_login_username_validation_rejects_anything_outside_ascii_letters_digits_dash_underscore(self) -> None:
        self.assertEqual(validate_login_username("Observer-01"), "Observer-01")
        self.assertEqual(validate_login_username("a" * 32), "a" * 32)
        for name in ("观测员", "ａｂ", "straße", "bad!", "a b", " admin ", "admin\t", "", "a" * 33):
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, "英文字母"):
                validate_login_username(name)

    def test_registration_accepts_32_character_boundary(self) -> None:
        self.assertEqual(validate_username("c" * 32), "c" * 32)
        with session(self.db_path) as connection:
            self.assertEqual(create_user(connection, "d" * 32, "secret123")["username"], "d" * 32)

    def test_legacy_non_ascii_account_case_variants_at_auth_layer(self) -> None:
        with session(self.db_path) as connection:
            legacy = create_user(connection, "legacy", "legacy123")
            connection.execute("UPDATE users SET username='ａｂ' WHERE id=?", (legacy["id"],))
            self.assertEqual(authenticate(connection, "ａｂ", "legacy123")["id"], legacy["id"])
            self.assertEqual(authenticate(connection, "ＡＢ", "legacy123")["id"], legacy["id"])
            self.assertIsNone(authenticate(connection, "AB", "legacy123"))
            self.assertIsNone(get_user_by_username(connection, "ab"))

    def test_create_user_rejects_duplicate_case_insensitive(self) -> None:
        with session(self.db_path) as connection:
            created = create_user(connection, "Alice", "secret123", display_name="A")
            self.assertEqual(created["username"], "alice")
            with self.assertRaises(ValueError):
                create_user(connection, "alice", "secret123")

    def test_login_names_are_unique_while_display_names_are_optional_and_shareable(self) -> None:
        with session(self.db_path) as connection:
            first = create_user(connection, "ADA", "secret123", display_name=" 张敏 ")
            second = create_user(connection, "lin", "secret123", display_name="张敏")
            self.assertEqual(first["display_name"], second["display_name"])
            self.assertNotEqual(first["id"], second["id"])
            self.assertIsNone(authenticate(connection, "张敏", "secret123"))
            self.assertEqual(authenticate(connection, " Ada ", "secret123")["id"], first["id"])
            self.assertEqual(create_user(connection, "WANG", "secret123", display_name=" ")["display_name"], "wang")
            self.assertEqual(create_user(connection, "long", "secret123", display_name="观" * 60)["display_name"], "观" * 60)
            for name in ("观" * 61, "含\n换行"):
                with self.subTest(name=name), self.assertRaises(ValueError):
                    create_user(connection, "invalid", "secret123", display_name=name)
            connection.execute("UPDATE users SET display_name=? WHERE id=?", ("旧" * 65, first["id"]))
            self.assertEqual(authenticate(connection, "ADA", "secret123")["display_name"], "旧" * 65)

    def test_concurrent_disable_during_password_check_prevents_session_issue(self) -> None:
        with session(self.db_path) as connection:
            user = create_user(connection, "alice", "secret123")

        def disable_while_verifying(password, encoded):
            with session(self.db_path) as other:
                set_user_status(other, user["id"], DISABLED)
            return verify_password(password, encoded)

        with session(self.db_path) as connection:
            with patch("beamplanner.auth.verify_password", side_effect=disable_while_verifying):
                self.assertIsNone(authenticate(connection, "alice", "secret123"))
            with self.assertRaises(ValueError):
                create_session(connection, user["id"])
            self.assertIsNone(get_user_by_username(connection, "alice")["last_login_at"])
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM sessions").fetchone()[0], 0)

    def test_registration_rejects_non_ascii_and_fullwidth(self) -> None:
        with session(self.db_path) as connection:
            for name in ("观测员", "林工－０１", "ＡＢＣ", "straße"):
                with self.subTest(name=name), self.assertRaisesRegex(ValueError, "英文字母"):
                    create_user(connection, name, "secret123")
            created = create_user(connection, "Lin-Gong-01", "secret123")
            self.assertEqual(created["username"], "lin-gong-01")
            with self.assertRaisesRegex(ValueError, "已存在"):
                create_user(connection, "lin-gong-01", "different123")

    def test_authenticate_success_and_failure(self) -> None:
        with session(self.db_path) as connection:
            create_user(connection, "alice", "secret123")

        with session(self.db_path) as connection:
            user = authenticate(connection, "ALICE", "secret123")
            self.assertIsNotNone(user)
            self.assertIsNone(authenticate(connection, "alice", "wrong"))
            self.assertIsNone(authenticate(connection, "missing", "secret123"))

        with session(self.db_path) as connection:
            stored = get_user_by_username(connection, "alice")
            self.assertIsNotNone(stored)
            self.assertNotIn("password_hash", stored)

    def test_session_resolve_and_revoke(self) -> None:
        with session(self.db_path) as connection:
            user = create_user(connection, "alice", "secret123")
            token, _ = create_session(connection, user["id"])

        with session(self.db_path) as connection:
            self.assertEqual(resolve_session(connection, token)["id"], user["id"])
            revoke_session(connection, token)

        with session(self.db_path) as connection:
            self.assertIsNone(resolve_session(connection, token))

    def test_session_expiry(self) -> None:
        with session(self.db_path) as connection:
            user = create_user(connection, "alice", "secret123")
            token, _ = create_session(connection, user["id"], ttl_seconds=-1)

        with session(self.db_path) as connection:
            self.assertIsNone(resolve_session(connection, token))

    def test_migration_retains_existing_credentials_session_and_membership(self) -> None:
        old = self.directory / "before-account-settings.db"
        with sqlite3.connect(old) as db:
            db.execute("""CREATE TABLE users (id TEXT PRIMARY KEY, username TEXT UNIQUE NOT NULL,
                       display_name TEXT NOT NULL, password_hash TEXT NOT NULL, role TEXT NOT NULL,
                       status TEXT NOT NULL, created_at TEXT NOT NULL, last_login_at TEXT)""")
            db.execute("INSERT INTO users VALUES(?,?,?,?,?,?,?,NULL)",
                       ("old-id", "老用户", "原显示名", hash_password("existing-pass"), "member", "active", "2025-01-01"))
            db.execute("CREATE TABLE workspaces (id TEXT PRIMARY KEY, name TEXT NOT NULL, simulation INTEGER, created_at TEXT)")
            db.execute("INSERT INTO workspaces VALUES('old-site','老站',1,'2025-01-01')")
            db.execute("CREATE TABLE workspace_members (workspace_id TEXT, user_id TEXT, role TEXT, PRIMARY KEY(workspace_id,user_id))")
            db.execute("INSERT INTO workspace_members VALUES('old-site','old-id','researcher')")
            db.execute("""CREATE TABLE sessions(token_hash TEXT PRIMARY KEY, user_id TEXT NOT NULL,
                       created_at TEXT NOT NULL, expires_at TEXT NOT NULL, revoked_at TEXT)""")
            token, _ = create_session(db, "old-id")
        init_db(old)
        init_db(old)
        with session(old) as db:
            user = resolve_session(db, token)
            self.assertEqual((user["username"], user["display_name"], user["must_change_password"], user["awaiting_assignment"]),
                             ("老用户", "原显示名", 0, 0))
            self.assertEqual(authenticate(db, "老用户", "existing-pass")["id"], "old-id")
            self.assertEqual(tuple(db.execute("SELECT workspace_id,user_id,role FROM workspace_members").fetchone()),
                             ("old-site", "old-id", "researcher"))

    def test_disable_user_revokes_sessions(self) -> None:
        with session(self.db_path) as connection:
            user = create_user(connection, "alice", "secret123")
            token, _ = create_session(connection, user["id"])
            revoke_user_sessions(connection, user["id"])
            set_user_status(connection, user["id"], DISABLED)

        with session(self.db_path) as connection:
            self.assertIsNone(resolve_session(connection, token))
            self.assertIsNone(authenticate(connection, "alice", "secret123"))


if __name__ == "__main__":
    unittest.main()

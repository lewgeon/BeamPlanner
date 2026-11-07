from __future__ import annotations

import shutil
import tempfile
import unittest
from pathlib import Path

import tests.support  # noqa: F401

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
        self.assertEqual(validate_username("观测员-01"), "观测员-01")
        with self.assertRaises(ValueError):
            validate_username("   ")
        with self.assertRaises(ValueError):
            validate_username("a" * 33)
        with self.assertRaises(ValueError):
            validate_username("bad name")

    def test_create_user_rejects_duplicate_case_insensitive(self) -> None:
        with session(self.db_path) as connection:
            created = create_user(connection, "Alice", "secret123", display_name="A")
            self.assertEqual(created["username"], "alice")
            with self.assertRaises(ValueError):
                create_user(connection, "alice", "secret123")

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

    def test_disable_user_revokes_sessions(self) -> None:
        with session(self.db_path) as connection:
            user = create_user(connection, "alice", "secret123")
            token, _ = create_session(connection, user["id"])
            revoke_user_sessions(connection, user["id"])
            set_user_status(connection, user["id"], "disabled")

        with session(self.db_path) as connection:
            self.assertIsNone(resolve_session(connection, token))
            self.assertIsNone(authenticate(connection, "alice", "secret123"))


if __name__ == "__main__":
    unittest.main()
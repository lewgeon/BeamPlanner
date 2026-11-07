from __future__ import annotations

import shutil
import tempfile
import unittest
from pathlib import Path

import tests.support  # noqa: F401

from app.admin import (
    create_user_as_admin,
    create_workspace_as_admin,
    overview,
    require_admin,
    set_user_status_as_admin,
)
from beamplanner.auth import create_session, create_user, resolve_session
from beamplanner.storage import init_db, list_platform_audit, list_workspaces, session


class AdminServiceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = Path(tempfile.mkdtemp(prefix="beamplanner-admin-"))
        self.db_path = self.directory / "admin.db"
        init_db(self.db_path)
        with session(self.db_path) as connection:
            self.admin = create_user(connection, "admin", "admin123", role="admin")
            self.member = create_user(connection, "member", "member123", role="member")

    def tearDown(self) -> None:
        shutil.rmtree(self.directory, ignore_errors=True)

    def test_member_cannot_use_admin_operations(self) -> None:
        with session(self.db_path) as connection:
            with self.assertRaises(PermissionError):
                require_admin(connection, self.member["id"])
            with self.assertRaises(PermissionError):
                overview(connection, self.member["id"])

    def test_admin_creates_user_and_audits(self) -> None:
        with session(self.db_path) as connection:
            created = create_user_as_admin(
                connection, self.admin["id"], "observer", "observer123", display_name="观测员"
            )
            self.assertEqual(created["role"], "member")
            audit = list_platform_audit(connection)
            self.assertTrue(any(item["action"] == "user_created" for item in audit))

    def test_admin_rejects_invalid_role(self) -> None:
        with session(self.db_path) as connection:
            with self.assertRaises(ValueError):
                create_user_as_admin(connection, self.admin["id"], "x1", "secret123", role="root")

    def test_disable_user_revokes_session_and_self_disable_blocked(self) -> None:
        with session(self.db_path) as connection:
            token, _ = create_session(connection, self.member["id"])

        with session(self.db_path) as connection:
            set_user_status_as_admin(connection, self.admin["id"], self.member["id"], "disabled")
            self.assertIsNone(resolve_session(connection, token))

        with session(self.db_path) as connection:
            with self.assertRaises(ValueError):
                set_user_status_as_admin(connection, self.admin["id"], self.admin["id"], "disabled")

    def test_create_workspace_assigns_existing_owner(self) -> None:
        with session(self.db_path) as connection:
            workspace = create_workspace_as_admin(
                connection, self.admin["id"], "测试观测站", "member"
            )
        with session(self.db_path) as connection:
            memberships = list_workspaces(connection, self.member["id"])
            self.assertEqual(len(memberships), 1)
            self.assertEqual(memberships[0]["id"], workspace["id"])
            self.assertEqual(memberships[0]["role"], "owner")

    def test_owner_must_exist_and_cannot_be_admin(self) -> None:
        with session(self.db_path) as connection:
            with self.assertRaises(ValueError):
                create_workspace_as_admin(connection, self.admin["id"], "站 A", "missing")
            with self.assertRaises(ValueError):
                create_workspace_as_admin(connection, self.admin["id"], "站 B", "admin")

    def test_admin_is_not_member_of_created_workspace(self) -> None:
        with session(self.db_path) as connection:
            create_workspace_as_admin(connection, self.admin["id"], "测试站", "member")
            self.assertEqual(list_workspaces(connection, self.admin["id"]), [])


if __name__ == "__main__":
    unittest.main()
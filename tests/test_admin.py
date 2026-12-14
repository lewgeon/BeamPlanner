from __future__ import annotations

import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from tests.support import write_config

from app.admin import (
    add_member_as_admin,
    change_member_role_as_admin,
    create_user_as_admin,
    create_workspace_as_admin,
    overview,
    require_admin,
    remove_member_as_admin,
    set_user_status_as_admin,
)
from beamplanner_status import ACTIVE, DISABLED
from beamplanner.auth import create_session, create_user, get_user_by_username, resolve_session, set_user_status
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
                overview(connection, self.member["id"], view="users")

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
            set_user_status_as_admin(connection, self.admin["id"], self.member["id"], DISABLED)
            self.assertIsNone(resolve_session(connection, token))

        with session(self.db_path) as connection:
            with self.assertRaises(ValueError):
                set_user_status_as_admin(connection, self.admin["id"], self.admin["id"], DISABLED)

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

    def test_web_admin_cannot_create_or_change_platform_admins(self) -> None:
        with session(self.db_path) as connection:
            peer = create_user(connection, "peer", "secret123", role="admin")
            with self.assertRaises(ValueError):
                create_user_as_admin(connection, self.admin["id"], "elevated", "secret123", role="admin")
            self.assertIsNone(get_user_by_username(connection, "elevated"))
            for target in (self.admin, peer):
                for status in (ACTIVE, DISABLED):
                    with self.subTest(target=target["username"], status=status), self.assertRaises(ValueError):
                        set_user_status_as_admin(connection, self.admin["id"], target["id"], status)
            set_user_status(connection, peer["id"], DISABLED)
            with self.assertRaises(ValueError):
                set_user_status_as_admin(connection, self.admin["id"], peer["id"], ACTIVE)
            with self.assertRaises(PermissionError):
                create_user_as_admin(connection, peer["id"], "intruder", "secret123")
            with self.assertRaises(PermissionError):
                overview(connection, peer["id"], view="users")
            pending = create_user(connection, "newadmin", "temporary123", role="admin", temporary_password=True)
            with self.assertRaises(PermissionError):
                set_user_status_as_admin(connection, pending["id"], self.member["id"], DISABLED)
            self.assertEqual(list_platform_audit(connection), [])

    def test_member_disable_retries_are_idempotent_and_old_sessions_stay_revoked(self) -> None:
        with session(self.db_path) as connection:
            first, _ = create_session(connection, self.member["id"])
            second, _ = create_session(connection, self.member["id"])
            admin_token, _ = create_session(connection, self.admin["id"])
            for status in (DISABLED, DISABLED, ACTIVE, ACTIVE):
                set_user_status_as_admin(connection, self.admin["id"], self.member["id"], status)
            self.assertIsNone(resolve_session(connection, first))
            self.assertIsNone(resolve_session(connection, second))
            self.assertIsNotNone(resolve_session(connection, admin_token))
            issued, _ = create_session(connection, self.member["id"])
            self.assertIsNotNone(resolve_session(connection, issued))
            self.assertEqual([a["action"] for a in list_platform_audit(connection)], ["user_active", "user_disabled"])

    def test_only_active_business_accounts_can_receive_workspace_roles(self) -> None:
        with session(self.db_path) as connection:
            actor = self.admin["id"]
            create_user(connection, "peer", "secret123", role="admin")
            disabled = create_user(connection, "off", "secret123")
            set_user_status(connection, disabled["id"], DISABLED)
            workspace = create_workspace_as_admin(connection, actor, "测试站", "member")
            for username in ("admin", "peer", "off", "missing"):
                with self.subTest(username=username):
                    with self.assertRaises(ValueError):
                        create_workspace_as_admin(connection, actor, "另一个站", username)
                    for role in ("member", "owner"):
                        with self.assertRaises(ValueError):
                            add_member_as_admin(connection, actor, workspace["id"], username, role)
            with self.assertRaises(ValueError):
                add_member_as_admin(connection, actor, workspace["id"], "member")
            add_member_as_admin(connection, actor, workspace["id"], "member", "owner")
            new = create_user(connection, "visitor", "secret123", display_name="张敏")
            for _ in range(2):
                add_member_as_admin(connection, actor, workspace["id"], "VISITOR")
            data = overview(connection, actor, view="workspaces")
            self.assertEqual(len(data["workspaces"]), 1)
            actual = data["workspaces"][0]
            self.assertEqual(actual["member_count"], 2)
            self.assertEqual([(m["id"], m["role"]) for m in actual["members"]],
                             [(self.member["id"], "owner"), (new["id"], "member")])
            audit = overview(connection, actor, view="audit")["audit"]
            self.assertEqual([a["action"] for a in audit], ["member_added", "workspace_created"])
            self.assertTrue(all(a["actor_username"] == "admin" for a in audit))

    def test_failed_status_audit_restores_sessions_and_account(self) -> None:
        with session(self.db_path) as connection:
            token, _ = create_session(connection, self.member["id"])
            connection.execute("CREATE TEMP TRIGGER reject_audit BEFORE INSERT ON audit_log "
                               "BEGIN SELECT RAISE(ABORT, 'audit failed'); END")
            with self.assertRaises(sqlite3.IntegrityError):
                set_user_status_as_admin(connection, self.admin["id"], self.member["id"], DISABLED)
            self.assertEqual(resolve_session(connection, token)["status"], ACTIVE)

    def test_reassign_roles_and_remove_without_stranding_an_active_owner(self) -> None:
        with session(self.db_path) as connection:
            actor = self.admin["id"]
            ws = create_workspace_as_admin(connection, actor, "站 A", "member")["id"]
            new = create_user(connection, "replacement", "secret123")
            add_member_as_admin(connection, actor, ws, "replacement")
            with self.assertRaisesRegex(ValueError, "先指定"):
                remove_member_as_admin(connection, actor, ws, "member")
            with self.assertRaisesRegex(ValueError, "先指定"):
                change_member_role_as_admin(connection, actor, ws, "member", "member")
            for _ in range(2):
                change_member_role_as_admin(connection, actor, ws, "replacement", "owner")
            for _ in range(2):
                change_member_role_as_admin(connection, actor, ws, "member", "member")
            for _ in range(2):
                remove_member_as_admin(connection, actor, ws, "member")
            self.assertEqual(list_workspaces(connection, self.member["id"]), [])
            self.assertEqual(get_user_by_username(connection, "member")["awaiting_assignment"], 1)
            self.assertEqual(list_workspaces(connection, new["id"])[0]["role"], "owner")
            audit = [a["action"] for a in list_platform_audit(connection)]
            self.assertEqual(audit.count("member_role_changed"), 2)
            self.assertEqual(audit.count("member_removed"), 1)

    def test_offboard_owner_immediately_then_promote_successor(self) -> None:
        with session(self.db_path) as connection:
            actor = self.admin["id"]
            ws = create_workspace_as_admin(connection, actor, "站 A", "member")["id"]
            successor = create_user(connection, "successor", "secret123")
            add_member_as_admin(connection, actor, ws, "successor")
            token, _ = create_session(connection, self.member["id"])
            set_user_status_as_admin(connection, actor, self.member["id"], DISABLED)
            self.assertIsNone(resolve_session(connection, token))
            with self.assertRaises(ValueError):
                change_member_role_as_admin(connection, actor, ws, "member", "owner")
            change_member_role_as_admin(connection, actor, ws, "successor", "owner")
            with self.assertRaises(ValueError):
                remove_member_as_admin(connection, actor, ws, "successor")
            remove_member_as_admin(connection, actor, ws, "member")
            self.assertEqual(list_workspaces(connection, successor["id"])[0]["role"], "owner")

    def test_concurrent_demotions_leave_one_effective_owner(self) -> None:
        actor = self.admin["id"]
        with session(self.db_path) as connection:
            workspace = create_workspace_as_admin(connection, actor, "交接站", "member")["id"]
            create_user(connection, "alternate", "secret123")
            add_member_as_admin(connection, actor, workspace, "alternate", "owner")
        start = threading.Barrier(2, timeout=5)

        def demote(username):
            with session(self.db_path) as connection:
                start.wait()
                try:
                    change_member_role_as_admin(connection, actor, workspace, username, "member")
                except ValueError as error:
                    self.assertIn("先指定", str(error))
                    return False
                return True

        with ThreadPoolExecutor(max_workers=2) as workers:
            self.assertCountEqual(workers.map(demote, ("member", "alternate")), [True, False])
        with session(self.db_path) as connection:
            members = overview(connection, actor, view="workspaces")["workspaces"][0]["members"]
            self.assertCountEqual([m["role"] for m in members], ["owner", "member"])

    def test_local_cli_preserves_an_active_admin_and_can_recover_peer(self) -> None:
        def cli(name, *args):
            result = subprocess.run(
                [sys.executable, str(Path(__file__).resolve().parents[1] / "scripts/create_admin.py"),
                 "--env-file", str(write_config(Path(self.db_path).with_suffix(".env"), BEAM_DB_PATH=self.db_path)), "--username", name, *args], capture_output=True,
            )
            return result.returncode

        self.assertEqual(cli("admin", "--set-status", DISABLED), 1)
        self.assertEqual(cli("member", "--set-status", DISABLED), 1)
        self.assertEqual(cli("backup", "--password", "secret123"), 0)
        with session(self.db_path) as connection:
            token, _ = create_session(connection, self.admin["id"])
        self.assertEqual(cli("admin", "--set-status", DISABLED), 0)
        self.assertEqual(cli("admin", "--set-status", DISABLED), 0)
        self.assertEqual(cli("backup", "--set-status", DISABLED), 1)
        self.assertEqual(cli("admin", "--set-status", ACTIVE), 0)
        with session(self.db_path) as connection:
            self.assertIsNone(resolve_session(connection, token))
            self.assertEqual(get_user_by_username(connection, "admin")["status"], ACTIVE)
            self.assertEqual(get_user_by_username(connection, "member")["status"], ACTIVE)
            self.assertEqual([(a["actor"], a["action"]) for a in list_platform_audit(connection)],
                             [("cli", "user_active"), ("cli", "user_disabled"), ("cli", "user_created")])


if __name__ == "__main__":
    unittest.main()

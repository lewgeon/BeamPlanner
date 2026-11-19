from __future__ import annotations

import unittest
from urllib.parse import unquote

from app.ui.pages.admin import render_admin_page
from tests.test_ui_workbench import _Doc
from beamplanner_status import ACTIVE, DISABLED


def account(name, *, role="member", status=ACTIVE):
    return dict(id=f"id-{name}", username=name, role=role, status=status,
                display_name="值班员", last_login_at=None)


def membership(user, role):
    return {**user, "role": role, "platform_role": user["role"]}


def forms(doc, action):
    return [node for node in doc.tags("form") if node.attrs.get("action") == "/actions/" + action]


class AdminViewTests(unittest.TestCase):
    def setUp(self):
        self.admin = account("ops", role="admin")
        self.owner = account("lead")
        self.peer = account("duty")
        self.inactive = account("former", status=DISABLED)
        self.workspace = dict(id="west", name="西站", created_at="", members=[
            membership(self.owner, "owner"), membership(self.inactive, "member")
        ])
        self.ctx = dict(users=[self.admin, self.owner, self.peer, self.inactive], user=self.admin,
                        workspaces=[self.workspace], audit=[], csrf="token")

    def render(self, view="users", **extra):
        return _Doc(render_admin_page({**self.ctx, "view": view, **extra}))

    def test_status_targets_and_confirmed_loss_of_owner(self):
        doc = self.render()
        actions = forms(doc, "admin_user_status")
        targets = {
            node.attrs["value"] for form in actions for node in form.walk()
            if node.attrs.get("name") == "user_id"
        }
        self.assertEqual(targets, {self.owner["id"], self.peer["id"], self.inactive["id"]})
        self.assertIn("西站", doc.by_class("admin-confirm")[0].deep_text())
        filtered = self.render(status_filter=DISABLED)
        self.assertEqual(len(forms(filtered, "admin_user_status")), 1)
        row = filtered.tags("tbody")[0].deep_text()
        self.assertIn("former", row)
        self.assertNotIn("lead", row)

    def test_disable_confirmation_lists_only_workspaces_losing_their_last_owner(self):
        self.ctx["workspaces"].extend((
            dict(self.workspace, id="south", name="中国复眼 <南站>"),
            dict(self.workspace, id="joint", name="联合站",
                 members=[membership(person, "owner") for person in (self.owner, self.peer)]),
        ))
        doc = self.render(status_filter=ACTIVE)
        trigger = next(a for a in doc.tags("a") if a.attrs.get("aria-label") == "禁用 值班员（lead）")
        confirm = doc.by_id(unquote(trigger.attrs["href"][1:]))[0]
        self.assertNotIn(confirm, doc.tags("table")[0].walk())
        self.assertEqual([n.deep_text() for n in confirm.walk() if n.tag == "li"], ["西站", "中国复眼 <南站>"])
        cancel = next(n for n in confirm.walk() if "data-confirm-cancel" in n.attrs)
        self.assertEqual(doc.by_id(unquote(cancel.attrs["href"][1:])), [trigger])
        fields = {n.attrs.get("name"): n.attrs.get("value") for n in confirm.walk() if n.tag == "input"}
        self.assertRegex(fields.pop("owner_impact"), r"^[0-9a-f]{64}$")
        self.assertEqual(fields, {"csrf": "token", "user_id": self.owner["id"], "status": DISABLED,
                                  "status_filter": ACTIVE})
        self.assertFalse(any(n.tag == "ul" for n in doc.by_id("confirm-disable-id-duty")[0].walk()))

    def test_admin_timestamps_are_beijing_time_and_preserve_the_underlying_instant(self):
        self.owner["last_login_at"] = "2026-12-31T17:30:45Z"
        self.workspace["created_at"] = "2026-12-31T12:30:45-05:00"
        self.ctx["audit"].append(dict(created_at="2026-12-31T17:30:45", actor="cli", action="password_reset",
                                      entity_id=self.owner["id"]))
        for view in ("users", "workspaces", "audit"):
            with self.subTest(view=view):
                doc = self.render(view)
                self.assertNotIn("北京时间", doc.raw)
                instant, = doc.tags("time")
                self.assertEqual((instant.text(), instant.attrs["datetime"]),
                                 ("2027-01-01 01:30", "2026-12-31T17:30:45+00:00"))
        self.assertIn("尚未登录", self.render().text())

    def test_only_the_requested_workspace_reopens_after_save(self):
        self.ctx["workspaces"].append(dict(self.workspace, id="north", name="北站"))
        spaces = self.render("workspaces", expanded_workspace="north").by_class("admin-workspace")
        self.assertEqual(["open" in workspace.attrs for workspace in spaces], [False, True])

    def test_membership_controls_follow_role_and_account_status(self):
        doc = self.render("workspaces")
        invite = forms(doc, "admin_add_member")[0]
        select = next(node for node in invite.walk() if node.attrs.get("name") == "username")
        self.assertEqual([node.attrs["value"] for node in select.children], ["", "duty"])
        self.assertFalse(forms(doc, "admin_change_member"))
        self.assertEqual(len(forms(doc, "admin_remove_member")), 1)
        self.workspace["members"].append(membership(self.peer, "owner"))
        doc = self.render("workspaces")
        self.assertEqual(len(forms(doc, "admin_change_member")), 2)
        self.assertEqual(len(forms(doc, "admin_remove_member")), 3)
        self.assertFalse(forms(doc, "admin_add_member"))
        self.workspace["members"] = [membership(self.admin, "owner"), membership(self.inactive, "owner")]
        doc = self.render("workspaces")
        self.assertIn("待指定负责人", doc.by_class("admin-workspace")[0].deep_text())
        self.assertFalse(forms(doc, "admin_change_member"))

    def test_failed_creation_keeps_public_draft_and_opens_form(self):
        doc = self.render(action="admin_create_user", draft={
            "username": "duty", "display_name": "<值班员>", "password": "private-value",
        })
        self.assertIn("open", doc.by_class("admin-compose")[0].attrs)
        fields = {node.attrs.get("name"): node.attrs.get("value") for node in forms(doc, "admin_create_user")[0].walk()}
        self.assertEqual(fields["username"], "duty")
        self.assertEqual(fields["display_name"], "<值班员>")
        self.assertIsNone(fields["password"])
        self.assertNotIn("private-value", doc.raw)

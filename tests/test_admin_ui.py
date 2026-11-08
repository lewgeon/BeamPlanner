from __future__ import annotations

import unittest

from app.ui.pages.admin import render_admin_page
from tests.test_ui_workbench import _Doc


def account(name, *, role="member", status="active"):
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
        self.inactive = account("former", status="disabled")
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
        filtered = self.render(status_filter="disabled")
        self.assertEqual(len(forms(filtered, "admin_user_status")), 1)
        row = filtered.tags("tbody")[0].deep_text()
        self.assertIn("former", row)
        self.assertNotIn("lead", row)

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

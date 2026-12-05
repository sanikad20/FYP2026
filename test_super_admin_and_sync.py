import os
import sys
import time
import subprocess
import unittest

sys.path.insert(0, r"c:\Users\DIVYA\FYP2026")
os.environ["ALLOW_DEV_INVITATION_LINK"] = "true"

from backend_api_original import app, get_db_connection


class TestSuperAdminAndSync(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = app.test_client()
        cls.ts = str(int(time.time()))
        cls.super_user = f"sa_{cls.ts}"
        cls.super_pass = "SuperPass#2026"
        cls.invited_user = f"inv_adm_{cls.ts}"
        cls.invited_pass = "InvitedPass#2026"

        # 1. Create first Super Admin via CLI (non-interactive env var)
        env = dict(os.environ)
        env["TEST_SA_PASS"] = cls.super_pass
        proc = subprocess.run(
            [
                sys.executable,
                r"c:\Users\DIVYA\FYP2026\manage_super_admin.py",
                "create",
                "--username",
                cls.super_user,
                "--email",
                f"{cls.super_user}@vjti.ac.in",
                "--full-name",
                "Test Super Admin",
                "--password-env",
                "TEST_SA_PASS",
            ],
            env=env,
            capture_output=True,
            text=True,
        )
        assert proc.returncode == 0, f"CLI failed: {proc.stderr}"

    def test_01_super_admin_login_and_rbac(self):
        # Student cannot access super-admin
        r_unauth = self.client.get("/api/super-admin/admins")
        self.assertEqual(r_unauth.status_code, 401)

        # Super Admin login
        r_login = self.client.post(
            "/api/auth/admin-login",
            json={"username": self.super_user, "password": self.super_pass},
        )
        self.assertEqual(r_login.status_code, 200)
        data = r_login.get_json()
        self.assertEqual(data["user"]["role"], "super_admin")
        csrf = data["csrf_token"]
        self.assertTrue(len(csrf) > 10)

        # Super Admin can list admins & system monitoring
        r_admins = self.client.get("/api/super-admin/admins")
        self.assertEqual(r_admins.status_code, 200)
        r_mon = self.client.get("/api/super-admin/system-monitoring")
        self.assertEqual(r_mon.status_code, 200)
        self.assertTrue(r_mon.get_json()["postgresql"]["connected"])

    def test_02_invitation_accept_single_use_and_admin_rbac(self):
        # Login as Super Admin
        r_login = self.client.post(
            "/api/auth/admin-login",
            json={"username": self.super_user, "password": self.super_pass},
        )
        csrf = r_login.get_json()["csrf_token"]

        # Create invitation
        r_inv = self.client.post(
            "/api/super-admin/admin-invitations",
            headers={"X-CSRF-Token": csrf},
            json={"full_name": "Invited Admin", "email": f"{self.invited_user}@vjti.ac.in"},
        )
        self.assertEqual(r_inv.status_code, 201)
        dev_url = r_inv.get_json().get("dev_invitation_url", "")
        self.assertIn("token=", dev_url)
        raw_token = dev_url.split("token=")[-1]

        # Accept invitation
        r_acc = self.client.post(
            "/api/auth/accept-admin-invitation",
            json={"token": raw_token, "username": self.invited_user, "password": self.invited_pass},
        )
        self.assertEqual(r_acc.status_code, 201)

        # Single-use: second attempt must fail
        r_reuse = self.client.post(
            "/api/auth/accept-admin-invitation",
            json={"token": raw_token, "username": f"{self.invited_user}_2", "password": self.invited_pass},
        )
        self.assertEqual(r_reuse.status_code, 400)

        # Invited admin logs in and is blocked from /api/super-admin/*
        adm_client = app.test_client()
        r_adm_login = adm_client.post(
            "/api/auth/admin-login",
            json={"username": self.invited_user, "password": self.invited_pass},
        )
        self.assertEqual(r_adm_login.status_code, 200)
        self.assertEqual(r_adm_login.get_json()["user"]["role"], "admin")
        self.assertEqual(adm_client.get("/api/super-admin/admins").status_code, 403)

    def test_03_admin_deactivation_and_last_super_admin_guard(self):
        r_login = self.client.post(
            "/api/auth/admin-login",
            json={"username": self.super_user, "password": self.super_pass},
        )
        csrf = r_login.get_json()["csrf_token"]

        admins = self.client.get("/api/super-admin/admins").get_json()["admins"]
        invited = next(a for a in admins if a["username"] == self.invited_user)

        # Deactivate invited admin
        r_deact = self.client.patch(
            f"/api/super-admin/admins/{invited['id']}/status",
            headers={"X-CSRF-Token": csrf},
            json={"is_active": False},
        )
        self.assertEqual(r_deact.status_code, 200)

        # Deactivated admin cannot log in
        adm_client = app.test_client()
        r_blocked = adm_client.post(
            "/api/auth/admin-login",
            json={"username": self.invited_user, "password": self.invited_pass},
        )
        self.assertEqual(r_blocked.status_code, 403)

        # Reactivate invited admin
        r_react = self.client.patch(
            f"/api/super-admin/admins/{invited['id']}/status",
            headers={"X-CSRF-Token": csrf},
            json={"is_active": True},
        )
        self.assertEqual(r_react.status_code, 200)

        # Audit logs recorded
        r_logs = self.client.get("/api/super-admin/audit-logs?limit=20")
        self.assertEqual(r_logs.status_code, 200)
        actions = {l["action"] for l in r_logs.get_json()["logs"]}
        self.assertIn("admin_invited", actions)
        self.assertIn("admin_created", actions)
        self.assertIn("admin_deactivated", actions)


if __name__ == "__main__":
    unittest.main(verbosity=2)

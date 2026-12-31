"""Self-approved pairing (task #1771, docs/self-approval.md): a client signed in to Stash reads the
admin secret from the plugin's asset file (Stash only serves it to a signed-in caller), then runs
/pair -> /pair/approve -> /pair/status itself. The apps rely on this contract; state files go to a
temp folder. Needs flask and requests."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
try:
    import MRStashDeviceAuth_sidecar as D
except ImportError as exc:          # flask/requests missing
    raise unittest.SkipTest(f"needs flask and requests ({exc})")

API_KEY = "raw-stash-api-key"


class SelfApprovalTest(unittest.TestCase):
    PATCHED = ("PAIRING_FILE", "ADMIN_SECRET_FILE", "ASSETS_DIR", "ADMIN_SECRET_ASSET",
               "ADMIN_SECRET", "_read_stash_api_key")
    STATE = ("devices", "pending_codes", "approved_codes")

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        for name in self.PATCHED:
            self.addCleanup(setattr, D, name, getattr(D, name))
        for name in self.STATE:
            state = getattr(D, name)
            self.addCleanup(state.update, dict(state))
            self.addCleanup(state.clear)        # cleanups run last-first: clear, then restore
            state.clear()
        d = Path(tmp.name)
        D.PAIRING_FILE = d / "pairing.json"
        D.ADMIN_SECRET_FILE = d / "admin_secret.txt"
        D.ASSETS_DIR = d / "assets"
        D.ADMIN_SECRET_ASSET = D.ASSETS_DIR / "admin_secret.json"
        D._read_stash_api_key = lambda: API_KEY
        D.ADMIN_SECRET = D._load_or_create_admin_secret()
        self.c = D.app.test_client()

    def pair(self):
        r = self.c.post("/pair", json={"device_name": "Quest 3"})
        self.assertEqual(r.status_code, 200)
        return r.get_json()["code"]

    def approve(self, code, headers=None):
        return self.c.post("/pair/approve", json={"code": code}, headers=headers or {})

    def status(self, code):
        return self.c.get(f"/pair/status?code={code}").get_json()

    def test_whole_flow_without_the_api_key(self):
        health = self.c.get("/health")
        self.assertEqual(health.get_json()["status"], "ok")
        self.assertIs(health.get_json()["stash_key_set"], True)
        self.assertIn("version", health.get_json())
        # What Stash serves at /plugin/MRStashDeviceAuth/assets/admin_secret.json.
        admin = {"X-Admin-Secret": json.loads(D.ADMIN_SECRET_ASSET.read_text())["secret"]}
        check = self.c.get("/pending", headers=admin)
        self.assertEqual(check.status_code, 200)

        pair = self.c.post("/pair", json={"device_name": "Quest 3"})
        code = pair.get_json()["code"]
        self.assertRegex(code, r"^\d{6}$")
        self.assertEqual(self.status(code), {"status": "pending"})
        approved = self.approve(code, admin)
        self.assertEqual(approved.status_code, 200)
        self.assertEqual(approved.get_json()["status"], "approved")
        self.assertEqual(approved.get_json()["device_name"], "Quest 3")
        self.assertNotIn("token", approved.get_json())
        status = self.c.get(f"/pair/status?code={code}")
        token = status.get_json()["token"]
        self.assertIn(token, D.devices)
        self.assertNotIn("can_approve", D.devices[token])   # no extra rights for approving itself
        for r in (health, check, pair, approved, status):
            self.assertNotIn(API_KEY, r.get_data(as_text=True))

        r = self.c.post("/revoke", json={"token_id": token}, headers=admin)   # undoing a failed upgrade
        self.assertEqual(r.status_code, 200)
        self.assertNotIn(token, D.devices)

    def test_only_the_secret_approves(self):
        code = self.pair()
        D.devices["paired"] = {"device_name": "other", "paired_at": "", "last_seen": None}
        for headers in ({}, {"X-Admin-Secret": ""}, {"X-Admin-Secret": "wrong"}, {"ApiKey": API_KEY},
                        {"Cookie": "session=abc"}, {"Authorization": "Bearer paired"}):
            self.assertEqual(self.approve(code, headers).status_code, 401, headers)
            self.assertEqual(self.c.get("/pending", headers=headers).status_code, 401, headers)
        self.assertEqual(self.status(code), {"status": "pending"})
        self.assertEqual(list(D.devices), ["paired"])

    def test_used_or_unknown_code(self):
        admin = {"X-Admin-Secret": D.ADMIN_SECRET}
        code = self.pair()
        self.assertEqual(self.approve(code, admin).status_code, 200)
        self.assertEqual(self.approve(code, admin).status_code, 400)
        self.assertEqual(self.status(code)["status"], "approved")   # a lost approve answer is recoverable
        self.assertEqual(self.approve("nope", admin).status_code, 400)
        self.assertEqual(self.status("nope"), {"status": "expired"})

    def test_no_api_key_is_reported(self):
        D._read_stash_api_key = lambda: None
        self.assertIs(self.c.get("/health").get_json()["stash_key_set"], False)


if __name__ == "__main__":
    unittest.main()

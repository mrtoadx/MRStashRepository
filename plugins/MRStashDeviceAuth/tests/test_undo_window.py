"""Undo window for delete requests (task #813): POST /actions/request with undo_seconds keeps the
request pending (cancellable) even with auto-approve on, an admin's approve skips it meanwhile, and
auto-approve carries it out once the window ends. Stash is faked; needs flask and requests."""
import os
import sys
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
try:
    import MRStashDeviceAuth_sidecar as D
except ImportError as exc:          # flask/requests missing
    raise unittest.SkipTest(f"needs flask and requests ({exc})")

TOKEN = "tok-1"


class UndoWindowTest(unittest.TestCase):
    def setUp(self):
        self.destroyed = []
        self.timers = []
        self._orig = (D._fetch_scene_summary, D._execute_delete_action, D._save_actions,
                      D._schedule_after_undo_window, D.ADMIN_SECRET,
                      dict(D.devices), dict(D.settings), dict(D.actions))
        D._fetch_scene_summary = lambda sid: {"scene_title": f"Scene {sid}", "studio": None,
                                              "path": "/x.mp4", "size": 1, "file_count": 1}
        D._execute_delete_action = self.fake_delete
        D._save_actions = lambda: None
        D._schedule_after_undo_window = lambda aid, delay: self.timers.append((aid, delay))
        D.ADMIN_SECRET = "admin"
        D.devices.clear()
        D.devices[TOKEN] = {"device_name": "phone"}
        D.actions.clear()
        D.settings.update({"auto_approve_delete": True, "auto_delete_files": False})
        self.c = D.app.test_client()

    def tearDown(self):
        (D._fetch_scene_summary, D._execute_delete_action, D._save_actions,
         D._schedule_after_undo_window, D.ADMIN_SECRET, devices, settings, actions) = self._orig
        D.devices.clear(); D.devices.update(devices)
        D.settings.clear(); D.settings.update(settings)
        D.actions.clear(); D.actions.update(actions)

    def fake_delete(self, scene_id, delete_file, merge_into):
        self.destroyed.append(scene_id)
        return "approved", None, None

    def request(self, **extra):
        body = {"type": "delete_scene", "scene_id": "7", **extra}
        return self.c.post("/actions/request", json=body, headers={"Authorization": f"Bearer {TOKEN}"})

    def test_without_window_auto_approve_runs_at_once(self):
        j = self.request().get_json()
        self.assertEqual(j["status"], "approved")
        self.assertEqual(j["undo_until"], "")
        self.assertEqual(self.destroyed, ["7"])

    def test_window_keeps_it_pending_and_cancellable(self):
        r = self.request(undo_seconds=6)
        j = r.get_json()
        self.assertEqual(r.status_code, 200)
        self.assertEqual(j["status"], "pending")
        self.assertNotEqual(j["undo_until"], "")
        self.assertEqual(self.destroyed, [])
        self.assertEqual(len(self.timers), 1)
        self.assertAlmostEqual(self.timers[0][1], 6)
        c = self.c.post("/actions/cancel", json={"id": j["id"]}, headers={"Authorization": f"Bearer {TOKEN}"})
        self.assertEqual(c.get_json()["status"], "cancelled")
        # The timer firing after a cancel does nothing.
        D.actions[j["id"]]["undo_until_ts"] = time.time() - 1
        D._run_after_undo_window(j["id"])
        self.assertEqual(self.destroyed, [])

    def test_auto_approve_runs_after_window(self):
        j = self.request(undo_seconds=5).get_json()
        D._run_after_undo_window(j["id"])            # too early: rescheduled, not run
        self.assertEqual(self.destroyed, [])
        self.assertEqual(len(self.timers), 2)
        D.actions[j["id"]]["undo_until_ts"] = time.time() - 1
        D._run_after_undo_window(j["id"])
        self.assertEqual(self.destroyed, ["7"])
        self.assertEqual(D.actions[j["id"]]["status"], "approved")
        self.assertTrue(D.actions[j["id"]]["auto_approved"])

    def test_without_auto_approve_waits_for_admin(self):
        D.settings["auto_approve_delete"] = False
        j = self.request(undo_seconds=5).get_json()
        D.actions[j["id"]]["undo_until_ts"] = time.time() - 1
        D._run_after_undo_window(j["id"])
        self.assertEqual(D.actions[j["id"]]["status"], "pending")
        self.assertEqual(self.destroyed, [])

    def test_admin_approve_skips_window(self):
        D.settings["auto_approve_delete"] = False
        j = self.request(undo_seconds=5).get_json()
        admin = {"X-Admin-Secret": "admin"}
        r = self.c.post("/actions/resolve", json={"ids": "all", "decision": "approve"}, headers=admin).get_json()
        self.assertEqual(r["results"][0]["status"], "pending")
        self.assertIn("undo", r["results"][0]["error"])
        self.assertEqual(self.destroyed, [])
        D.actions[j["id"]]["undo_until_ts"] = time.time() - 1
        r = self.c.post("/actions/resolve", json={"ids": [j["id"]], "decision": "approve"}, headers=admin).get_json()
        self.assertEqual(r["results"][0]["status"], "approved")
        self.assertEqual(self.destroyed, ["7"])

    def test_admin_can_deny_during_window(self):
        j = self.request(undo_seconds=5).get_json()
        r = self.c.post("/actions/resolve", json={"ids": [j["id"]], "decision": "deny"},
                        headers={"X-Admin-Secret": "admin"}).get_json()
        self.assertEqual(r["results"][0]["status"], "denied")

    def test_bad_undo_seconds(self):
        for bad in (-1, 61, "5", True):
            self.assertEqual(self.request(undo_seconds=bad).status_code, 400, bad)
        self.assertEqual(self.destroyed, [])


if __name__ == "__main__":
    unittest.main()

"""POST /actions/request-batch (task #1863): a plugin in the Stash page queues many delete requests.
With auto-approve on nothing may be deleted unless the page confirmed it. Stash is faked; needs flask
and requests."""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
try:
    import MRStashDeviceAuth_sidecar as D
except ImportError as exc:          # flask/requests missing
    raise unittest.SkipTest(f"needs flask and requests ({exc})")

ADMIN = {"X-Admin-Secret": "admin"}


class BatchTest(unittest.TestCase):
    def setUp(self):
        self.destroyed, self.batches = [], []
        self._orig = (D._fetch_scene_summaries, D._fetch_scene_summary, D._execute_delete_action,
                      D._save_actions, D._start_batch, D.ADMIN_SECRET,
                      dict(D.devices), dict(D.settings), dict(D.actions))
        summary = {"scene_title": "S", "studio": None, "path": "/x.mp4", "size": 1, "file_count": 1}
        D._fetch_scene_summaries = lambda ids: {i: dict(summary) for i in ids if i != "404"}
        D._fetch_scene_summary = lambda sid: dict(summary)
        D._execute_delete_action = self.fake_delete
        D._save_actions = lambda: None
        D._start_batch = lambda ids, files: self.batches.append((ids, files))
        D.ADMIN_SECRET = "admin"
        D.devices.clear()
        D.devices["tok"] = {"device_name": "phone"}
        D.actions.clear()
        D.settings.update({"auto_approve_delete": False, "auto_delete_files": False})
        self.c = D.app.test_client()

    def tearDown(self):
        (D._fetch_scene_summaries, D._fetch_scene_summary, D._execute_delete_action, D._save_actions,
         D._start_batch, D.ADMIN_SECRET, devices, settings, actions) = self._orig
        D.devices.clear(); D.devices.update(devices)
        D.settings.clear(); D.settings.update(settings)
        D.actions.clear(); D.actions.update(actions)

    def fake_delete(self, scene_id, delete_file, merge_into):
        self.destroyed.append((scene_id, delete_file))
        if len(self.destroyed) == getattr(self, "stop_after", 0):
            D.settings["auto_approve_delete"] = False
        return "approved", None, None

    def batch(self, ids, headers=ADMIN, **extra):
        return self.c.post("/actions/request-batch", headers=headers,
                           json={"scene_ids": ids, "source": "Stash Reaper", "reason": "Rated under 2 stars", **extra})

    def test_queues_and_waits_for_approval(self):
        r = self.batch(["1", 2, "404", "1"])
        self.assertEqual(r.status_code, 200)
        self.assertEqual([(x["scene_id"], x["status"]) for x in r.get_json()["results"]],
                         [("1", "queued"), ("2", "queued"), ("404", "not_found")])
        self.assertFalse(r.get_json()["auto"])
        self.assertEqual((self.batches, self.destroyed), ([], []))
        listed = self.c.get("/actions", headers=ADMIN).get_json()["actions"]
        self.assertEqual({a["scene_id"] for a in listed}, {"1", "2"})
        self.assertEqual(listed[0]["requesters"][0]["device_name"], "Stash Reaper")
        self.assertEqual(listed[0]["requesters"][0]["reason"], "Rated under 2 stars")
        self.c.post("/actions/resolve", headers=ADMIN,
                    json={"ids": "all", "decision": "approve", "delete_file": True})
        self.assertEqual(sorted(self.destroyed), [("1", True), ("2", True)])

    def test_existing_request_is_kept(self):
        self.c.post("/actions/request", headers={"Authorization": "Bearer tok"},
                    json={"scene_id": "1", "delete_file": False})
        before = {k: dict(v) for k, v in D.actions.items()}
        self.assertEqual(self.batch(["1"]).get_json()["results"][0]["status"], "already_queued")
        self.assertEqual(D.actions, before)

    def test_denied_scene_can_be_queued_again(self):
        self.batch(["1"])
        self.c.post("/actions/resolve", headers=ADMIN, json={"ids": "all", "decision": "deny"})
        self.assertEqual(self.batch(["1"]).get_json()["results"][0]["status"], "queued")

    def test_needs_the_admin_secret(self):
        for h in ({}, {"X-Admin-Secret": "no"}, {"Authorization": "Bearer tok"}):
            self.assertEqual(self.batch(["1"], headers=h).status_code, 401)
        self.assertEqual(D.actions, {})

    def test_source_is_not_a_token(self):
        self.batch(["1"])
        r = self.c.get("/actions/mine", headers={"Authorization": "Bearer plugin:Stash Reaper"})
        self.assertEqual(r.status_code, 401)

    def test_bad_input(self):
        for ids in (None, [], "1", ["x"], ["²"], [str(i) for i in range(201)]):
            self.assertEqual(self.batch(ids).status_code, 400, ids)
        self.assertEqual(self.batch(["1"], source="").status_code, 400)
        for told in (True, {}, {"delete_files": "yes"}):
            self.assertEqual(self.batch(["1"], confirm_auto=told).status_code, 400, told)
        self.assertEqual(D.actions, {})

    def test_auto_approve_needs_confirmation(self):
        D.settings["auto_approve_delete"] = True
        r = self.batch(["1"])
        self.assertEqual((r.status_code, r.get_json()["code"]), (409, "auto_approve_on"))
        D.settings["auto_delete_files"] = True      # told "files are kept", no longer true
        r = self.batch(["1"], confirm_auto={"delete_files": False})
        self.assertEqual((r.status_code, r.get_json()["auto_delete_files"]), (409, True))
        self.assertEqual((D.actions, self.batches), ({}, []))
        r = self.batch(["1"], confirm_auto={"delete_files": True})
        self.assertTrue(r.get_json()["auto"])
        self.assertEqual(self.batches, [(list(D.actions), True)])

    def test_auto_turned_on_during_lookup(self):
        orig = D._fetch_scene_summaries
        def lookup(ids):
            D.settings["auto_approve_delete"] = True
            return orig(ids)
        D._fetch_scene_summaries = lookup
        self.assertEqual(self.batch(["1"]).status_code, 409)
        self.assertEqual(D.actions, {})

    def test_batch_runs_and_marks_auto(self):
        D.settings["auto_approve_delete"] = True
        self.batch(["1", "2", "3"], confirm_auto={"delete_files": False})
        ids = self.batches[0][0]
        D.actions[ids[1]]["status"] = "denied"       # denied while waiting its turn
        D._run_batch(*self.batches[0])
        self.assertEqual(self.destroyed, [("1", False), ("3", False)])
        self.assertTrue(D.actions[ids[0]]["auto_approved"])
        self.assertEqual(D._inflight, 0)

    def test_turning_auto_off_stops_the_rest(self):
        D.settings["auto_approve_delete"] = True
        self.batch(["1", "2", "3"], confirm_auto={"delete_files": False})
        self.stop_after = 1
        D._run_batch(*self.batches[0])
        self.assertEqual(self.destroyed, [("1", False)])
        self.assertEqual([a["status"] for a in D.actions.values()], ["approved", "pending", "pending"])
        self.assertEqual(D._inflight, 0)

    def test_files_only_while_still_switched_on(self):
        D.settings.update({"auto_approve_delete": True, "auto_delete_files": True})
        self.batch(["1"], confirm_auto={"delete_files": True})
        D.settings["auto_delete_files"] = False
        D._run_batch(*self.batches[0])
        self.assertEqual(self.destroyed, [("1", False)])

    def test_summary_reports_auto_approve(self):
        D.settings["auto_approve_delete"] = True
        s = self.c.get("/summary", headers=ADMIN).get_json()
        self.assertEqual((s["auto_approve_delete"], s["auto_delete_files"]), (True, False))


if __name__ == "__main__":
    unittest.main()

"""MRStashSanitize's Organize in the plugin tools (task #1882): the allowlist and POST /plugins/<id>/operation.
Stash is faked; needs flask and requests (see docs/testing.md)."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(__file__))
import test_sourcerer_tools as T
from test_sourcerer_tools import D

URL = "/plugins/MRStashSanitize/operation"


class OrganizeTest(T.Base):
    def setUp(self):
        super().setUp()
        self.answer = {"data": {"runPluginOperation": {"ok": True}}}

    def fake_gql(self, query, variables, timeout=30):
        if "runPluginOperation" in query:
            self.calls.append((query, variables))
            if isinstance(self.answer, Exception):
                raise self.answer
            return self.answer
        if "query { plugins" in query:
            return {"data": {"plugins": [{"id": "MRStashSanitize", "name": "S", "version": "1.6.2", "enabled": True,
                                          "tasks": [{"name": "Organize: Plan"}]}]}}
        return super().fake_gql(query, variables, timeout)

    def op(self, name, args=None, url=URL, **kw):
        return self.c.post(url, json={"operation": name, "args": args or {}}, headers=kw.get("headers", self.h()))

    def run_task(self, task, args=None):
        return self.c.post("/plugins/run", json={"plugin": "MRStashSanitize", "task": task, "args": args or {}}, headers=self.h())

    def test_every_operation_reaches_the_plugin(self):
        for name in ("organize_info", "organize_cancel", "organize_empty_folders", "organize_backup", "organize_model_info",
                     "organize_model_groups", "organize_model_forget", "organize_results", "organize_prepare", "organize_prepare_undo"):
            r = self.op(name)
            self.assertEqual((r.status_code, r.get_json()), (200, {"result": {"ok": True}}), name)
            self.assertEqual(self.calls[-1][1], {"id": "MRStashSanitize", "args": {"mode": name}})

    def test_arguments_keep_their_type(self):
        self.op("organize_model_save", {"enabled": False, "address": "http://10.0.0.5:11434", "model": None})
        self.assertEqual(self.calls[-1][1]["args"], {"mode": "organize_model_save", "enabled": False, "address": "http://10.0.0.5:11434"})
        self.op("organize_prepare", {"plan_id": "1", "selected": '["2"]', "decisions": "{}"})
        self.assertEqual(self.calls[-1][1]["args"]["selected"], '["2"]')

    def test_anything_else_is_refused(self):
        for name, args in (("organize_suggest", {}), ("Organize: Apply", {}), ("", {}), ("organize_info", {"mode": "organize_backup"}),
                           ("organize_prepare", {"rows": "[]"}), ("organize_prepare", {"selected": ["1"]}),
                           ("organize_model_save", {"enabled": "true"}), ("organize_model_save", {"address": 5}), ("organize_info", ["x"])):
            self.assertEqual(self.op(name, args).status_code, 400, (name, args))
        self.assertEqual(self.op("organize_info", url="/plugins/MRStashVRTagger/operation").status_code, 400)
        self.assertEqual(self.op("organize_info", url="/plugins/Other/operation").status_code, 400)
        self.assertEqual(self.c.post(URL, json=["x"], headers=self.h()).status_code, 400)
        self.assertEqual(self.calls, [])

    def test_refusals_and_failures(self):
        self.answer = {"data": {"runPluginOperation": {"error": "This plan is out of date. Make a new one."}}}
        r = self.op("organize_prepare")
        self.assertEqual((r.status_code, r.get_json()["result"]["error"]), (200, "This plan is out of date. Make a new one."))
        self.answer = {"data": {"runPluginOperation": None}}
        self.assertEqual(self.op("organize_info").status_code, 502)
        self.answer = {"errors": [{"message": "boom"}]}
        self.assertEqual(self.op("organize_info").status_code, 502)
        self.answer = D.requests.exceptions.ReadTimeout()
        self.assertEqual(self.op("organize_info").status_code, 504)

    def test_needs_token_and_plugin_tools(self):
        self.assertEqual(self.op("organize_info", headers={}).status_code, 401)
        D.settings["plugin_tools"] = False
        self.assertEqual(self.op("organize_info").status_code, 403)
        self.assertEqual(self.calls, [])

    def test_model_key_is_not_logged(self):
        self.answer = RuntimeError("sk-secret in a message")
        with self.assertLogs(D.log, "DEBUG") as logs:
            r = self.op("organize_model_save", {"key": "sk-secret"})
            self.answer = {"data": {"runPluginOperation": {"key": True}}}
            self.op("organize_model_save", {"key": "sk-secret"})
        self.assertNotIn("sk-secret", "\n".join(logs.output) + r.get_data(as_text=True))

    def test_tasks_and_files(self):
        for task, args in (("Organize: Plan", {"options": "{}", "run_id": "p1"}), ("Organize: Apply", {"run": "r", "rules": "[]"}),
                           ("Organize: Undo Last Run", {"run": "r"}), ("Organize: Remove Empty Folders", {"folders": "[]", "run_id": "c"}),
                           ("Organize: Suggest With Local Model", {"run_id": "m"}), ("Organize: Find Similar Folders", {"run_id": "m"})):
            self.assertEqual(self.run_task(task, args).status_code, 200, task)
        self.assertEqual(self.run_task("Organize: Apply", {"options": "{}"}).status_code, 400)
        files = D.PLUGIN_TOOLS["MRStashSanitize"]["assets"]
        for ok in ("sanitize_status.json", "sanitize_report.json", "organize_plan.json", "organize_status.json"):
            self.assertTrue(files.match(ok), ok)
        for bad in ("organize_plan.json.1.tmp", "library.json", "local_model.key", "organize_model.json"):
            self.assertFalse(files.match(bad), bad)

    def test_list_says_which_operations_there_are(self):
        plugins = {p["id"]: p for p in self.c.get("/plugins", headers=self.h()).get_json()["plugins"]}
        self.assertIn("organize_prepare", plugins["MRStashSanitize"]["operations"])
        self.assertEqual(plugins["MRStashSanitize"]["tasks"], ["Organize: Plan"])
        self.assertEqual(plugins["MRStashVRTagger"]["operations"], [])


if __name__ == "__main__":
    unittest.main()

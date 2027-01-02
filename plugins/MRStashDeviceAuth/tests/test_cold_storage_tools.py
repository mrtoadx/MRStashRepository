"""MRStashColdStorage in the plugin tools (task #1899, docs/cold-storage.md): the folder list, its changes and the sync
status get through; the storage's login, key and tasks don't. Stash is faked; needs flask and requests."""
import json
import os
import re
import sys
import unittest

sys.path.insert(0, os.path.dirname(__file__))
import test_sourcerer_tools as T
from test_sourcerer_tools import D

ID = "MRStashColdStorage"
URL = f"/plugins/{ID}/operation"
DOC = os.path.join(os.path.dirname(__file__), "..", "docs", "cold-storage.md")


class ColdStorageTest(T.Base):
    def setUp(self):
        super().setUp()
        self.answer = {"folders": [], "others": [], "stored_at": None}

    def fake_gql(self, query, variables, timeout=30):
        if "runPluginOperation" in query:
            self.calls.append((query, variables))
            return {"data": {"runPluginOperation": self.answer}}
        if "query { plugins" in query:
            return {"data": {"plugins": [{"id": ID, "name": ID, "version": "1.5.0", "enabled": True,
                                          "tasks": [{"name": "Sync with storage"}]}]}}
        return super().fake_gql(query, variables, timeout)

    def op(self, name, args=None, headers=None):
        return self.c.post(URL, json={"operation": name, "args": args or {}}, headers=self.h() if headers is None else headers)

    def test_allowed_operations_reach_the_plugin(self):
        for name, args in (("folder_status", {}), ("folders", {}), ("folders", {"path": "/data"}),
                           ("folder", {"do": "add", "path": "/data/Likes"}), ("folder", {"do": "add", "name": "Old", "path": "/data/Old"}),
                           ("folder", {"do": "path", "name": "Likes", "path": "/mnt/Likes"}),
                           ("folder", {"do": "switch", "name": "Likes", "on": False}), ("folder", {"do": "remove", "name": "Likes"})):
            r = self.op(name, args)
            self.assertEqual((r.status_code, r.get_json()), (200, {"result": self.answer}), (name, args))
            self.assertEqual(self.calls[-1][1], {"id": ID, "args": dict(args, mode=name)})

    def test_login_key_files_and_comparison_are_refused(self):
        for name in ("settings", "save", "test", "restore_key", "compare_rows", "compare_prepare", "sync", ""):
            self.assertEqual(self.op(name).status_code, 400, name)
        for name, args in (("folder_status", {"mode": "settings"}), ("folder", {"settings": "x"}), ("folder", {"on": "true"}),
                           ("folder", {"on": 1}), ("folder", {"path": 5}), ("folder", {"password": "x"})):
            self.assertEqual(self.op(name, args).status_code, 400, (name, args))
        self.assertEqual(self.calls, [])

    def test_no_tasks_and_no_files(self):
        for task in ("Sync with storage", "Download from storage", "Clean up storage", "apply_selection"):
            r = self.c.post("/plugins/run", json={"plugin": ID, "task": task}, headers=self.h())
            self.assertEqual(r.status_code, 400, task)
        for name in ("coldstorage_status.json", "compare.json", "nas.password", ""):
            self.assertFalse(D.PLUGIN_TOOLS[ID]["assets"].match(name))
        self.assertEqual(self.c.get(f"/plugins/{ID}/assets/coldstorage_status.json", headers=self.h()).status_code, 400)
        self.assertEqual(self.calls, [])

    def test_refusals_come_back_as_result_error(self):
        self.answer = {"error": "Stash can't see a folder /nope"}
        r = self.op("folder", {"do": "add", "path": "/nope"})
        self.assertEqual((r.status_code, r.get_json()), (200, {"result": self.answer}))

    def test_needs_token_and_plugin_tools(self):
        self.assertEqual(self.op("folder_status", headers={}).status_code, 401)
        self.assertEqual(self.op("folder_status", headers=self.h("other")).status_code, 401)
        D.settings["plugin_tools"] = False
        r = self.op("folder_status")
        self.assertEqual((r.status_code, r.get_json()["disabled"]), (403, True))
        self.assertEqual(self.calls, [])

    def test_graphql_proxy_is_no_way_around(self):
        q = 'mutation { runPluginOperation(plugin_id: "%s", args: {mode: "settings"}) }' % ID
        self.assertEqual(self.c.post("/graphql", json={"query": q}, headers=self.h()).status_code, 403)

    def test_listed(self):
        p = next(p for p in self.c.get("/plugins", headers=self.h()).get_json()["plugins"] if p["id"] == ID)
        self.assertEqual((p["installed"], p["version"], p["tasks"], p["operations"]),
                         (True, "1.5.0", [], ["folder_status", "folder", "folders"]))

    def test_the_documents_examples_are_json(self):
        with open(DOC, encoding="utf-8") as f:
            blocks = re.findall(r"```json\n(.*?)```", f.read(), re.S)
        self.assertGreater(len(blocks), 5)
        for b in blocks:
            json.loads(b)


if __name__ == "__main__":
    unittest.main()

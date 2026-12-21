"""Plugin tools for MRStashSourcerer (task #567): the allowlist, Sourcerer's folder rules, the
write-only Civitai API key endpoint and the /graphql answer masking. Stash is faked; needs flask and
requests (python3 -m unittest discover -s tests, e.g. in python:3.12-slim with both installed)."""
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
try:
    import MRStashDeviceAuth_sidecar as D
except ImportError as exc:          # flask/requests missing
    raise unittest.SkipTest(f"needs flask and requests ({exc})")

KEY = "0123456789abcdef0123456789abcdef"
TOKEN = "tok-1"


class FakeResp:
    def __init__(self, body, code=200):
        self.content, self.status_code = json.dumps(body).encode(), code


class Base(unittest.TestCase):
    def setUp(self):
        self.plugins = {"MRStashSourcerer": {"civitai_api_key": KEY, "civitai_sync_root": "/data/civitai"},
                        "MRStashSanitize": {"x": "1"}}
        self.calls = []
        self.saved = []
        self._orig = (D._stash_gql, D._save_devices, D.requests.post, dict(D.devices), dict(D.settings))
        D._stash_gql = self.fake_gql
        D._save_devices = lambda: None
        D.devices.clear()
        D.devices[TOKEN] = {"device_name": "phone"}
        D.settings["plugin_tools"] = True
        self.c = D.app.test_client()

    def tearDown(self):
        D._stash_gql, D._save_devices, D.requests.post, devices, settings = self._orig
        D.devices.clear(); D.devices.update(devices)
        D.settings.clear(); D.settings.update(settings)

    def fake_gql(self, query, variables, timeout=30):
        self.calls.append((query, variables))
        if "configurePlugin" in query:
            self.saved.append((variables["id"], dict(variables["input"])))
            self.plugins[variables["id"]] = dict(variables["input"])
            return {"data": {"configurePlugin": {}}}
        if "configuration { plugins }" in query:
            return {"data": {"configuration": {"plugins": json.loads(json.dumps(self.plugins))}}}
        if "runPluginTask" in query:
            return {"data": {"runPluginTask": "42"}}
        raise AssertionError(query)

    def h(self, token=TOKEN):
        return {"Authorization": f"Bearer {token}"}


class KeyEndpointTest(Base):
    def test_get_says_only_whether_saved(self):
        r = self.c.get("/plugins/MRStashSourcerer/civitai-key", headers=self.h())
        self.assertEqual(r.get_json(), {"saved": True})
        self.assertNotIn(KEY, r.get_data(as_text=True))
        self.plugins["MRStashSourcerer"]["civitai_api_key"] = ""
        self.assertEqual(self.c.get("/plugins/MRStashSourcerer/civitai-key", headers=self.h()).get_json(),
                         {"saved": False})

    def test_save_merges_and_never_echoes(self):
        new = "fedcba9876543210fedcba9876543210"
        r = self.c.post("/plugins/MRStashSourcerer/civitai-key", json={"key": f"  {new}\n"}, headers=self.h())
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_json(), {"saved": True})
        self.assertNotIn(new, r.get_data(as_text=True))
        pid, cfg = self.saved[-1]
        self.assertEqual(pid, "MRStashSourcerer")
        self.assertEqual(cfg, {"civitai_api_key": new, "civitai_sync_root": "/data/civitai"})

    def test_clear(self):
        r = self.c.post("/plugins/MRStashSourcerer/civitai-key", json={"clear": True}, headers=self.h())
        self.assertEqual(r.get_json(), {"saved": False})
        self.assertEqual(self.saved[-1][1]["civitai_api_key"], "")
        self.assertEqual(self.saved[-1][1]["civitai_sync_root"], "/data/civitai")

    def test_rejects_junk(self):
        for body in ({"key": "short"}, {"key": "has a space in it ok"}, {"key": 12345678}, {}):
            r = self.c.post("/plugins/MRStashSourcerer/civitai-key", json=body, headers=self.h())
            self.assertEqual(r.status_code, 400, body)
        self.assertEqual(self.saved, [])

    def test_needs_token_and_plugin_tools(self):
        self.assertEqual(self.c.get("/plugins/MRStashSourcerer/civitai-key").status_code, 401)
        self.assertEqual(self.c.post("/plugins/MRStashSourcerer/civitai-key", json={"key": KEY},
                                     headers=self.h("nope")).status_code, 401)
        D.settings["plugin_tools"] = False
        r = self.c.post("/plugins/MRStashSourcerer/civitai-key", json={"key": KEY}, headers=self.h())
        self.assertEqual(r.status_code, 403)
        self.assertEqual(self.saved, [])


class GraphqlMaskTest(Base):
    def proxy(self, answer):
        D.requests.post = lambda *a, **k: FakeResp(answer)
        return self.c.post("/graphql", data=json.dumps({"query": "query { configuration { plugins } }"}),
                           headers=dict(self.h(), **{"Content-Type": "application/json"}))

    def test_key_masked_in_configuration(self):
        r = self.proxy({"data": {"configuration": {"plugins": self.plugins}}})
        body = r.get_data(as_text=True)
        self.assertNotIn(KEY, body)
        plug = r.get_json()["data"]["configuration"]["plugins"]
        self.assertEqual(plug["MRStashSourcerer"]["civitai_api_key"], D.SECRET_MASK)
        self.assertEqual(plug["MRStashSourcerer"]["civitai_sync_root"], "/data/civitai")
        self.assertEqual(plug["MRStashSanitize"], {"x": "1"})

    def test_aliases_and_empty_key(self):
        r = self.proxy({"data": {"c": {"p": {"MRStashSourcerer": {"civitai_api_key": ""}}}}})
        self.assertEqual(r.get_json()["data"]["c"]["p"]["MRStashSourcerer"]["civitai_api_key"], "")

    def test_other_answers_untouched(self):
        answer = {"data": {"findScenes": {"count": 1, "scenes": [{"id": "1", "title": "a  b"}]}}}
        raw = json.dumps(answer).encode()
        D.requests.post = lambda *a, **k: type("R", (), {"content": raw, "status_code": 200})()
        r = self.c.post("/graphql", data=b'{"query":"query { findScenes { count } }"}', headers=self.h())
        self.assertEqual(r.get_data(), raw)

    def test_unparseable_answer_with_secret_name_is_withheld(self):
        D.requests.post = lambda *a, **k: type("R", (), {"content": b'civitai_api_key: ' + KEY.encode(),
                                                          "status_code": 200})()
        r = self.c.post("/graphql", data=b'{"query":"query { x }"}', headers=self.h())
        self.assertNotIn(KEY, r.get_data(as_text=True))


class AllowlistTest(Base):
    def run_task(self, task, args=None):
        return self.c.post("/plugins/run", json={"plugin": "MRStashSourcerer", "task": task, "args": args or {}},
                           headers=self.h())

    def test_sync_tasks_run(self):
        r = self.run_task("Add Civitai collection", {"collection": "123", "folder": "/data/civitai/x",
                                                     "max_files": "50", "run_id": "r"})
        self.assertEqual(r.get_json(), {"job_id": "42"})
        args = {a["key"]: a["value"]["str"] for a in self.calls[-1][1]["args"]}
        self.assertEqual(args["collection"], "123")
        for t in ("List my Civitai collections", "Civitai sync status", "Sync Civitai collections once",
                  "Sync Civitai collections (keeps running)", "Stop Civitai sync", "Look up Civitai metadata",
                  "Preview Civitai Info", "Remove Civitai collection", "Re-check Civitai collection"):
            self.assertEqual(self.run_task(t).status_code, 200, t)

    def test_import_and_unknown_args_refused(self):
        self.assertEqual(self.run_task("Import from Civitai Collection Sync", {"source": "/etc"}).status_code, 400)
        self.assertEqual(self.run_task("Civitai sync status", {"civitai_api_key": KEY}).status_code, 400)

    def test_assets(self):
        spec = D.PLUGIN_TOOLS["MRStashSourcerer"]["assets"]
        for ok in ("civitai_status.json", "civitai_report.json", "civitai_sync.json", "civitai_sync_status.json",
                   "civitai_collections.json", "civitai_lookup.json", "civitai_recipes.json"):
            self.assertTrue(spec.match(ok), ok)
        for bad in ("civitai_sync_state.json", "civitai_import.json", "../config.yml", "civitai_status.json.tmp",
                    "civitai_recipes.json.tmp", "civitai_recipes_cache.json"):
            self.assertFalse(spec.match(bad), bad)

    def test_folder_rules_per_plugin(self):
        rules = [{"folder_path": "/data/x", "tags": [{"id": "1", "name": "X"}]}]
        r = self.c.post("/plugins/MRStashSourcerer/folder-rules", json={"rules": rules}, headers=self.h())
        self.assertEqual(r.status_code, 200)
        pid, cfg = self.saved[-1]
        self.assertEqual(pid, "MRStashSourcerer")
        self.assertEqual(cfg["civitai_api_key"], KEY)                  # other settings kept
        self.assertEqual(json.loads(cfg["folder_tag_rules"])[0]["folder_path"], "/data/x")
        r = self.c.post("/plugins/sanitize/folder-rules", json={"rules": rules}, headers=self.h())
        self.assertEqual((r.status_code, self.saved[-1][0]), (200, "MRStashSanitize"))
        r = self.c.post("/plugins/MRStashDeviceAuth/folder-rules", json={"rules": rules}, headers=self.h())
        self.assertEqual(r.status_code, 400)


if __name__ == "__main__":
    unittest.main()

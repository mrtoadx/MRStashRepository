"""Starting the sidecar from outside Stash (task #1777): --autostart works out from config.yml what
Stash would have sent, respects a plugin turned off in Stash, works before Stash is up, and starts
at the same moment leave exactly one sidecar. Runs real sidecar processes on Linux (port 9997 must
be free); needs flask, requests and pyyaml."""
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.request
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
try:
    import MRStashDeviceAuth_sidecar as D
except (ImportError, SystemExit) as exc:          # flask/requests missing
    raise unittest.SkipTest(f"needs flask and requests ({exc})")

STASH_VARS = ("STASH_CONFIG", "STASH_CONFIG_FILE", "STASH_HOST", "STASH_PORT")


def clean_env(**extra):
    return {**{k: v for k, v in os.environ.items() if k not in STASH_VARS}, **extra}


def health():
    try:
        with urllib.request.urlopen("http://127.0.0.1:9997/health", timeout=2) as r:
            return json.load(r)
    except OSError:
        return None


def sidecar_pids(folder):
    """Live processes running the sidecar script in `folder`."""
    out = []
    for p in Path("/proc").glob("[0-9]*"):
        try:
            if str(folder).encode() in (p / "cmdline").read_bytes():
                out.append(int(p.name))
        except OSError:
            pass
    return out


class Base(unittest.TestCase):
    def setUp(self):
        self.stash = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.stash, ignore_errors=True)
        self.plugin = self.stash / "plugins" / "MRStash" / "MRStashDeviceAuth"
        self.plugin.mkdir(parents=True)

    def config(self, text):
        (self.stash / "config.yml").write_text(text)


class AutostartInputTest(Base):
    def input(self, **env):
        with mock.patch.object(D, "PLUGIN_DIR", self.plugin), \
                mock.patch.dict(os.environ, clean_env(**env), clear=True):
            return D._autostart_input()

    def test_reads_the_config_above_the_plugin_folder(self):
        self.config("host: 0.0.0.0\nport: 9123\n")
        got = self.input()
        self.assertEqual(got["server_connection"],
                         {"Scheme": "http", "Host": "0.0.0.0", "Port": 9123, "Dir": str(self.stash)})
        self.assertEqual(D._get_stash_base(got), "http://localhost:9123")

    def test_environment_beats_the_config_like_in_stash(self):
        self.config("port: 9123\n")
        self.assertEqual(self.input(STASH_PORT="9555")["server_connection"]["Port"], 9555)
        other = self.stash / "other"
        other.mkdir()
        (other / "config.yml").write_text("port: 9777\n")
        conn = self.input(STASH_CONFIG_FILE=str(other / "config.yml"))["server_connection"]
        self.assertEqual((conn["Port"], conn["Dir"]), (9777, str(other)))

    def test_https_when_stash_has_a_certificate(self):
        self.config("port: 9999\n")
        (self.stash / "stash.crt").touch()
        (self.stash / "stash.key").touch()
        self.assertEqual(self.input()["server_connection"]["Scheme"], "https")

    def test_missing_or_broken_config_uses_the_defaults(self):
        missing = str(self.stash / "nope.yml")
        self.assertEqual(self.input(STASH_CONFIG_FILE=missing)["server_connection"]["Port"], 9999)
        self.config("a: [\n")
        self.assertEqual(self.input()["server_connection"]["Port"], 9999)

    def test_plugin_turned_off_in_stash(self):
        self.config("plugins:\n  disabled:\n    - MRStashDeviceAuth\n")
        self.assertIsNone(self.input())
        self.config("plugins:\n  disabled:\n    - Other\n")
        self.assertIsNotNone(self.input())


class ResumeUndoTest(unittest.TestCase):
    def test_waits_for_stash_first(self):
        events = []
        acts = {"a": {"id": "a", "status": "pending", "undo_until_ts": time.time() - 5},
                "b": {"id": "b", "status": "pending"},
                "c": {"id": "c", "status": "denied", "undo_until_ts": 1}}
        with mock.patch.object(D, "actions", acts), \
                mock.patch.object(D, "_wait_for_stash", lambda: events.append("up") or True), \
                mock.patch.object(D, "_schedule_after_undo_window", lambda i, d: events.append(i)):
            D._resume_undo_windows()
        self.assertEqual(events, ["up", "a"])

    def test_ready_only_when_the_status_is_ok(self):
        answers = [ConnectionError(), {"data": {"systemStatus": {"status": "NEEDS_MIGRATION"}}},
                   {"data": {"systemStatus": {"status": "OK"}}}]
        with mock.patch.object(D, "_stash_gql", side_effect=answers) as gql, \
                mock.patch.object(D.time, "sleep"):
            self.assertTrue(D._wait_for_stash())
        self.assertEqual(gql.call_count, 3)


@unittest.skipUnless(sys.platform == "linux", "counts processes in /proc")
class ProcessTest(Base):
    def setUp(self):
        super().setUp()
        if health() is not None:
            self.skipTest("something already answers on port 9997")
        for name in ("MRStashDeviceAuth_sidecar.py", "MRStashDeviceAuth.yml"):
            shutil.copy(ROOT / name, self.plugin)
        self.config("port: 1\n")           # no Stash there: it isn't up yet
        self.tmp = self.stash / "tmp"
        self.tmp.mkdir()
        self.addCleanup(self.stop)

    def stop(self):
        for pid in sidecar_pids(self.plugin):
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass

    def start(self, *args, stdin="{}"):
        p = subprocess.Popen([sys.executable, str(self.plugin / "MRStashDeviceAuth_sidecar.py"), *args],
                             stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             env=clean_env(TMPDIR=str(self.tmp)))
        p.stdin.write(stdin.encode())
        p.stdin.close()
        return p

    def settle(self):
        """The one PID left once every start has finished."""
        deadline = time.time() + 20
        while time.time() < deadline:
            body, pids = health(), sidecar_pids(self.plugin)
            if body and pids == [body["pid"]]:
                return body["pid"]
            time.sleep(0.2)
        self.fail(f"health={health()} pids={sidecar_pids(self.plugin)}")

    def test_starts_without_stash_and_the_ui_start_then_does_nothing(self):
        self.assertEqual(self.start("--autostart").wait(20), 0)
        pid = self.settle()
        self.assertEqual(self.start().wait(20), 0)               # what the Stash page triggers
        self.assertEqual(self.start("--autostart").wait(20), 0)
        time.sleep(1)
        self.assertEqual(self.settle(), pid)

    def test_simultaneous_starts_leave_one_sidecar(self):
        starts = [self.start(*(["--autostart"] if i % 2 else [])) for i in range(6)]
        for p in starts:
            p.wait(30)
        time.sleep(1)
        pid = self.settle()
        self.assertEqual((self.tmp / "stashvr_sidecar.pid").read_text(), str(pid))
        secret = (self.plugin / "admin_secret.txt").read_text()
        asset = json.loads((self.plugin / "assets" / "admin_secret.json").read_text())["secret"]
        self.assertEqual(secret, asset)
        req = urllib.request.Request("http://127.0.0.1:9997/devices", headers={"X-Admin-Secret": secret})
        with urllib.request.urlopen(req, timeout=5) as r:
            self.assertEqual(r.status, 200)

    def test_not_started_when_turned_off(self):
        self.config("plugins:\n  disabled: [MRStashDeviceAuth]\n")
        self.assertEqual(self.start("--autostart").wait(20), 0)
        time.sleep(1)
        self.assertEqual(sidecar_pids(self.plugin), [])


if __name__ == "__main__":
    unittest.main()

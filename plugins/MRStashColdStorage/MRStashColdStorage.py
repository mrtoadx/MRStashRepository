"""MRStash Cold Storage: Stash plugin tasks around coldstorage.py (raw interface, like the other MRStash plugins).

Reads one JSON object from stdin, loads this plugin's settings through GraphQL, runs the task and writes
assets/coldstorage_status.json for the UI. That file holds counts, local paths and errors only: never the
key, never object ids (they'd tie the opaque names in the storage to the original ones).
"""
import json
import os
import sys
import time
import urllib.error
import urllib.request

PLUGIN_ID = "MRStashColdStorage"
PLUGIN_DIR = os.path.dirname(os.path.abspath(sys.argv[0] if __name__ == "__main__" else __file__))
sys.path.insert(0, PLUGIN_DIR)
import coldstorage  # noqa: E402

ASSETS_DIR = os.path.join(PLUGIN_DIR, "assets")
STATUS_FILE = "coldstorage_status.json"
SESSION_COOKIE = None

# task name (as in the .yml) -> engine mode
MODES = {
    "preview": "preview", "Preview sync": "preview",
    "sync": "sync", "Sync with storage": "sync",
    "upload": "upload", "Upload to storage": "upload",
    "download": "download", "Download from storage": "download",
    "check": "check", "Check storage": "check",
    "verify": "verify", "Verify stored files": "verify",
    "cleanup": "cleanup", "Clean up storage": "cleanup",
}


# Stash only shows stderr in its log (stdout is the plugin's result), and reads
# the level from a \x01<level>\x02 prefix: t(race), d(ebug), i(nfo), w(arn), e(rror), p(rogress)
def log(msg, level="i"):
    sys.stderr.write(f"\x01{level}\x02{msg}\n")
    sys.stderr.flush()


def graphql_query(url, apikey, query, variables=None):
    headers = {"Content-Type": "application/json"}
    if apikey:
        headers["ApiKey"] = apikey
    elif SESSION_COOKIE:
        headers["Cookie"] = SESSION_COOKIE
    data = json.dumps({"query": query, "variables": variables or {}}).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req) as response:
            body = json.loads(response.read().decode("utf-8"))
            if "errors" in body:
                log(f"GraphQL errors: {body['errors']}", "e")
            return body
    except urllib.error.URLError as e:
        log(f"GraphQL request failed: {e}", "e")
        return {}


def settings_to_cfg(raw):
    """This plugin's Stash settings as the engine's cfg. Stash leaves unset settings out and sends
    BOOLEANs as true/false, so every default here is what an unset setting means."""
    raw = raw or {}

    def s(k):
        return str(raw.get(k) or "").strip()

    return {
        "local_dir": s("local_dir"),
        "storage_path": s("storage_path"),
        "zfs_dataset": s("zfs_dataset"),
        "key_file": s("key_file"),
        "zfs_manage": bool(raw.get("zfs_manage")),
        "zfs_keep_unlocked": bool(raw.get("zfs_keep_unlocked")),
        "zfs_command": s("zfs_command") or "zfs",
        "compression": s("compression") or "gzip",
        "compression_level": s("compression_level"),
        "skip_verify": bool(raw.get("skip_verify")),
        "no_scan_after_download": bool(raw.get("no_scan_after_download")),
    }


class Status:
    """assets/coldstorage_status.json, rewritten at most twice a second while a task runs."""

    def __init__(self, mode):
        self.path = os.path.join(ASSETS_DIR, STATUS_FILE)
        self.data = {"state": "running", "mode": mode, "started_at": int(time.time()), "pid": os.getpid(),
                     "done": 0, "total": 0, "message": "starting"}
        self.last = 0
        self.write(force=True)

    def write(self, force=False):
        now = time.monotonic()
        if not force and now - self.last < 0.5:
            return
        self.last = now
        self.data["updated_at"] = int(time.time())
        os.makedirs(ASSETS_DIR, exist_ok=True)
        tmp = self.path + ".part"
        with open(tmp, "w") as f:
            json.dump(self.data, f)
        os.replace(tmp, self.path)

    def progress(self, done, total, msg):
        self.data.update(done=done, total=total, message=msg)
        if total:
            log(f"{min(max(done / total, 0), 1):.3f}", "p")
        self.write()

    def finish(self, state, **extra):
        self.data.update(state=state, finished_at=int(time.time()), **extra)
        self.write(force=True)


def run_task(mode, cfg, url=None, apikey=None):
    status = Status(mode)
    try:
        summary = coldstorage.run(cfg, mode, log=log, progress=status.progress,
                                  forbidden_dirs=[PLUGIN_DIR])
    except coldstorage.ColdStorageError as e:
        log(str(e), "e")
        status.finish("error", error=str(e))
        return 1
    except Exception as e:  # unexpected: keep the UI from showing "running" forever
        log(f"{type(e).__name__}: {e}", "e")
        status.finish("error", error=f"{type(e).__name__}: {e}")
        raise

    if summary.get("downloaded") and url and not cfg.get("no_scan_after_download"):
        res = graphql_query(url, apikey, "mutation($paths: [String!]) { metadataScan(input: {paths: $paths}) }",
                            {"paths": [summary["local_dir"]]})
        if (res.get("data") or {}).get("metadataScan"):
            log(f"Started a Stash scan of {summary['local_dir']} for the restored files")
            summary["scan_started"] = True

    failed = bool(summary.get("errors") or summary.get("damaged"))
    status.finish("done_with_errors" if failed else "done", summary=summary)
    log(describe(summary))
    return 1 if failed else 0


def describe(s):
    mode = s["mode"]
    if mode == "preview":
        return (f"Preview: {s['upload']} to upload, {s['download']} to download, {s['same']} in sync, "
                f"{s['kept_cold']} kept in storage only, {s['skipped']} skipped")
    if mode in ("sync", "upload", "download"):
        return (f"{mode}: uploaded {s['uploaded']}, downloaded {s['downloaded']}, {s['same']} already in sync, "
                f"{s['kept_cold']} kept in storage only, {len(s.get('errors') or [])} errors. "
                f"Storage holds {s['stored_files']} files")
    return f"{mode}: {s['stored_files']} files in storage, {s.get('orphans', 0)} unreferenced objects"


def main():
    raw = sys.stdin.read()
    if not raw.strip():
        log("stdin is empty.", "e")
        sys.exit(1)
    input_data = json.loads(raw)
    sc = input_data.get("server_connection", {})
    scheme = sc.get("Scheme", "http")
    port = sc.get("Port", 9999)
    apikey = sc.get("ApiKey", "")

    global SESSION_COOKIE, PLUGIN_DIR, ASSETS_DIR
    if not apikey:
        cookie = sc.get("SessionCookie", {}) or {}
        if cookie.get("Value"):
            SESSION_COOKIE = f"{cookie.get('Name', 'session')}={cookie['Value']}"
    if sc.get("PluginDir"):
        PLUGIN_DIR = sc["PluginDir"]
        ASSETS_DIR = os.path.join(PLUGIN_DIR, "assets")

    url = f"{scheme}://localhost:{port}/graphql"
    raw_args = input_data.get("args", {}) or {}
    task = raw_args.get("mode", "") if isinstance(raw_args, dict) else ""
    mode = MODES.get(task)
    if not mode:
        log(f"Unknown task: {task!r}", "e")
        sys.exit(1)

    config_res = graphql_query(url, apikey, "query { configuration { plugins } }")
    plugins_config = ((config_res.get("data") or {}).get("configuration") or {}).get("plugins") or {}
    cfg = settings_to_cfg(plugins_config.get(PLUGIN_ID))
    sys.exit(run_task(mode, cfg, url, apikey))


if __name__ == "__main__":
    main()

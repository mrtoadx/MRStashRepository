"""MRStash Cold Storage: Stash plugin tasks around coldstorage.py (raw interface, like the other MRStash plugins).

Reads one JSON object from stdin, loads this plugin's settings through GraphQL, runs the task and writes
assets/coldstorage_status.json for the UI. That file holds counts, local paths and errors only: never the
key, never object ids (they'd tie the opaque names in the storage to the original ones).

The Cold Storage window's form talks to the modes in OPERATIONS through runPluginOperation, which answers at once:
settings, save, test and restore_key. The NAS password arrives there and goes straight into a 0600 file in
<Stash's config folder>/mrstash-coldstorage/, next to the key the plugin makes for a NAS. It never goes into Stash's
settings (every Stash session can read those), and no answer, status or log line holds it.
"""
import json
import os
import secrets
import sys
import time
import urllib.error
import urllib.request

PLUGIN_ID = "MRStashColdStorage"
PLUGIN_DIR = os.path.dirname(os.path.abspath(sys.argv[0] if __name__ == "__main__" else __file__))
sys.path.insert(0, PLUGIN_DIR)
import coldcrypt  # noqa: E402
import coldstorage  # noqa: E402
import smbnas  # noqa: E402

ASSETS_DIR = os.path.join(PLUGIN_DIR, "assets")
STATUS_FILE = "coldstorage_status.json"
SESSION_COOKIE = None
PRIVATE_DIR = None          # <Stash's config folder>/mrstash-coldstorage, set in main()
PASSWORD_FILE, KEY_FILE = "nas.password", "coldstorage.key"

TEXT_SETTINGS = ("nas_path", "nas_user", "local_dir", "storage_path", "zfs_dataset", "key_file", "zfs_command",
                 "compression", "compression_level")
BOOL_SETTINGS = ("zfs_manage", "zfs_keep_unlocked", "skip_verify", "no_scan_after_download")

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
        "nas_path": s("nas_path"),
        "nas_user": s("nas_user"),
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


# ── The NAS password and key ───────────────────────────────────────────────────

def private_path(name):
    if not PRIVATE_DIR:
        raise coldstorage.ColdStorageError("Stash didn't say where its config folder is")
    return os.path.join(PRIVATE_DIR, name)


def write_private(name, data):
    path = private_path(name)
    os.makedirs(PRIVATE_DIR, mode=0o700, exist_ok=True)
    tmp = f"{path}.{secrets.token_hex(4)}.tmp"
    with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def read_private(name):
    try:
        with open(private_path(name), "rb") as f:
            return f.read()
    except FileNotFoundError:
        return b""


def with_secrets(cfg):
    """cfg for the engine: a NAS gets its saved password, and the plugin's own key unless Key file is set."""
    if not cfg.get("nas_path"):
        return cfg
    return dict(cfg, nas_password=read_private(PASSWORD_FILE).decode("utf-8"),
                key_file=cfg["key_file"] or private_path(KEY_FILE))


# ── The form (runPluginOperation) ──────────────────────────────────────────────

def public_settings(cfg):
    """What the form shows: never the password or the key, only whether they're set."""
    return {"settings": cfg, "password_set": bool(read_private(PASSWORD_FILE)),
            "key_set": bool(read_private(KEY_FILE)), "own_key_file": bool(cfg["key_file"])}


def save_settings(args, raw, store):
    """The form's fields -> Stash's plugin settings (through `store`), the password file, and at the first NAS setup
    a new key. `raw` is what Stash has now: settings the form doesn't send stay as they are."""
    err = coldstorage.ColdStorageError
    new, form = dict(raw or {}), args.get("settings")
    if not isinstance(form, dict):
        raise err("nothing to save")
    for k in TEXT_SETTINGS:
        if k in form:
            v = str(form[k] or "").strip()
            if len(v) > 1000 or any(ord(c) < 32 for c in v):
                raise err(f"{k} isn't valid")
            new[k] = v
    for k in BOOL_SETTINGS:
        if k in form:
            new[k] = form[k] is True
    cfg = settings_to_cfg(new)
    if cfg["nas_path"]:
        try:
            smbnas.parse_path(cfg["nas_path"])
        except ValueError as e:
            raise err(str(e)) from None
        if not cfg["nas_user"]:
            raise err("enter the NAS user name")
    elif not cfg["zfs_dataset"] and not cfg["storage_path"]:
        raise err("enter the NAS network path first")
    if not os.path.isabs(cfg["local_dir"]):
        raise err("enter the folder to store: its full path, as Stash sees it")
    if not os.path.isdir(cfg["local_dir"]):
        raise err(f"Stash can't see a folder {cfg['local_dir']}")
    if cfg["compression_level"] and not cfg["compression_level"].isdigit():
        raise err("the compression level must be a number")
    password = args.get("password")
    if password is not None and (not isinstance(password, str) or len(password) > 256 or "\n" in password):
        raise err("the password isn't valid")
    if cfg["nas_path"] and not password and not read_private(PASSWORD_FILE):
        raise err("enter the NAS password")

    code = None
    if cfg["nas_path"] and not cfg["key_file"] and not read_private(KEY_FILE):
        master = coldcrypt.new_master()
        write_private(KEY_FILE, master)
        code = coldcrypt.recovery_code(master)
    if password:
        write_private(PASSWORD_FILE, password.encode("utf-8"))
    out = public_settings(cfg)
    if code:
        out["recovery_code"] = code      # this answer only: the window shows it once
    try:
        store(new)
    except Exception:
        if code:
            os.unlink(private_path(KEY_FILE))    # its code was never shown
        raise
    return out


def restore_key(args, cfg):
    """The NAS key from its recovery code. Another key is only replaced with replace: true, and kept as a file."""
    try:
        master = coldcrypt.parse_recovery(args.get("recovery_code"))
    except ValueError as e:
        raise coldstorage.ColdStorageError(str(e)) from None
    old = read_private(KEY_FILE)
    if old and old != master:
        if args.get("replace") is not True:
            return {"confirm": "Cold storage has another key now. Replace it with the restored one?"}
        write_private(f"{KEY_FILE}.replaced-{time.strftime('%Y%m%d-%H%M%S')}", old)
    write_private(KEY_FILE, master)
    return public_settings(cfg)


def save_to_stash(url, apikey):
    def store(values):
        res = graphql_query(url, apikey, "mutation($id: ID!, $input: Map!) { configurePlugin(plugin_id: $id, input: $input) }",
                            {"id": PLUGIN_ID, "input": values})
        if (res.get("data") or {}).get("configurePlugin") is None:
            raise coldstorage.ColdStorageError("Stash didn't save the settings (see its log)")
    return store


OPERATIONS = ("settings", "save", "test", "restore_key")


def operate(mode, args, raw, store):
    cfg = settings_to_cfg(raw)
    if mode == "save":
        return save_settings(args, raw, store)
    if mode == "restore_key":
        return restore_key(args, cfg)
    if mode == "test":
        if not cfg["nas_path"]:
            raise coldstorage.ColdStorageError("enter the NAS network path first")
        return coldstorage.test_nas(with_secrets(cfg))
    return public_settings(cfg)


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
        summary = coldstorage.run(with_secrets(cfg), mode, log=log, progress=status.progress,
                                  forbidden_dirs=[PLUGIN_DIR])
    except (coldstorage.ColdStorageError, smbnas.NasError) as e:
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

    global SESSION_COOKIE, PLUGIN_DIR, ASSETS_DIR, PRIVATE_DIR
    if not apikey:
        cookie = sc.get("SessionCookie", {}) or {}
        if cookie.get("Value"):
            SESSION_COOKIE = f"{cookie.get('Name', 'session')}={cookie['Value']}"
    if sc.get("PluginDir"):
        PLUGIN_DIR = sc["PluginDir"]
        ASSETS_DIR = os.path.join(PLUGIN_DIR, "assets")
    if sc.get("Dir"):
        PRIVATE_DIR = os.path.join(os.path.abspath(sc["Dir"]), "mrstash-coldstorage")

    url = f"{scheme}://localhost:{port}/graphql"
    raw_args = input_data.get("args", {}) or {}
    task = raw_args.get("mode", "") if isinstance(raw_args, dict) else ""
    mode = MODES.get(task)
    if not mode and task not in OPERATIONS:
        log(f"Unknown task: {task!r}", "e")
        sys.exit(1)

    config_res = graphql_query(url, apikey, "query { configuration { plugins } }")
    plugins_config = ((config_res.get("data") or {}).get("configuration") or {}).get("plugins") or {}
    raw_settings = plugins_config.get(PLUGIN_ID)
    if task in OPERATIONS:
        try:
            if not config_res.get("data"):     # saving over settings we couldn't read would lose them
                raise coldstorage.ColdStorageError("couldn't read the settings from Stash (see its log)")
            out = operate(task, raw_args, raw_settings, save_to_stash(url, apikey))
        except (coldstorage.ColdStorageError, OSError) as e:
            out = {"error": str(e)}            # as a value: the window shows it on the form
        print(json.dumps({"output": out}))
        return
    cfg = settings_to_cfg(raw_settings)
    sys.exit(run_task(mode, cfg, url, apikey))


if __name__ == "__main__":
    main()

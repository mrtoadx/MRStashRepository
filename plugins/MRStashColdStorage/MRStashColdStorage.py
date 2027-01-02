"""MRStash Cold Storage: Stash plugin tasks around coldstorage.py (raw interface, like the other MRStash plugins).

Reads one JSON object from stdin, loads this plugin's settings through GraphQL, runs the task and writes
assets/coldstorage_status.json for the UI. That file holds counts, local paths and errors only: never the
key, never object ids (they'd tie the opaque names in the storage to the original ones).

The Cold Storage window's form talks to the modes in OPERATIONS through runPluginOperation, which answers at once:
settings, save, test, restore_key, folders (the folder browser), folder (edit the list of folders to store), folder_status
(the list with each folder's sync status; MRStashDeviceAuth passes it and the two before it on to the phone apps), and for the Compare view compare_rows (one page of the
last comparison) and compare_prepare (a selection made in it, for the apply_selection task). The comparison itself, the
hashes it needed and the selections are 0600 files next to the password: full path lists never go into assets/. The NAS password arrives there and goes straight into a 0600 file in
<Stash's config folder>/mrstash-coldstorage/, next to the key the plugin makes for a NAS. It never goes into Stash's
settings (every Stash session can read those), and no answer, status or log line holds it.
"""
import json
import os
import re
import secrets
import sys
import time
import urllib.error
import urllib.request

PLUGIN_ID = "MRStashColdStorage"
PLUGIN_DIR = os.path.dirname(os.path.abspath(sys.argv[0] if __name__ == "__main__" else __file__))
sys.path.insert(0, PLUGIN_DIR)
import coldcrypt  # noqa: E402
import colddelta  # noqa: E402
import coldstorage  # noqa: E402
import smbnas  # noqa: E402

ASSETS_DIR = os.path.join(PLUGIN_DIR, "assets")
STATUS_FILE = "coldstorage_status.json"
SESSION_COOKIE = None
PRIVATE_DIR = None          # <Stash's config folder>/mrstash-coldstorage, set in main()
PASSWORD_FILE, KEY_FILE = "nas.password", "coldstorage.key"

TEXT_SETTINGS = ("nas_path", "nas_user", "storage_path", "zfs_dataset", "key_file", "zfs_command",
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
    "compare": "compare", "Compare with storage": "compare",
}
FOLDERS = "folders"             # setting: the folders to store, JSON [{"name", "path", "on"}]
APPLY = "apply_selection"       # the task behind the Compare view's buttons: args token, confirmed, drive_ok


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

    folders = parse_folders(raw)
    first = os.path.normpath(s("local_dir")) if s("local_dir") else ""
    return {
        "nas_path": s("nas_path"),
        "nas_user": s("nas_user"),
        "folders": folders,
        # whose files a storage from before folders had names holds: local_dir is the one folder versions up to 1.3 had
        "owner": next((f["name"] for f in folders if f["path"] == first), None) if first else "",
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


# ── The folders to store ───────────────────────────────────────────────────────
# Kept in Stash's settings as JSON text. A folder's name is the start of its files' paths in the storage, so it never
# changes; its path can (another mount, a moved folder). What the storage holds per folder is remembered from the last
# run or connection test in STORED_FILE, so the window can show it, and offer folders that aren't in the list.

STORED_FILE = "stored.json"
SYNC_FILE = "folder_status.json"        # what the last runs did and found, per folder: see remember_runs


def parse_folders(raw):
    """[{"name", "path", "on"}]. Without a list yet: the single folder of versions up to 1.3."""
    text = raw.get(FOLDERS)
    if not text:
        old = str(raw.get("local_dir") or "").strip()
        return [{"name": free_name(old, ()), "path": os.path.normpath(old), "on": True}] if old else []
    try:
        given = json.loads(text)
        return [{"name": str(f["name"]), "path": str(f["path"]), "on": f.get("on") is not False} for f in given]
    except (ValueError, TypeError, KeyError, AttributeError):
        raise coldstorage.ColdStorageError("the list of folders in Stash's settings is damaged") from None


def free_name(path, taken):
    """A name for a folder that no other one has: its own, or with a number."""
    base = "".join(c for c in os.path.basename(path.rstrip("/\\")) if ord(c) >= 32 and c not in "/\\").strip()[:80]
    base, taken = base if base.strip(".") else "folder", {t.casefold() for t in taken}
    name, n = base, 2
    while name.casefold() in taken:
        name, n = f"{base} {n}", n + 1
    return name


def stored_folders():
    """{name: {"name", "files", "bytes", "compressed", "path"}} as the storage had it last time; path: where a folder in
    it was on this machine, if it ever was. One folder without a name: from a version up to 1.3."""
    return {f["name"]: f for f in colddelta.read_json(private_path(STORED_FILE)).get("folders") or []}


def remember_stored(found, cfg):
    """Keep what a run or a test said about the storage."""
    if not PRIVATE_DIR or found is None:
        return
    old, paths = stored_folders(), {f["name"]: f["path"] for f in cfg["folders"]}
    rows = [dict(f, path=paths.get(f["name"]) or old.get(f["name"], {}).get("path")) for f in found]
    data = {"at": int(time.time()), "storage": storage_id(cfg), "folders": rows}
    write_private(STORED_FILE, json.dumps(data).encode())


def folder_list(cfg):
    """What the window shows: the folders in the list, and those only the storage knows (`others`)."""
    data = colddelta.read_json(private_path(STORED_FILE)) if PRIVATE_DIR else {}
    same = data.get("storage") == (storage_id(cfg))
    stored = {f["name"]: f for f in data.get("folders") or []} if same else {}
    if "" in stored and cfg["folders"]:          # not rewritten with names yet
        name = cfg["owner"] or (cfg["folders"][0]["name"] if cfg["owner"] == "" and len(cfg["folders"]) == 1 else "")
        stored[name] = dict(stored.pop(""), name=name)
    listed, runs, run = [], remembered_runs(cfg), last_run()
    for f in cfg["folders"]:
        row = dict(f, here=os.path.isdir(f["path"]))
        row["sync"] = folder_sync(row, runs.get(f["name"]) or {}, run)
        if same:
            known = stored.pop(f["name"], {})
            row.update({k: known.get(k, 0) for k in ("files", "bytes", "compressed")})
        listed.append(row)
    return {"folders": listed, "others": list(stored.values()), "stored_at": data.get("at") if same else None}


# ── Each folder's sync status ──────────────────────────────────────────────────
# The status file is about the last run as a whole. What a run did and found per folder is kept in SYNC_FILE, and
# folder_sync puts it together with the run that's going on now.

INTERRUPTED = "the run was stopped before it finished"


def storage_id(cfg):
    return cfg["nas_path"] or cfg["storage_path"] or cfg["zfs_dataset"]


def remembered_runs(cfg):
    """{folder name: what remember_runs kept}, when it's about the storage that's set now."""
    data = colddelta.read_json(private_path(SYNC_FILE)) if PRIVATE_DIR else {}
    return data.get("folders") or {} if data.get("storage") == storage_id(cfg) else {}


def remember_runs(cfg, run, per_folder=None, error=None):
    """Keep what a run did and found, per folder. run: the Status data; per_folder: from the engine's summary, or None
    when the run failed as a whole (error). A run also looks at folders it isn't about: of those only the states count."""
    if not PRIVATE_DIR:
        return
    old, now, rows, mode = remembered_runs(cfg), int(time.time()), {}, run["mode"]
    for f in cfg["folders"]:
        name, found = f["name"], (per_folder or {}).get(f["name"])
        row = dict(old.get(name) or {})
        if row.get("path") != f["path"]:        # somewhere else now: what was found there says nothing about here
            row = {"path": f["path"], "last_sync": row.get("last_sync")}
        if found and found["states"] is not None:
            row.update(checked_at=now, states=found["states"], empty=found["empty"])
        if name in run["folders"]:
            last = {"mode": mode, "state": "done", "finished_at": now, "uploaded": 0, "downloaded": 0, "errors": 0,
                    "error": None, "error_detail": []}
            if not found:
                last.update(state="error", error=error)
            else:
                last.update({k: found[k] for k in ("uploaded", "downloaded", "errors", "error_detail")})
                if found["offline"]:
                    last.update(state="error", error="the folder wasn't there; is a drive not mounted?")
                elif not found["complete"]:
                    last.update(state="error", error="the run stopped before every file of this folder was done")
                elif found["errors"]:
                    last["state"] = "done_with_errors"
                elif mode in ("sync", "upload", "download") and not found["empty"]:
                    row["last_sync"] = {"at": now, "mode": mode}
            row["last_run"] = last
        rows[name] = row
    write_private(SYNC_FILE, json.dumps({"storage": storage_id(cfg), "folders": rows}).encode())


def process_start(pid):
    """When a process started (clock ticks), so a later one with the same pid isn't taken for it. None: can't tell,
    or there's no such process."""
    try:
        with open(f"/proc/{int(pid)}/stat") as f:
            return int(f.read().rpartition(")")[2].split()[19])
    except (OSError, ValueError, TypeError, IndexError):
        return None


def last_run():
    """The last run of any task, from the status file; None before the first. A run whose process is gone (cancelled in
    Stash, a restart) is "interrupted", though the file still says running."""
    st = colddelta.read_json(os.path.join(ASSETS_DIR, STATUS_FILE))
    if not st.get("state"):
        return None
    out = {k: st.get(k) for k in ("state", "mode", "started_at", "updated_at", "finished_at", "done", "total", "message", "error")}
    out.update(folders=st.get("folders") or [], by_folder=st.get("by_folder") or {},
               damaged=len((st.get("summary") or {}).get("damaged") or []))
    if st["state"] == "running":
        alive = process_start(st.get("pid")) == st["pid_start"] if st.get("pid_start") else \
            time.time() - (st.get("updated_at") or 0) < 600
        if not alive:
            out.update(state="interrupted", finished_at=st.get("updated_at"), error=INTERRUPTED)
    return out


def folder_sync(f, known, run):
    """One folder's sync status. state, the first that applies: running; offline (the folder isn't there); error (the last
    run that was about it failed, or some of its files did); empty (though files are stored from it: a sync leaves it
    alone); not_checked (since it was added or moved); pending (the next sync has something to do); attention (files a
    sync leaves alone: conflicts, and what can't be checked); in_sync. The numbers are from checked_at: what changed in
    the folder after that isn't known."""
    same = known.get("path") == f["path"]
    last, states = known.get("last_run") if same else None, known.get("states") if same else None
    mine = run if run and f["name"] in run["folders"] else None
    if mine and mine["state"] == "interrupted":
        last = {"mode": mine["mode"], "state": "interrupted", "finished_at": mine["finished_at"], "uploaded": None,
                "downloaded": None, "errors": 0, "error": mine["error"], "error_detail": []}

    def count(*names):
        found = [states[s] for s in names if s in states]
        return {k: sum(c[k] for c in found) for k in ("files", "bytes")}

    out = {"state": None, "progress": None, "checked_at": known.get("checked_at") if same else None, "counts": None,
           "last_sync": known.get("last_sync"), "last_run": last}
    if states is not None:
        out["counts"] = {"in_sync": count("in_sync"), "to_upload": count("new_here", "changed_here"),
                         "to_download": count("newer_there", "storage_new", "unknown"), "moved": count("moved"),
                         "storage_only": count("deleted", "kept"), "attention": count("conflict", "moved_there", "blocked")}
    todo = out["counts"] or {}
    if mine and mine["state"] == "running":
        out["state"], out["progress"] = "running", mine["by_folder"].get(f["name"])
    elif not f["here"]:
        out["state"] = "offline"
    elif last and last["state"] != "done":
        out["state"] = "error"
    elif same and known.get("empty"):
        out["state"] = "empty"
    elif states is None:
        out["state"] = "not_checked"
    elif any(todo[k]["files"] for k in ("to_upload", "to_download", "moved")):
        out["state"] = "pending"
    else:
        out["state"] = "attention" if todo["attention"]["files"] else "in_sync"
    return out


def folder_status(cfg):
    """The list with each folder's sync status, the storage and the last run, for the phone apps. Says where the storage is
    and whether it's set up, but not the login, the key file or the ZFS command."""
    nas = bool(cfg["nas_path"])
    run = last_run()
    return dict(folder_list(cfg), run=run and {k: v for k, v in run.items() if k != "by_folder"}, storage={
        "kind": "nas" if nas else "zfs" if cfg["zfs_dataset"] else "folder" if cfg["storage_path"] else None,
        "name": cfg["nas_path"] or cfg["zfs_dataset"] or cfg["storage_path"] or None,
        "configured": bool(read_private(PASSWORD_FILE) if nas else storage_id(cfg))})


def edit_folder(args, raw, store):
    """One change to the list, saved at once. args.do: add (path; name: one of `others`, to connect the folder to the
    files already stored under that name), path (name, path: it's somewhere else now), switch (name, on), remove (name:
    its files stay, here and in the storage)."""
    err, cfg, do = coldstorage.ColdStorageError, settings_to_cfg(raw), args.get("do")
    folders, name, path = cfg["folders"], args.get("name"), args.get("path")
    raw, mine = dict(raw or {}), next((f for f in folders if f["name"] == name), None)
    if do != "add" and not mine:
        raise err("that folder isn't in the list any more")
    if do in ("add", "path"):
        if not isinstance(path, str) or not os.path.isabs(path.strip()) or len(path) > 1000 or not usable_name(path):
            raise err("enter the folder's full path, as Stash sees it")
        path = os.path.normpath(path.strip())
        if not os.path.isdir(path):
            raise err(f"Stash can't see a folder {path}")
        if not cfg["nas_path"] and cfg["storage_path"] and (coldstorage._inside(path, cfg["storage_path"]) or
                                                            coldstorage._inside(cfg["storage_path"], path)):
            raise err("the storage folder and a folder to store must not contain each other")
    if do == "add":
        others = {f["name"]: f for f in folder_list(cfg)["others"]}
        if name is None:             # a folder that was in the list before gets its stored files back
            name = next((n for n, f in others.items() if n and f.get("path") == path), None)
        elif name not in others:
            raise err("the storage has no files of that folder")
        mine = {"name": name or free_name(path, [f["name"] for f in folders] + list(others)), "path": path, "on": True}
        if name == "":               # the one folder of an earlier version
            raw["local_dir"] = path
        folders = folders + [mine]
    elif do == "path":
        if cfg["owner"] == name:
            raw["local_dir"] = path
        mine["path"] = path
    elif do == "switch":
        if not isinstance(args.get("on"), bool):
            raise err("say whether the folder is on or off")
        mine["on"] = args["on"]
    elif do == "remove":
        folders = [f for f in folders if f is not mine]
    else:
        raise err("unknown change")
    colddelta.Roots([(f["name"], f["path"]) for f in folders])       # refuses folders inside each other
    raw[FOLDERS] = json.dumps(folders) if folders else "[]"
    store(raw)
    return dict(folder_list(settings_to_cfg(raw)), name=mine["name"])


# ── The NAS password and key ───────────────────────────────────────────────────

def private_path(name):
    if not PRIVATE_DIR:
        raise coldstorage.ColdStorageError("Stash didn't say where its config folder is")
    return os.path.join(PRIVATE_DIR, name)


def write_private(name, data):
    path = private_path(name)
    os.makedirs(PRIVATE_DIR, mode=0o700, exist_ok=True)
    colddelta.write_private_file(path, data)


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


# ── The Compare view (runPluginOperation) ──────────────────────────────────────

REPORT_FILE, HASH_FILE, SELECTION = "compare.json", "hashes.json", "selection-{}.json"
TOKEN = re.compile(r"[0-9a-f]{32}")
MAX_PAGE, SELECTION_S = 200, 24 * 3600
ROW_FIELDS = ("path", "from", "state", "size", "stored_size", "mtime", "since", "kept", "why")


def with_report(cfg):
    """cfg for the engine: where the comparison and the hashes of moved files are kept."""
    if not PRIVATE_DIR:
        return cfg
    os.makedirs(PRIVATE_DIR, mode=0o700, exist_ok=True)
    return dict(cfg, report_file=private_path(REPORT_FILE), hash_cache=private_path(HASH_FILE))


def load_report(cfg):
    """The last comparison, or None when there is none for these folders."""
    report = colddelta.Report.load(private_path(REPORT_FILE))
    if report and report.data.get("folders") == {f["name"]: os.path.realpath(f["path"]) for f in cfg["folders"]}:
        return report
    return None


def query(args):
    """The filter in args -> keyword arguments for Report.select."""
    err = coldstorage.ColdStorageError
    states, search, folder = args.get("states"), args.get("search") or "", args.get("folder")
    if states is not None and (not isinstance(states, list) or any(s not in colddelta.STATES for s in states)):
        raise err("unknown state")
    if not isinstance(search, str) or len(search) > 1000:
        raise err("that search isn't valid")
    if folder is not None and not isinstance(folder, str):
        raise err("that folder isn't valid")
    return {"states": states, "search": search, "folder": folder}


def whole(value, default=0):
    return value if isinstance(value, int) and not isinstance(value, bool) else \
        int(value) if isinstance(value, float) and value.is_integer() else default


def compare_rows(args, cfg):
    """One page of the comparison."""
    report = load_report(cfg)
    if not report:
        return {"report": None}
    ids = report.select(**query(args), sort=args.get("sort") or "path", desc=args.get("desc") is True)
    size = min(max(whole(args.get("page_size"), 100), 1), MAX_PAGE)
    page = min(max(whole(args.get("page")), 0), max(0, (len(ids) - 1) // size))
    rows = [dict({k: report.rows[i][k] for k in ROW_FIELDS if k in report.rows[i]}, id=i)
            for i in ids[page * size:(page + 1) * size]]
    return {"report": report.data["id"], "at": report.data["at"],
            "folders": sorted({report.folder(r["path"]) for r in report.rows} | set(report.data["folders"]), key=str.casefold),
            "storage": report.data["storage"], "warnings": report.data["warnings"][:50],
            "linked": report.data["linked"][:50], "unreadable": report.data["unreadable"][:50],
            "history_known": report.data["history_known"], "counts": report.counts(args.get("folder")), "total": len(ids),
            "total_bytes": sum(report.rows[i]["size"] for i in ids), "page": page, "page_size": size, "rows": rows}


def compare_prepare(args, cfg):
    """Store a selection for the apply_selection task. Selected are the rows in ids, or with all: true everything the
    filter matches but the rows in except. Answers what the window asks the user to confirm."""
    err, report = coldstorage.ColdStorageError, load_report(cfg)
    if not report or report.data["id"] != args.get("report"):
        raise err("the comparison was refreshed in the meantime; select the files again")

    def rows(name):
        given = args.get(name) or []
        ids = {whole(i, -1) for i in given} if isinstance(given, list) else {-1}
        if any(not 0 <= i < len(report.rows) for i in ids):
            raise err("that selection isn't valid")
        return ids

    ids = set(report.select(**query(args))) - rows("except") if args.get("all") is True else rows("ids")
    chosen = report.selection(args.get("action"), ids)
    out = {k: chosen[k] for k in ("action", "files", "bytes", "ignored", "unknown", "warnings")}
    if chosen["files"]:
        drop_selections(SELECTION_S)
        out["token"] = secrets.token_hex(16)
        write_private(SELECTION.format(out["token"]), json.dumps(chosen).encode())
    return out


def take_selection(token):
    """A prepared selection, once: its file is deleted."""
    if not isinstance(token, str) or not TOKEN.fullmatch(token):
        raise coldstorage.ColdStorageError("nothing was selected: use the Compare view in the Cold Storage window")
    path = private_path(SELECTION.format(token))
    chosen = colddelta.read_json(path)
    if not chosen:
        raise coldstorage.ColdStorageError("that selection was used already or is too old; select the files again")
    os.unlink(path)
    return chosen


def drop_selections(older_than):
    """Delete selections that were prepared and never run."""
    for name in os.listdir(PRIVATE_DIR):
        if name.startswith("selection-") and TOKEN.fullmatch(name[len("selection-"):-len(".json")]):
            path = private_path(name)
            try:
                if time.time() - os.path.getmtime(path) > older_than:
                    os.unlink(path)
            except FileNotFoundError:
                pass


# ── The form (runPluginOperation) ──────────────────────────────────────────────

def public_settings(cfg):
    """What the form shows: never the password or the key, only whether they're set."""
    return {**folder_list(cfg), "settings": {k: v for k, v in cfg.items() if k not in (FOLDERS, "owner")}, "password_set": bool(read_private(PASSWORD_FILE)),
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


# ── The folder browser ─────────────────────────────────────────────────────────
# Listed here and not with Stash's `directory` query: that one answers a path that isn't a folder as if it were an
# empty one (or with the folders that start like it), so the window couldn't tell what can be picked.

MAX_FOLDERS = 2000


def usable_name(name):
    """Can this folder name go through the form? Control characters and names that aren't UTF-8 can't."""
    try:
        name.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return not any(ord(c) < 32 for c in name)


def list_folders(path):
    """The folders in `path`, as this machine (the one the tasks run on) sees them. When it can't be listed: those of
    the nearest folder above it that can, and a `note` saying why."""
    path, root = str(path or "").strip(), os.path.abspath(os.sep)
    note = None
    if len(path) > 1000 or not usable_name(path):
        path, note = root, "That path isn't valid."
    elif path and not os.path.isabs(path):
        path, note = root, "Enter a full path, as Stash sees it."
    path = os.path.normpath(path or root)
    while True:
        try:
            with os.scandir(path) as entries:
                names = [e.name for e in entries if usable_name(e.name) and is_folder(e)]
            break
        except OSError as e:
            if not note:
                note = (f"Stash isn't allowed to open {path}" if isinstance(e, PermissionError) else
                        f"{path} isn't a folder" if isinstance(e, NotADirectoryError) else
                        f"Stash can't see a folder {path}" if isinstance(e, FileNotFoundError) else
                        f"Can't open {path}: {e.strerror or e}")
            above = os.path.dirname(path)
            if above == path:
                raise
            path = above
    names.sort(key=lambda n: (n.startswith("."), n.casefold(), n))
    above = os.path.dirname(path)
    return {"path": path, "parent": None if above == path else above, "note": note,
            "folders": [{"name": n, "path": os.path.join(path, n)} for n in names[:MAX_FOLDERS]],
            "more": max(0, len(names) - MAX_FOLDERS)}


def is_folder(entry):
    try:
        return entry.is_dir()        # follows links, as the sync does for the folder it's given
    except OSError:
        return False


OPERATIONS = ("settings", "save", "test", "restore_key", "folders", "folder", "folder_status", "compare_rows", "compare_prepare")


def operate(mode, args, raw, store):
    cfg = settings_to_cfg(raw)
    if mode == "save":
        return save_settings(args, raw, store)
    if mode == "folder":
        return edit_folder(args, raw, store)
    if mode == "folder_status":
        return folder_status(cfg)
    if mode == "restore_key":
        return restore_key(args, cfg)
    if mode == "compare_rows":
        return compare_rows(args, cfg)
    if mode == "compare_prepare":
        return compare_prepare(args, cfg)
    if mode == "test":
        if not cfg["nas_path"]:
            raise coldstorage.ColdStorageError("enter the NAS network path first")
        found = coldstorage.test_nas(with_secrets(cfg))
        remember_stored(found.pop("stored_folders"), cfg)
        return dict(found, **folder_list(cfg))
    return public_settings(cfg)


class Status:
    """assets/coldstorage_status.json, rewritten at most twice a second while a task runs."""

    def __init__(self, mode):
        self.path = os.path.join(ASSETS_DIR, STATUS_FILE)
        self.data = {"state": "running", "mode": mode, "started_at": int(time.time()), "pid": os.getpid(),
                     "pid_start": process_start(os.getpid()),
                     "folders": [], "by_folder": {},        # names of the folders it's about; files done and to do in each
                     "run": secrets.token_hex(4),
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
        new = total != self.data["total"]       # a next step: shown at once, its first file can take an hour
        self.data.update(done=done, total=total, message=msg)
        if total:
            log(f"{min(max(done / total, 0), 1):.3f}", "p")
        self.write(force=new)

    def finish(self, state, **extra):
        self.data.update(state=state, finished_at=int(time.time()), **extra)
        self.write(force=True)


def run_task(mode, cfg, url=None, apikey=None, args=None):
    status, args, extra = Status(mode), args or {}, {}

    def failed_run(error):
        status.finish("error", error=error)
        try:
            remember_runs(cfg, status.data, error=error)
        except OSError as e:
            log(f"Couldn't keep the folders' status: {e}", "w")

    try:
        if mode == APPLY:
            chosen = take_selection(args.get("token"))
            mode = status.data["mode"] = chosen["action"]
            extra = {"selection": chosen, "confirmed": args.get("confirmed") is True, "drive_ok": args.get("drive_ok") is True}
        elif args.get("folders") is not None:     # started for some folders, not for all that are on
            if not isinstance(args["folders"], list) or not args["folders"]:
                raise coldstorage.ColdStorageError("which folders?")
            cfg = dict(cfg, only=args["folders"])
        names = [f["name"] for f in cfg["folders"]]
        about = extra["selection"]["folders"] if extra else cfg["only"] if "only" in cfg else \
            names if mode == "compare" else [] if mode in ("check", "verify", "cleanup") else \
            [f["name"] for f in cfg["folders"] if f["on"]]
        status.data["folders"] = [n for n in names if n in about]
        status.write(force=True)
        if mode == "compare" and not PRIVATE_DIR:
            private_path(REPORT_FILE)       # says what's wrong
        summary = coldstorage.run(with_report(with_secrets(cfg)), mode, log=log, progress=status.progress,
                                  forbidden_dirs=[PLUGIN_DIR], tally=status.data["by_folder"], **extra)
        remember_stored(summary.pop("stored_folders"), cfg)
        per_folder = summary.pop("per_folder", None)
        if per_folder is not None:
            remember_runs(cfg, status.data, per_folder)
    except (coldstorage.ColdStorageError, smbnas.NasError) as e:
        log(str(e), "e")
        failed_run(str(e))
        return 1
    except Exception as e:  # unexpected: keep the UI from showing "running" forever
        log(f"{type(e).__name__}: {e}", "e")
        failed_run(f"{type(e).__name__}: {e}")
        raise

    if summary.get("downloaded") and url and not cfg.get("no_scan_after_download"):
        roots = colddelta.Roots([(f["name"], f["path"]) for f in cfg["folders"]])
        paths = sorted({roots.by_name[name] for name in summary.pop("downloaded_to")})
        res = graphql_query(url, apikey, "mutation($paths: [String!]) { metadataScan(input: {paths: $paths}) }",
                            {"paths": paths})
        if (res.get("data") or {}).get("metadataScan"):
            log(f"Started a Stash scan of {', '.join(paths)} for the restored files")
            summary["scan_started"] = True

    failed = bool(summary.get("errors") or summary.get("damaged"))
    status.finish("done_with_errors" if failed else "done", summary=summary)
    log(describe(summary))
    return 1 if failed else 0


def describe(s):
    mode = s["mode"]
    if mode == "compare":
        return "Compared: " + (", ".join(f"{c['files']} {state}" for state, c in sorted(s["counts"].items())) or "no files")
    if mode in colddelta.ALLOWED:
        return (f"{mode}: {s['action_files']} of {s['selected']} selected files done, {s['not_done']} skipped, "
                f"{len(s['errors'])} errors. Storage holds {s['stored_files']} files")
    moved = "".join(f"{s[k]} {what}, " for k, what in (("moved", "moved"), ("touched", "with a new date only")) if s.get(k))
    if mode == "preview":
        return (f"Preview: {s['upload']} to upload, {s['download']} to download, {moved}{s['same']} in sync, "
                f"{s['kept_cold']} kept in storage only, {s['skipped']} skipped")
    if mode in ("sync", "upload", "download"):
        return (f"{mode}: uploaded {s['uploaded']}, downloaded {s['downloaded']}, {moved}{s['same']} already in sync, "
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
    mode = task if task == APPLY else MODES.get(task)
    if not mode and task not in OPERATIONS:
        log(f"Unknown task: {task!r}", "e")
        sys.exit(1)

    if task == "folders":        # needs no settings, so each click is one call
        try:
            out = list_folders(raw_args.get("path"))
        except OSError as e:
            out = {"error": str(e)}
        print(json.dumps({"output": out}))
        return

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
    try:
        cfg = settings_to_cfg(raw_settings)
    except coldstorage.ColdStorageError as e:
        log(str(e), "e")
        sys.exit(1)
    sys.exit(run_task(mode, cfg, url, apikey, raw_args))


if __name__ == "__main__":
    main()

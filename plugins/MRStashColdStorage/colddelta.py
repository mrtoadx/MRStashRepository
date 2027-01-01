"""MRStash Cold Storage: what differs between the local folder and the storage.

Nothing in here talks to the storage. coldstorage.py gives it the manifest's entries and uses it for:
the local scan, the state file (what this machine knows about each path), following moved files, the sync rules
(`plan`), the comparison the window pages through (`classify`, `Report`) and the unmounted-drive check.
"""

import hashlib
import json
import os
import secrets
import time
from collections import namedtuple

STATE_FILE = ".mrstash-coldstorage.json"  # in the local folder, see State
STATE_VERSION = 2
PART_PREFIX = ".mrcs-"                    # local temp files while downloading
MTIME_SLACK_NS = 2_000_000_000            # file systems round mtimes differently (FAT: 2 s)
HASH_CHUNK = 1024 * 1024

DIRECTIONS = ("both", "upload", "download")


class ColdStorageError(Exception):
    """A problem the user has to fix (settings, key, dataset); shown without a traceback."""


def write_private_file(path, data):
    """Replace path with data, readable by this user only."""
    tmp = f"{path}.{secrets.token_hex(4)}.tmp"
    try:
        with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def read_json(path):
    """The JSON object in path, or {} when there is none (or it's damaged)."""
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def local_path(local_dir, rel):
    return os.path.join(local_dir, *rel.split("/"))


def matches(lo, entry):
    """Same size and mtime: the local file is taken to be the stored one."""
    return lo[0] == entry["size"] and abs(lo[1] - entry["mtime_ns"]) <= MTIME_SLACK_NS


# ── Local scan ─────────────────────────────────────────────────────────────────

class Scan(namedtuple("Scan", "files skipped linked unreadable")):
    """files: {relative posix path: (size, mtime_ns)}; skipped: symlinked and special files; linked: symlinked
    folders, which aren't followed; unreadable: folders that couldn't be listed."""

    def blocked(self, rel):
        """Why a path that isn't in files can't be called missing, or None."""
        if rel in self.skipped:
            return "a symlink or special file is in its place"
        for where, why in ((self.linked, "behind a linked folder, which isn't followed"),
                           (self.unreadable, "in a folder that can't be read")):
            if where and any(rel == d or rel.startswith(d + "/") for d in where):
                return why
        return None


def scan_local(local_dir):
    """Every regular file below local_dir, without our own files."""
    files, skipped, linked, unreadable = {}, set(), [], []

    def rel_of(full):
        return os.path.relpath(full, local_dir).replace(os.sep, "/")

    def failed(e):
        if os.path.realpath(e.filename) == os.path.realpath(local_dir):
            raise ColdStorageError(f"can't read the local folder {local_dir}: {e.strerror}")
        if not isinstance(e, FileNotFoundError):          # gone since its parent was listed: really missing
            unreadable.append(rel_of(e.filename))

    for dirpath, dirnames, filenames in os.walk(local_dir, onerror=failed):
        dirnames.sort()
        linked += [rel_of(os.path.join(dirpath, d)) for d in dirnames if os.path.islink(os.path.join(dirpath, d))]
        for name in sorted(filenames):
            if name in (STATE_FILE, STATE_FILE + ".part") or name.startswith(PART_PREFIX):
                continue
            full = os.path.join(dirpath, name)
            rel = rel_of(full)
            if os.path.islink(full) or (os.path.exists(full) and not os.path.isfile(full)):
                skipped.add(rel)
                continue
            try:
                st = os.stat(full)
            except FileNotFoundError:
                continue
            except OSError:
                skipped.add(rel)
                continue
            files[rel] = (st.st_size, st.st_mtime_ns)
    return Scan(files, skipped, linked, unreadable)


# ── State ──────────────────────────────────────────────────────────────────────

class State:
    """What this machine knows about each path, kept in STATE_FILE in the local folder:

        {"version": 2, "saved": <time>,
         "in_sync": [path, ...]                                 was in sync here, and still here last time
         "gone": {path: {"since": <time>, "kept": <time>}},     was in sync here and then deleted here (first noticed
                                                                at since); kept: the user chose storage only
         "unknown": [path, ...]}                                in storage only when there was no state to say why

    Version 1 held only "in_sync", and forgot a deleted file at the sync after the deletion. So with a version 1
    file, as with none at all, a stored path that's missing here and not in "in_sync" has an unknown history.
    """

    def __init__(self, local_dir):
        self.path = os.path.join(local_dir, STATE_FILE)
        data = read_json(self.path)
        version = data.get("version", 1)
        if not isinstance(version, int) or version > STATE_VERSION:
            raise ColdStorageError(f"{self.path} was written by a newer version of this plugin; update it here")
        self.found = bool(data)
        self.complete = version == STATE_VERSION      # a missing path not listed anywhere was never here
        self.known_at = data.get("saved") or 0        # what it says was true then
        self.seen = set(data.get("in_sync") or [])
        self.gone = {rel: dict(g) for rel, g in (data.get("gone") or {}).items()}
        self.unknown = set(data.get("unknown") or [])
        self.last_write = time.monotonic()

    def history(self, rel):
        """Of a stored path that's missing here: deleted | kept | unknown | never."""
        g = self.gone.get(rel)
        if g:
            return "kept" if g.get("kept") else "deleted"
        if rel in self.seen:
            return "deleted"
        return "unknown" if rel in self.unknown or not self.complete else "never"

    def cold(self, stored):
        """Stored paths a two-way sync leaves in the storage when they're missing here."""
        return {rel for rel in stored if self.history(rel) in ("deleted", "kept")}

    def mark(self, rel):
        """rel is in sync now."""
        self.seen.add(rel)
        self.gone.pop(rel, None)
        self.unknown.discard(rel)

    def keep(self, rel, since=None):
        """The user wants rel in the storage only."""
        g = self.gone.pop(rel, None) or {"since": since}
        self.gone[rel] = dict(g, kept=int(time.time()))
        self.seen.discard(rel)
        self.unknown.discard(rel)

    def since(self, rel, noticed=None):
        """When a deletion was first noticed. noticed: {path: time} from the last comparison, which writes nothing
        in the local folder; a time before the last save is from an earlier deletion."""
        g = self.gone.get(rel)
        if g:
            return g.get("since")
        t = (noticed or {}).get(rel)
        return t if t and t >= self.known_at else int(time.time())

    def refresh(self, scan, stored, noticed=None):
        """Bring everything up to date with a fresh scan and the manifest. Paths that can't be checked stay as is."""
        for rel, entry in stored.items():
            lo = scan.files.get(rel)
            if lo:
                g = self.gone.pop(rel, None)
                if matches(lo, entry) or (g and g.get("since")):
                    self.seen.add(rel)
                if matches(lo, entry):
                    self.unknown.discard(rel)
            elif not scan.blocked(rel):
                h = self.history(rel)
                if h == "deleted":
                    self.gone[rel] = {"since": self.since(rel, noticed)}
                    self.seen.discard(rel)
                elif h == "unknown":
                    self.unknown.add(rel)
        # a path that left the storage while the file is still here stays in seen: see `elsewhere` in find_moves
        self.seen = {r for r in self.seen if r in stored or r in scan.files}
        self.gone = {r: g for r, g in self.gone.items() if r in stored}
        self.unknown = {r for r in self.unknown if r in stored}
        self.complete = True

    def save(self):
        data = {"version": STATE_VERSION, "saved": int(time.time()), "in_sync": sorted(self.seen), "gone": self.gone,
                "unknown": sorted(self.unknown)}
        if not self.complete:          # saved halfway through a run: what isn't listed is still unknown
            data["version"] = 1
        with open(self.path + ".part", "w") as f:
            json.dump(data, f)
        os.replace(self.path + ".part", self.path)
        self.found, self.last_write = True, time.monotonic()


# ── Moves ──────────────────────────────────────────────────────────────────────

class Hasher:
    """SHA-256 of local files. With cache_file, answers are kept between runs (a comparison, a preview and the sync
    after them would otherwise each read the same files); an entry counts only while size, mtime and ctime match."""

    def __init__(self, local_dir, cache_file=None, progress=None):
        self.local_dir, self.cache_file = local_dir, cache_file
        self.progress = progress or (lambda done, total, msg: None)
        self.old = read_json(cache_file) if cache_file else {}
        self.new, self.failed = {}, {}

    def sha256(self, rel, lo):
        """The hash, or None (and a reason in failed) when the file can't be read or isn't as scanned any more."""
        path = local_path(self.local_dir, rel)
        try:
            st = os.stat(path)
            key = [st.st_size, st.st_mtime_ns, st.st_ctime_ns]
            if tuple(key[:2]) != tuple(lo):
                raise OSError("it's changing right now")
            known = self.new.get(rel) or self.old.get(rel)
            if known and known[:3] == key:
                self.new[rel] = known
                return known[3]
            h = hashlib.sha256()
            with open(path, "rb") as f:
                while True:
                    buf = f.read(HASH_CHUNK)
                    if not buf:
                        break
                    h.update(buf)
            st = os.stat(path)
            if [st.st_size, st.st_mtime_ns, st.st_ctime_ns] != key:
                raise OSError("it's changing right now")
        except OSError as e:
            self.failed[rel] = f"couldn't be read to check whether it was moved: {e.strerror or e}"
            return None
        self.new[rel] = key + [h.hexdigest()]
        return self.new[rel][3]

    def all(self, rels, files):
        """{rel: hash} for those that could be read."""
        out, total = {}, len(rels)
        for i, rel in enumerate(sorted(rels)):
            self.progress(i, total, "checking for moved files")
            sha = self.sha256(rel, files[rel])
            if sha:
                out[rel] = sha
        return out

    def save(self):
        if self.cache_file and self.new != self.old:
            write_private_file(self.cache_file, json.dumps(self.new).encode())


# moves: {stored path: new local path}. elsewhere: {local path: stored path}, for files another machine moved in the
# storage. over: {local path: stored path}, for a file that was moved onto the name of another stored file.
Moves = namedtuple("Moves", "moves elsewhere over")


def _pair(sources, targets):
    """Pairs of (stored path, local path), all with the same content. Files with the same name go together, and what's
    left only when the numbers match; otherwise it's unclear which file is the moved one, and nothing is paired."""
    sources, targets = sorted(sources), sorted(targets)
    pairs = []
    if len(sources) > 1 or len(targets) > 1:
        def unique(paths):
            names = {}
            for p in paths:
                names.setdefault(p.rpartition("/")[2], []).append(p)
            return {n: ps[0] for n, ps in names.items() if len(ps) == 1}
        a, b = unique(sources), unique(targets)
        pairs = [(a[n], b[n]) for n in sorted(a) if n in b]
        sources = [p for p in sources if p not in {s for s, _ in pairs}]
        targets = [p for p in targets if p not in {t for _, t in pairs}]
    return pairs + (list(zip(sources, targets)) if len(sources) == len(targets) else [])


def find_moves(scan, stored, state, hasher):
    """Find files that were moved or renamed here, by content: size first, then the SHA-256 of the local file.

    A stored path is a source when it's missing here, or when another file has its name now (a swap, or a new file
    under the old name). One whose file is still here unchanged is never a source, so a copy isn't a move. Neither is
    one that was never on this machine: then another machine stored or moved it.
    """
    local = scan.files
    unsettled = {r for r in local if r not in stored or not matches(local[r], stored[r])}
    sources, strangers = set(), set()
    for rel in stored:
        if rel in local:
            if rel in unsettled:
                sources.add(rel)
        elif not scan.blocked(rel):
            (strangers if state.history(rel) == "never" else sources).add(rel)
    left = {r for r in unsettled if r not in stored and r in state.seen}

    def by_size(rels, size):
        out = {}
        for r in rels:
            out.setdefault(size(r), set()).add(r)
        return out

    src_sizes = by_size(sources, lambda r: stored[r]["size"])
    stranger_sizes = by_size(strangers, lambda r: stored[r]["size"])
    to_hash = set()
    for size, here in by_size(unsettled, lambda r: local[r][0]).items():
        src = src_sizes.get(size, set())
        if src and not (len(here) == 1 and src == here):      # not when it can only be compared with itself
            to_hash |= here
        elif size in stranger_sizes:
            to_hash |= here & left
    if not to_hash:
        return Moves({}, {}, {})
    hashes = hasher.all(to_hash, local)

    at_home = {r for r, sha in hashes.items() if r in stored and stored[r]["sha256"] == sha}   # only its date changed
    at_home |= {r for r in to_hash if r not in hashes}                                         # can't tell
    targets, origins, abroad = {}, {}, {}
    for rel, sha in hashes.items():
        if rel not in at_home:
            targets.setdefault(sha, []).append(rel)
    for group, rels in ((origins, sources), (abroad, strangers)):
        for rel in rels:
            if rel not in at_home and stored[rel]["sha256"] in targets:
                group.setdefault(stored[rel]["sha256"], []).append(rel)

    moves = dict(p for sha, src in origins.items() for p in _pair(src, targets[sha]))
    over = {}
    while True:       # a name that still belongs to another stored file can't be taken over
        taken = {s: t for s, t in moves.items() if t in stored and t not in moves}
        if not taken:
            break
        for s, t in taken.items():
            over[t] = s
            del moves[s]
    moved = set(moves.values())
    elsewhere = {}
    for sha, src in abroad.items():
        for s, t in _pair(src, [t for t in targets[sha] if t in left and t not in moved]):
            elsewhere[t] = s
    return Moves(moves, elsewhere, over)


def apply_moves(files, moves, local):
    """The manifest's entries with every moved file under its new path and local mtime. All at once, so chains and
    swaps work. The objects aren't touched: their encryption is bound to the object id, not the path."""
    out = {rel: e for rel, e in files.items() if rel not in moves}
    for old, new in moves.items():
        out[new] = dict(files[old], mtime_ns=local[new][1])
    return out


# ── Plan ───────────────────────────────────────────────────────────────────────

def plan(local, stored, cold, direction, skip=None, over=None):
    """Decide each file's action. Pure: no I/O, so the rules are easy to test.

    local: {rel: (size, mtime_ns)}; stored: {rel: manifest entry}; cold: stored paths that were in sync here before
    and are to stay in the storage when they're missing (State.cold). Returns {"upload": [...], "download": [...],
    "same": [...], "kept_cold": [...], "skipped": [(rel, why)]}.

    - Only here: upload.
    - Only in storage: download. In two-way sync, a file that was in sync before and is gone locally
      now was deleted here on purpose, so it stays in storage only ("kept_cold"). Download from storage
      restores those too. Deletions are never mirrored to the storage.
    - Both: same size and mtime (within MTIME_SLACK_NS) is in sync; otherwise the newer side wins.
      Same mtime but another size is a conflict and is skipped. A one-way run never overwrites the newer
      side.
    - skip: {rel: why} leaves those alone. over: local files that are another stored file moved onto this name; they
      aren't an older version of it, so the storage's file doesn't replace them.
    """
    if direction not in DIRECTIONS:
        raise ColdStorageError(f"unknown direction {direction!r}")
    up_ok, down_ok = direction in ("both", "upload"), direction in ("both", "download")
    out = {"upload": [], "download": [], "same": [], "kept_cold": [], "skipped": []}
    for rel in sorted(set(local) | set(stored)):
        lo, st = local.get(rel), stored.get(rel)
        if skip and rel in skip:
            out["skipped"].append((rel, skip[rel]))
            continue
        if st is None:
            if up_ok:
                out["upload"].append(rel)
            continue
        if lo is None:
            if direction == "both" and rel in cold:
                out["kept_cold"].append(rel)
            elif down_ok:
                out["download"].append(rel)
            continue
        diff = lo[1] - st["mtime_ns"]
        if matches(lo, st):
            out["same"].append(rel)
        elif abs(diff) <= MTIME_SLACK_NS:
            out["skipped"].append((rel, "conflict: same time, different size"))
        elif diff > 0:
            if up_ok:
                out["upload"].append(rel)
            else:
                out["skipped"].append((rel, "newer here; not overwritten by a download"))
        elif over and rel in over:
            out["skipped"].append((rel, f"conflict: {over[rel]} was moved over this name; the storage has a newer "
                                        f"file under it"))
        else:
            if down_ok:
                out["download"].append(rel)
            else:
                out["skipped"].append((rel, "newer in storage; not overwritten by an upload"))
    return out


def make_plan(scan, stored, state, direction, found, unreadable):
    """plan() with what the scan and the search for moves found. Returns (plan, the manifest's entries after the moves).
    A download doesn't change stored paths, so there both ends of a move are left alone."""
    skip = {rel: f"{why}; left alone" for rel in stored if rel not in scan.files
            for why in [scan.blocked(rel)] if why}
    skip.update({rel: why for rel, why in unreadable.items() if rel in stored})
    skip.update({here: f"moved to {there} in the storage by another machine; move it here too, or delete one of them"
                 for here, there in found.elsewhere.items()})
    skip.update({there: f"this file is here as {here}" for here, there in found.elsewhere.items()})
    if direction == "download":
        for old, new in found.moves.items():
            skip[new] = f"moved here from {old}; a sync or an upload records that"
        for old, new in found.moves.items():
            skip[old] = f"moved here to {new}; a sync or an upload records that"
    else:
        stored = apply_moves(stored, found.moves, scan.files)
    return plan(scan.files, stored, state.cold(stored), direction, skip, found.over), stored


# ── Comparison ─────────────────────────────────────────────────────────────────

MISSING = ("deleted", "kept", "storage_new", "unknown")     # in the storage, not here
STATES = ("in_sync", "new_here", "changed_here", "newer_there", "conflict", "moved", "moved_there", *MISSING, "blocked")
ALLOWED = {"delete": MISSING, "keep": ("deleted", "storage_new", "unknown"), "restore": (*MISSING, "newer_there")}


def tag(entry):
    """Tells whether a manifest entry is still the one that was compared, without giving the object id away."""
    return hashlib.sha256(f"{entry['id']}:{entry['sha256']}:{entry['size']}".encode()).hexdigest()[:20]


def classify(scan, stored, state, found, unreadable=None, noticed=None):
    """One row per path: {"path", "state", "size", "mtime" (s)} and, where they apply, "stored_size", "from" (moved),
    "why", "since", "kept", "tag" (of the manifest entry) and "local" (the scanned size and mtime_ns)."""
    p, after = make_plan(scan, stored, state, "both", found, unreadable or {})
    targets, states, why = {new: old for old, new in found.moves.items()}, {}, {}
    for rel in p["same"]:
        states[rel] = "moved" if rel in targets else "in_sync"
    for rel in p["upload"]:
        states[rel] = "changed_here" if rel in after else "new_here"
    for rel in p["download"] + p["kept_cold"]:
        states[rel] = "newer_there" if rel in scan.files else {
            "deleted": "deleted", "kept": "kept", "unknown": "unknown", "never": "storage_new"}[state.history(rel)]
    there = set(found.elsewhere.values())
    for rel, reason in p["skipped"]:
        states[rel] = ("moved_there" if rel in found.elsewhere or rel in there else
                       "blocked" if rel not in scan.files else "conflict")
        why[rel] = reason
    rows = []
    for rel in sorted(states):
        s, lo, e = states[rel], scan.files.get(rel), after.get(rel)
        row = {"path": rel, "state": s, "size": lo[0] if lo else e["size"],
               "mtime": (lo[1] if lo else e["mtime_ns"]) // 10 ** 9}
        if rel in targets:
            row["from"] = targets[rel]
        if rel in why:
            row["why"] = why[rel]
        if e:
            row["tag"] = tag(e)
            if e["size"] != row["size"]:
                row["stored_size"] = e["size"]
        if s == "deleted":
            row["since"] = state.since(rel, noticed)
        if s == "kept":
            row.update({k: v for k, v in state.gone[rel].items() if v})
        if s == "newer_there":
            row["local"] = list(lo)
        rows.append(row)
    return rows


WARN_SHARE, WARN_FILES = 0.2, 10


def drive_warnings(rows, scan):
    """Signs that a drive isn't mounted: [{"kind": "all" | "share" | "folder", "files": missing, "of": known, "folder"}].
    Only files the user hasn't decided on count; "unknown" ones too, since a state file goes missing with its drive."""
    missing = [r for r in rows if r["state"] in ("deleted", "unknown")]
    here = [r for r in rows if r["state"] in ("in_sync", "changed_here", "newer_there", "conflict", "moved")]
    of, out = len(missing) + len(here), []
    if missing and not here:
        out.append({"kind": "all", "files": len(missing), "of": of})
    elif len(missing) >= WARN_FILES and len(missing) >= WARN_SHARE * of:
        out.append({"kind": "share", "files": len(missing), "of": of})
    left = {rel.partition("/")[0] for rel in scan.files if "/" in rel}
    folders = {}
    for r in missing:
        top, sep, _ = r["path"].partition("/")
        if sep and top not in left:
            folders[top] = folders.get(top, 0) + 1
    return out + [{"kind": "folder", "folder": f, "files": n, "of": n} for f, n in sorted(folders.items())]


class Report:
    """A finished comparison, in a file only this user can read. The window pages through it, and a selection made in
    it is checked against the folder and the storage again before anything is done."""

    def __init__(self, data):
        self.data, self.rows = data, data["rows"]

    @classmethod
    def build(cls, local_dir, storage, rows, scan, history_known):
        return cls({"id": secrets.token_hex(8), "at": int(time.time()), "local_dir": local_dir, "storage": storage,
                    "warnings": drive_warnings(rows, scan), "linked": scan.linked, "unreadable": scan.unreadable,
                    "history_known": history_known, "rows": rows})

    @classmethod
    def load(cls, path):
        data = read_json(path) if path else {}
        return cls(data) if isinstance(data.get("rows"), list) else None

    def save(self, path):
        write_private_file(path, json.dumps(self.data, separators=(",", ":")).encode())

    def noticed(self):
        return {r["path"]: r["since"] for r in self.rows if r["state"] == "deleted" and r.get("since")}

    def counts(self):
        out = {}
        for r in self.rows:
            c = out.setdefault(r["state"], {"files": 0, "bytes": 0})
            c["files"] += 1
            c["bytes"] += r["size"]
        return out

    def select(self, states=None, search="", sort="path", desc=False):
        """Row numbers. states: a list, or None for all; search: part of the path (or of a moved file's old path)."""
        q = (search or "").casefold()
        ids = [i for i, r in enumerate(self.rows) if (states is None or r["state"] in states)
               and (not q or q in r["path"].casefold() or q in r.get("from", "").casefold())]
        key = {"size": lambda r: r["size"], "date": lambda r: r["mtime"], "path": lambda r: r["path"].casefold()}.get(sort)
        if not key:
            raise ColdStorageError(f"can't sort by {sort!r}")
        ids.sort(key=lambda i: (key(self.rows[i]), self.rows[i]["path"]), reverse=bool(desc))
        return ids

    def selection(self, action, ids):
        """What to hand to an action run for these rows: those whose state allows it. ignored: how many don't."""
        if action not in ALLOWED:
            raise ColdStorageError(f"unknown action {action!r}")
        picked = [self.rows[i] for i in sorted(set(ids))]
        rows = [r for r in picked if r["state"] in ALLOWED[action]]
        stored = [r.get("stored_size", r["size"]) for r in rows]
        return {"action": action, "local_dir": self.data["local_dir"], "storage": self.data["storage"], "rows": rows,
                "files": len(rows), "bytes": sum(stored), "ignored": len(picked) - len(rows),
                "unknown": sum(r["state"] in ("unknown", "storage_new") for r in rows),
                "warnings": self.data["warnings"]}

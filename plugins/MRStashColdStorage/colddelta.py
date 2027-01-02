"""MRStash Cold Storage: what differs between the local folder and the storage.

Several folders can go into one storage. Everything here works on one tree of paths, "<folder name>/<path in it>"
(Roots maps them to real files), so a file moved from one folder to another is a move like any other. A single folder
without a name, as the command line's --local gives, has paths without that first part.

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
SKIP_PREFIXES = (PART_PREFIX, ".mrstash-")  # those, our state file, and what MRStashSanitize's Organize has in flight
UNFINISHED = ".part"                      # a download in progress (MRStashSourcerer, browsers)
SIDECARS = (".json", ".nfo", ".xml", ".txt", ".srt", ".vtt", ".ass", ".ssa", ".sub", ".funscript")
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


class Roots:
    """The folders to store: [(name, path)]. A name is fixed once files are stored under it; the path may change."""

    def __init__(self, folders):
        self.folders = [(name, os.path.realpath(path)) for name, path in folders]
        self.by_name = dict(self.folders)
        self.named = "" not in self.by_name
        if len(self.by_name) != len(self.folders) or not self.named and len(self.folders) > 1:
            raise ColdStorageError("every folder to store needs a name of its own")
        for name, path in self.folders:
            if self.named:
                check_name(name)
            for other, above in self.folders:
                if other != name and (path + os.sep).startswith(above.rstrip(os.sep) + os.sep):
                    raise ColdStorageError(f"{path} is inside {above}, which is stored already" if path != above else
                                           f"{path} is in the list twice")

    def prefix(self, name):
        return f"{name}/" if name else ""

    def split(self, rel):
        """(folder name, path in it)"""
        if not self.named:
            return "", rel
        name, _, rest = rel.partition("/")
        return name, rest

    def name(self, rel):
        return self.split(rel)[0]

    def __contains__(self, rel):
        return self.name(rel) in self.by_name

    def path(self, rel):
        name, rest = self.split(rel)
        return local_path(self.by_name[name], rest)


def check_name(name):
    """A folder's name in the storage: the first part of its files' paths there."""
    if not isinstance(name, str) or not name.strip() or len(name) > 100 or name in (".", "..") or \
            any(c in "/\\" or ord(c) < 32 for c in name):
        raise ColdStorageError(f"{name!r} can't be used as a folder name")
    return name


def local_path(local_dir, rel):
    return os.path.join(local_dir, *rel.split("/"))


def matches(lo, entry):
    """Same size and mtime: the local file is taken to be the stored one."""
    return lo[0] == entry["size"] and abs(lo[1] - entry["mtime_ns"]) <= MTIME_SLACK_NS


# ── Local scan ─────────────────────────────────────────────────────────────────

class Scan(namedtuple("Scan", "files skipped linked unreadable unfinished offline empty", defaults=(0, (), ()))):
    """files: {relative posix path: (size, mtime_ns)}; skipped: symlinked and special files; linked: symlinked
    folders, which aren't followed; unreadable: folders that couldn't be listed; unfinished: how many downloads in
    progress were left out. offline: names of folders to store that aren't there (also in unreadable, so nothing in them
    counts as deleted); empty: names of those with no file at all, not even our state file."""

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
    files, skipped, linked, unreadable, unfinished = {}, set(), [], [], 0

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
            if name.startswith(SKIP_PREFIXES):
                continue
            if name.lower().endswith(UNFINISHED):
                unfinished += 1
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
    return Scan(files, skipped, linked, unreadable, unfinished)


def scan_roots(roots):
    """One Scan of all folders. A folder that isn't there doesn't stop the others; without a name it's the only one."""
    files, skipped, linked, unreadable, unfinished, offline, empty = {}, set(), [], [], 0, [], []
    for name, path in roots.folders:
        pre = roots.prefix(name)
        try:
            if not os.path.isdir(path):
                raise ColdStorageError(f"local folder {path} doesn't exist")
            one = scan_local(path)
        except ColdStorageError:
            if not name:
                raise
            offline.append(name)
            unreadable.append(name)
            continue
        files.update((pre + rel, lo) for rel, lo in one.files.items())
        skipped.update(pre + rel for rel in one.skipped)
        linked += [pre + rel for rel in one.linked]
        unreadable += [pre + rel for rel in one.unreadable]
        unfinished += one.unfinished
        if not (one.files or one.skipped or one.linked or one.unreadable or one.unfinished or
                os.path.exists(os.path.join(path, STATE_FILE))):
            empty.append(name)
    return Scan(files, skipped, linked, unreadable, unfinished, offline, empty)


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

    def __init__(self, local_dir, prefix=""):
        """prefix: what this folder's paths start with in here. The file itself holds them without it."""
        self.path, self.prefix = os.path.join(local_dir, STATE_FILE), prefix
        self.hold = False                             # don't write the file: see States
        data = read_json(self.path)
        version = data.get("version", 1)
        if not isinstance(version, int) or version > STATE_VERSION:
            raise ColdStorageError(f"{self.path} was written by a newer version of this plugin; update it here")
        self.found = bool(data)
        self.complete = version == STATE_VERSION      # a missing path not listed anywhere was never here
        self.known_at = data.get("saved") or 0        # what it says was true then
        self.seen = {prefix + rel for rel in data.get("in_sync") or []}
        self.gone = {prefix + rel: dict(g) for rel, g in (data.get("gone") or {}).items()}
        self.unknown = {prefix + rel for rel in data.get("unknown") or []}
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
        self.hold = False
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
        self.last_write = time.monotonic()
        if self.hold:
            return
        n = len(self.prefix)
        data = {"version": STATE_VERSION, "saved": int(time.time()), "in_sync": sorted(r[n:] for r in self.seen),
                "gone": {r[n:]: g for r, g in self.gone.items()}, "unknown": sorted(r[n:] for r in self.unknown)}
        if not self.complete:          # saved halfway through a run: what isn't listed is still unknown
            data["version"] = 1
        with open(self.path + ".part", "w") as f:
            json.dump(data, f)
        os.replace(self.path + ".part", self.path)
        self.found = True


class States:
    """The state files of all folders, used like one State. Each folder keeps its own, so its history moves with it.

    Nothing is written for a folder that isn't there, nor for an empty one that has files in the storage until one is
    restored: that may be the place where a drive isn't mounted."""

    def __init__(self, roots, scan, stored):
        self.roots = roots
        self.by_name = {name: State(path, roots.prefix(name)) for name, path in roots.folders}
        self.suspect = [n for n in scan.empty if any(roots.name(rel) == n for rel in stored)]
        for name in (*scan.offline, *self.suspect):
            self.by_name[name].hold = True
        self.last_write = time.monotonic()

    def of(self, rel):
        return self.by_name[self.roots.name(rel)]

    found = property(lambda self: all(s.found for n, s in self.by_name.items() if not s.hold or n in self.suspect))
    seen = property(lambda self: set().union(*(s.seen for s in self.by_name.values())))
    gone = property(lambda self: {rel: g for s in self.by_name.values() for rel, g in s.gone.items()})

    def history(self, rel):
        return self.of(rel).history(rel)

    def cold(self, stored):
        return {rel for rel in stored if self.history(rel) in ("deleted", "kept")}

    def mark(self, rel):
        self.of(rel).mark(rel)

    def keep(self, rel, since=None):
        self.of(rel).keep(rel, since)

    def since(self, rel, noticed=None):
        return self.of(rel).since(rel, noticed)

    def refresh(self, scan, stored, noticed=None):
        for name, s in self.by_name.items():
            s.refresh(scan, {rel: e for rel, e in stored.items() if self.roots.name(rel) == name}, noticed)

    def save(self):
        for s in self.by_name.values():
            s.save()
        self.last_write = time.monotonic()


# ── Moves ──────────────────────────────────────────────────────────────────────

class Hasher:
    """SHA-256 of local files. With cache_file, answers are kept between runs (a comparison, a preview and the sync
    after them would otherwise each read the same files); an entry counts only while size, mtime and ctime match."""

    def __init__(self, roots, cache_file=None, progress=None):
        self.roots, self.cache_file = roots, cache_file
        self.progress = progress or (lambda done, total, msg: None)
        self.old = read_json(cache_file) if cache_file else {}
        self.new, self.failed = {}, {}

    def sha256(self, rel, lo):
        """The hash, or None (and a reason in failed) when the file can't be read or isn't as scanned any more."""
        path = self.roots.path(rel)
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
# storage. over: {local path: stored path}, for a file that was moved onto the name of another stored file. edited:
# {stored path: new local path}, for a sidecar that moved with its video and was changed too. touched: local paths with
# another date but the stored content.
Moves = namedtuple("Moves", "moves elsewhere over edited touched", defaults=({}, frozenset()))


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
        return Moves({}, {}, {}, {}, find_touched(local, stored, {}, hasher))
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
    return Moves(moves, elsewhere, over, find_edited(moves, sources, scan, stored), find_touched(local, stored, moves, hasher))


def find_edited(moves, sources, scan, stored):
    """Sidecars that were renamed or moved along with their video (x.mp4, x.json, x.en.srt) and rewritten as well, so
    their content doesn't give them away: {stored path: new path}. Without this, each would leave its old version behind
    in the storage, and a restore would bring that back. Only when the new one is newer than the stored one."""
    by_dir, out, taken = {}, {}, set(moves.values())
    for rel in sources:
        if rel not in moves and rel not in scan.files and rel.lower().endswith(SIDECARS):
            by_dir.setdefault(rel.rpartition("/")[0], []).append(rel)
    for old, new in sorted(moves.items()) if by_dir else ():
        old_stem, new_stem = os.path.splitext(old)[0], os.path.splitext(new)[0]
        for rel in by_dir.get(old.rpartition("/")[0], ()):
            there = new_stem + rel[len(old_stem):]
            if rel.startswith(old_stem + ".") and rel not in out and there in scan.files and there not in stored \
                    and there not in taken and scan.files[there][1] > stored[rel]["mtime_ns"] + MTIME_SLACK_NS:
                out[rel] = there
                taken.add(there)
    return out


def find_touched(local, stored, moves, hasher):
    """Files with another date than the stored one, yet the same content: only the date has to be recorded."""
    taken = set(moves) | set(moves.values())
    maybe = {r for r, lo in local.items() if r in stored and r not in taken and lo[0] == stored[r]["size"]
             and not matches(lo, stored[r])}
    return frozenset(r for r, sha in hasher.all(maybe, local).items() if sha == stored[r]["sha256"]) if maybe else frozenset()


def apply_moves(files, found, local):
    """The manifest's entries with every moved file under its new path and local mtime. All at once, so chains and
    swaps work. The objects aren't touched: their encryption is bound to the object id, not the path. An edited sidecar
    keeps its stored date, so it's uploaded as a changed file."""
    gone = {**found.moves, **found.edited}
    out = {rel: e for rel, e in files.items() if rel not in gone}
    for old, new in found.moves.items():
        out[new] = dict(files[old], mtime_ns=local[new][1])
    for old, new in found.edited.items():
        out[new] = files[old]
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
    stored = {rel: dict(e, mtime_ns=scan.files[rel][1]) if rel in found.touched else e for rel, e in stored.items()}
    if direction == "download":
        for old, new in found.moves.items():
            skip[new] = f"moved here from {old}; a sync or an upload records that"
        for old, new in found.moves.items():
            skip[old] = f"moved here to {new}; a sync or an upload records that"
        skip.update({old: f"is here as {new}; a sync or an upload records that" for old, new in found.edited.items()})
    else:
        stored = apply_moves(stored, found, scan.files)
    return plan(scan.files, stored, state.cold(stored), direction, skip, found.over), stored


# ── Comparison ─────────────────────────────────────────────────────────────────

MISSING = ("deleted", "kept", "storage_new", "unknown")     # in the storage, not here
UNLISTED = "unlisted"                                        # stored from a folder that isn't in the list (any more)
STATES = ("in_sync", "new_here", "changed_here", "newer_there", "conflict", "moved", "moved_there", *MISSING, "blocked",
          UNLISTED)
ALLOWED = {"delete": (*MISSING, UNLISTED), "keep": ("deleted", "storage_new", "unknown"), "restore": (*MISSING, "newer_there")}


def tag(entry):
    """Tells whether a manifest entry is still the one that was compared, without giving the object id away."""
    return hashlib.sha256(f"{entry['id']}:{entry['sha256']}:{entry['size']}".encode()).hexdigest()[:20]


def classify(scan, stored, state, found, unreadable=None, noticed=None):
    """One row per path: {"path", "state", "size", "mtime" (s)} and, where they apply, "stored_size", "from" (moved),
    "why", "since", "kept", "tag" (of the manifest entry) and "local" (the scanned size and mtime_ns)."""
    p, after = make_plan(scan, stored, state, "both", found, unreadable or {})
    targets, states, why = {new: old for old, new in found.moves.items()}, {}, {}
    came_from = {**targets, **{new: old for old, new in found.edited.items()}}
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
        if rel in came_from:
            row["from"] = came_from[rel]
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


def drive_warnings(rows, scan, roots):
    """Signs that a drive isn't mounted, for each folder to store on its own: [{"kind": "all" | "share" | "folder",
    "root", "files": missing, "of": known, "folder"}]. Only files the user hasn't decided on count; "unknown" ones too,
    since a state file goes missing with its drive."""
    out, per = [], {name: ([], []) for name, _ in roots.folders}
    for r in rows:
        missing = r["state"] in ("deleted", "unknown")
        if missing or r["state"] in ("in_sync", "changed_here", "newer_there", "conflict", "moved"):
            per[roots.name(r["path"])][0 if missing else 1].append(r["path"])
    tops = {(name, rest.partition("/")[0]) for name, rest in map(roots.split, scan.files) if "/" in rest}
    for name, (missing, here) in per.items():
        of, n = len(missing) + len(here), len(missing)
        if missing and not here:
            out.append({"kind": "all", "root": name, "files": n, "of": of})
        elif n >= WARN_FILES and n >= WARN_SHARE * of:
            out.append({"kind": "share", "root": name, "files": n, "of": of})
        folders = {}
        for rel in missing:
            top, sep, _ = roots.split(rel)[1].partition("/")
            if sep and (name, top) not in tops:
                folders[top] = folders.get(top, 0) + 1
        out += [{"kind": "folder", "root": name, "folder": roots.prefix(name) + f, "files": n, "of": n}
                for f, n in sorted(folders.items())]
    return out


class Report:
    """A finished comparison, in a file only this user can read. The window pages through it, and a selection made in
    it is checked against the folder and the storage again before anything is done."""

    def __init__(self, data):
        self.data, self.rows = data, data["rows"]

    @classmethod
    def build(cls, roots, storage, rows, scan, history_known):
        return cls({"id": secrets.token_hex(8), "at": int(time.time()), "folders": dict(roots.folders), "storage": storage,
                    "warnings": drive_warnings([r for r in rows if r["state"] != UNLISTED], scan, roots),
                    "linked": scan.linked, "unreadable": scan.unreadable,
                    "history_known": history_known, "rows": rows})

    @classmethod
    def load(cls, path):
        data = read_json(path) if path else {}
        return cls(data) if isinstance(data.get("rows"), list) else None

    def save(self, path):
        write_private_file(path, json.dumps(self.data, separators=(",", ":")).encode())

    def folder(self, path):
        """Name of the folder to store a row's path is in."""
        return "" if "" in self.data["folders"] else path.partition("/")[0]

    def noticed(self, roots):
        """When deletions were first noticed, for the folders that are still in the same place."""
        same = {n for n, p in self.data.get("folders", {}).items() if roots.by_name.get(n) == p}
        return {r["path"]: r["since"] for r in self.rows if r["state"] == "deleted" and r.get("since")
                and self.folder(r["path"]) in same}

    def counts(self, folder=None):
        out = {}
        for r in self.rows:
            if folder is not None and self.folder(r["path"]) != folder:
                continue
            c = out.setdefault(r["state"], {"files": 0, "bytes": 0})
            c["files"] += 1
            c["bytes"] += r["size"]
        return out

    def select(self, states=None, search="", sort="path", desc=False, folder=None):
        """Row numbers. states: a list, or None for all; folder: only this one's files; search: part of the path (or of a moved file's old path)."""
        q = (search or "").casefold()
        ids = [i for i, r in enumerate(self.rows) if (states is None or r["state"] in states)
               and (folder is None or self.folder(r["path"]) == folder)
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
        touched = {self.folder(r["path"]) for r in rows}
        return {"action": action, "folders": {n: self.data["folders"].get(n) for n in touched}, "storage": self.data["storage"], "rows": rows,
                "files": len(rows), "bytes": sum(stored), "ignored": len(picked) - len(rows),
                "unknown": sum(r["state"] in ("unknown", "storage_new", UNLISTED) for r in rows),
                "warnings": [w for w in self.data["warnings"] if w["root"] in touched]}

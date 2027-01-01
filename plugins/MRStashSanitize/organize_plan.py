"""Organize: the planner. Pure decisions, no Stash calls and nothing on disk is changed.

build_plan(library, options, disk, volumes, ...) turns a snapshot of the library into rows that say
where each scene's files would go and why. organize_apply.py moves files; it never decides where to.
See README.md, "Organize", for the rules and for the suggestion interface.
"""

import difflib
import os
import re
import unicodedata
from collections import Counter

PLAN_VERSION = 1

DEFAULT_OPTIONS = {
    "dest_root": "",
    "include": [],                 # library folders to take scenes from (default: every library path)
    "exclude": [],                 # folders below those to leave alone; the longest match wins
    "nest_parents": False,         # <Parent studio>/<Studio>/ instead of <Studio>/
    "multi_performer": "review",   # review | first | favorite
    "studio_parent": "",           # e.g. "Studios": <root>/Studios/<Studio>/
    "performer_parent": "",
    "unsorted": "",                # e.g. "_Unsorted"; empty leaves those scenes in place, under Needs review
    "filenames": "keep",           # keep | clean
    "collision": "review",         # review | suffix
    "include_gallery_folders": False,
    "keep_placed": True,           # leave files alone that were put somewhere by hand in an earlier run
    "reserve_bytes": None,         # None: the larger of 10 GB and 5 percent of the drive
}
CHOICES = {"multi_performer": ("review", "first", "favorite"), "filenames": ("keep", "clean"),
           "collision": ("review", "suffix")}

MAX_FOLDER_BYTES = 120
MAX_NAME_BYTES = 255
MAX_PATH_BYTES = 4095
LONG_PATH = 240                    # Windows programs without long path support stop at 260
SIDECAR_EXTS = {".srt", ".vtt", ".funscript", ".nfo", ".json", ".jpg", ".jpeg", ".png", ".webp", ".gif"}
IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".avif", ".bmp"}
CAPTION_EXTS = {".srt", ".vtt"}
IMAGE_SET_MIN = 3
RESERVED = {"con", "prn", "aux", "nul", "conin$", "conout$"} | {f"{p}{i}" for p in ("com", "lpt") for i in range(1, 10)}

# Single words too ordinary to identify a studio or performer inside a longer name.
COMMON_WORDS = set("""
the and for with from this that your mine ours best hot new old big small full part scene scenes video videos movie
movies film films clip clips photo photos image images picture pictures media data download downloads temp misc other
others various unknown unsorted sorted incoming inbox archive backup library collection collections folder files studio
studios model models amateur girl girls boy boys man men woman women lady ladies couple couples guy guys babe babes
teen milf love lover lovers dream dreams angel angels star stars sun summer winter spring autumn night nights day days
home house room school office beach pool party music dance red blue green black white pink gold silver real reality
virtual vr hd uhd sd xxx web original originals raw edit edited final preview trailer bonus extra extras series season
episode volume vol disc disk cd dvd bluray remaster remastered uncut special edition compilation interview behind live
stream cam solo duo trio group public private premium free fan fans only classic vintage retro art nature sweet sexy
fun wild pure perfect secret first last one two three four five six seven eight nine ten
""".split())


# ── Names ─────────────────────────────────────────────────────────────────────

def _fold(s):
    s = unicodedata.normalize("NFKD", s or "")
    return "".join(c for c in s if not unicodedata.combining(c))


def norm_key(name):
    """Key under which two folder names count as the same: case, accents, spaces and punctuation ignored."""
    s = _fold(name).replace("&", " and ").casefold()
    return "".join(c for c in s if c.isalnum()) or unicodedata.normalize("NFC", name or "").strip().casefold()


def _trim_bytes(s, limit):
    b = s.encode("utf-8")
    return s if len(b) <= limit else b[:limit].decode("utf-8", "ignore")


def safe_component(name, max_bytes=MAX_FOLDER_BYTES):
    """A name usable as one folder on Linux, SMB and Windows, or '' if nothing usable is left."""
    s = unicodedata.normalize("NFC", str(name or ""))
    s = re.sub(r"\s*:\s+", " - ", s)
    s = re.sub(r'[/\\|:]', "-", s)
    s = s.replace('"', "'")
    s = re.sub(r'[<>?*\x00-\x1f\x7f]', "", s)
    s = re.sub(r"[\u200b-\u200f\u202a-\u202e\u2066-\u2069\ufeff]", "", s)     # invisible and direction marks
    s = re.sub(r"\s+", " ", s).strip().lstrip(".").strip()
    s = _trim_bytes(s, max_bytes).rstrip(" .")
    if not s or not re.search(r"\w", s):
        return ""
    if s.split(".")[0].strip().casefold() in RESERVED:
        head, dot, tail = s.partition(".")
        s = head.strip() + "_" + dot + tail
    return s


def safe_relpath(text):
    """A folder typed by the user, relative to the root: every part made safe. ValueError if it climbs out."""
    parts = [p.strip() for p in re.split(r"[\\/]+", str(text or "")) if p.strip() and p.strip() != "."]
    if any(p == ".." for p in parts):
        raise ValueError("the folder can't contain '..'")
    out = [safe_component(p) for p in parts]
    if not out or not all(out):
        raise ValueError("that isn't a usable folder name")
    return "/".join(out)


def clean_stem(stem):
    return safe_component(stem, MAX_NAME_BYTES - 40) or stem


def smb_safe(name):
    return not re.search(r'[<>:"/\\|?*\x00-\x1f]', name) and name == name.rstrip(" .") \
        and name.split(".")[0].strip().casefold() not in RESERVED


# ── Paths ─────────────────────────────────────────────────────────────────────

def norm_path(p):
    return os.path.normpath(p) if p else ""


def is_under(path, folder):
    """True if path is folder or anywhere below it."""
    if not folder:
        return False
    f = folder.rstrip("/\\")
    return path == folder or path == f or (path.startswith(f) and path[len(f):len(f) + 1] in ("/", "\\"))


def root_of(path, roots):
    """The most specific library path containing path, or None."""
    hits = [r for r in roots if is_under(path, r)]
    return max(hits, key=len) if hits else None


def in_scope(path, include, exclude):
    inc = max([len(p) for p in include if is_under(path, p)], default=-1)
    exc = max([len(p) for p in exclude if is_under(path, p)], default=-1)
    return inc > exc


# ── Matching names in folders and file names ──────────────────────────────────

def tokens(text):
    """Words of a name, lower case: split at anything that isn't a letter or digit, at CamelCase and at digits."""
    s = _fold(text).replace("&", " and ")
    s = re.sub(r"(?<=[a-z])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", " ", s)
    return [t.casefold() for t in re.findall(r"[^\W\d_]+|\d+", s)]


class NameIndex:
    """Studio and performer names and aliases, looked up as whole runs of words (longest first)."""

    MAX_WORDS = 10

    def __init__(self, common=()):
        self.by_key = {}
        self.common = COMMON_WORDS | {"".join(tokens(c)) for c in common}

    def add(self, kind, id_, name, aliases=()):
        for i, n in enumerate([name] + list(aliases or [])):
            words = tokens(n)
            key = "".join(words)
            if len(key) < 3 or key.isdigit():
                continue
            hits = self.by_key.setdefault(key, [])
            if not any(h["kind"] == kind and h["id"] == id_ for h in hits):
                hits.append({"kind": kind, "id": id_, "name": name, "matched": n, "alias": i > 0, "words": words})

    def find(self, text, whole=False):
        """Matches in text. whole=True also accepts a short or common name when it is the entire text."""
        words = tokens(text)
        out, used, n = [], [False] * len(words), len(words)
        for size in range(min(n, self.MAX_WORDS), 0, -1):
            for i in range(n - size + 1):
                if any(used[i:i + size]):
                    continue
                key = "".join(words[i:i + size])
                hits = self.by_key.get(key)
                if not hits:
                    continue
                is_all = size == n
                ok = []
                for h in hits:
                    if len(key) < 6 and h["words"] != words[i:i + size]:
                        continue            # "an na" isn't "Anna"
                    single = len(h["words"]) == 1
                    weak = single and (len(key) < 5 or key in self.common)
                    if weak and not (whole and is_all):
                        continue
                    ok.append({**h, "all": is_all, "start": i == 0, "single": single, "weak": weak, "pos": i})
                if ok:
                    for j in range(i, i + size):
                        used[j] = True
                    out.append(ok)
        return out


def _confidence(m, where):
    c = (0.95 if m["all"] else 0.8) if where == "folder" else (0.8 if m["start"] else 0.72)
    if m["alias"]:
        c -= 0.05
    if m["single"] and not (where == "folder" and m["all"]):
        c -= 0.2
    if m["weak"]:
        c -= 0.35
    return round(max(c, 0.1), 2)


def suggest(paths, root, index, cache=None):
    """Suggestions for a scene from the folders and names of its files, best first."""
    found = {}
    cache = cache if cache is not None else {}
    for path in paths:
        rel = os.path.relpath(path, root) if root else path
        parts = [p for p in re.split(r"[\\/]", rel) if p and p != ".."]
        if not parts:
            continue
        texts = [("file", os.path.splitext(parts[-1])[0], 0)]
        texts += [("folder", p, d) for d, p in enumerate(reversed(parts[:-1]), 1)]
        for where, text, depth in texts:
            groups = cache.get((where, text))
            if groups is None:
                groups = cache[(where, text)] = index.find(text, whole=where == "folder")
            for group in groups:
                for kind in ("studio", "performer"):
                    same = [m for m in group if m["kind"] == kind]
                    for m in same:
                        conf = _confidence(m, where) - 0.02 * max(depth - 1, 0)
                        what = "folder" if where == "folder" else "file name"
                        reason = f'{what} "{text}" ' + ("is" if m["all"] else "contains") + f' the {kind}' \
                            + (f' alias "{m["matched"]}"' if m["alias"] else " name")
                        if len(same) > 1:
                            conf -= 0.3
                            reason += f"; {len(same)} {kind}s share it"
                        conf = round(min(max(conf, 0.1), 0.99), 2)
                        k = (kind, m["id"])
                        if k not in found or conf > found[k]["confidence"]:
                            found[k] = {"kind": kind, "id": m["id"], "name": m["name"], "confidence": conf,
                                        "reason": reason, "source": "names"}
    # Equal confidence: a studio before a performer, as the rules do.
    return sorted(found.values(), key=lambda s: (-s["confidence"], s["kind"] != "studio", s["name"].casefold(), s["id"]))


# ── Names that are misspelled, run together or cut short ────────────────────────────────────

def key_of(name):
    return "".join(tokens(name))


def _grams(key):
    return {key[i:i + 3] for i in range(len(key) - 2)}


def _initials(name):
    words = [w for w in re.findall(r"[^\W\d_]+", _fold(name)) if len(w) > 1]
    return "".join(w[0] for w in words).casefold() if len(words) >= 3 else ""


def support(name, text):
    """0 to 1: how well a name is found in a text, as a run of whole words. 1: it is there; 0.6: only its initials are."""
    key, words = key_of(name), tokens(text)
    if not key or not words:
        return 0.0
    best, n = 0.0, len(tokens(name))
    short = _initials(name)
    if short and short in words:
        best = 0.6
    for i in range(len(words)):
        run = ""
        for j in range(i, min(len(words), i + n + 3)):
            run += words[j]
            if run == key:
                return 1.0
            if len(run) > 1.5 * len(key) + 2:
                break
            if min(len(run), len(key)) >= 5 and run[0] == key[0]:
                m = difflib.SequenceMatcher(None, key, run, autojunk=False)
                if m.real_quick_ratio() > best and m.quick_ratio() > best:
                    best = max(best, m.ratio())
    return round(min(best, 0.99), 2)


def support_in(name, texts):
    return max((support(name, t) for t in texts), default=0.0)


def is_weak(name):
    """A name too short or ordinary to be recognised inside a longer one."""
    words = tokens(name)
    return len("".join(words)) < 4 or all(w in COMMON_WORDS or w.isdigit() for w in words)


PER_SCENE = 6                      # candidates of each kind


class Names:
    """Finds the few studios and performers worth offering for a text, out of thousands."""

    def __init__(self, lib):
        self.entries, self.grams, self.initials, self.by_key, self.spellings = [], {}, {}, {}, {}
        for kind, table in (("studio", lib["studios"]), ("performer", lib["performers"])):
            for id_, e in table.items():
                self.spellings[kind, id_] = [e["name"]] + list(e.get("aliases") or [])
                for n in self.spellings[kind, id_]:
                    self.by_key.setdefault((kind, key_of(n)), set()).add(id_)
                    if is_weak(n):
                        continue
                    i = len(self.entries)
                    self.entries.append((kind, id_, n, len(_grams(key_of(n))) or 1))
                    for g in _grams(key_of(n)):
                        self.grams.setdefault(g, []).append(i)
                    if _initials(n):
                        self.initials.setdefault(_initials(n), []).append(i)

    def find(self, texts, most=PER_SCENE):
        """[(score, kind, id)] for both kinds, best first."""
        hits = Counter()
        for t in texts:
            words = tokens(t)
            for g in _grams("".join(words)):
                hits.update(self.grams.get(g, ()))
            for w in set(words):
                for i in self.initials.get(w, ()):
                    hits[i] += 1000
        rough = sorted(((c / self.entries[i][3], i) for i, c in hits.items() if c / self.entries[i][3] >= 0.35), reverse=True)[:60]
        best = {}
        for _, i in rough:
            kind, id_, name, _n = self.entries[i]
            s = support_in(name, texts)
            if s >= 0.6 and s > best.get((kind, id_), 0):
                best[kind, id_] = s
        out = []
        for kind in ("studio", "performer"):
            out += sorted(((s, k, i) for (k, i), s in best.items() if k == kind), key=lambda x: (-x[0], x[2]))[:most]
        return out


def clean(text, most=200):
    return re.sub(r"[\x00-\x1f\x7f\u200b-\u200f\u202a-\u202e\u2066-\u2069\ufeff]+", " ", str(text or "")).strip()[:most]


def name_texts(path, title, roots):
    """{"folder", "file", "title"} of a scene: names only, never a full path."""
    root = root_of(path, roots) or os.path.dirname(path)
    parts = os.path.relpath(path, root).split(os.sep)
    stem = os.path.splitext(parts[-1])[0]
    title = clean(title)
    return {"folder": clean(" / ".join(parts[:-1][-3:])), "file": clean(stem), "title": "" if title == clean(stem) else title}


ALIKE = 0.9                        # from here on a spelling is suggested: 94 percent right in tests/eval_models.py, 90 at 0.8
SPELLING = "spelling"


def spelled_like(texts, names, cache=None):
    """Suggestions for studios and performers whose names are spelled much like something in a scene's names, best first."""
    texts = [(where, t) for where, t in texts.items() if t]
    key = tuple(texts)
    if cache is not None and key in cache:
        return cache[key]
    hits = [(s, k, i) for s, k, i in names.find([t for _, t in texts]) if s >= ALIKE]
    out = []
    for s, kind, i in sorted(hits, key=lambda h: (-h[0], h[1] != "studio", h[2])):
        rival = any(k == kind and j != i and abs(s - r) < 0.05 for r, k, j in hits)
        where, text = max(texts, key=lambda wt: max(support(n, wt[1]) for n in names.spellings[kind, i]))
        what = {"folder": "folder", "file": "file name", "title": "title"}[where]
        out.append({"kind": kind, "id": i, "confidence": 0.5 if rival else 0.75, "source": SPELLING,
                    "reason": f'{what} "{text}" is spelled much like the {kind} name' + ("; another one is as close" if rival else "")})
    if cache is not None:
        cache[key] = out
    return out


def normalize_suggestion(raw, studios, performers):
    """Check one external suggestion (see README, "Suggestion interface"). Returns (scene_id, suggestion) or ValueError."""
    if not isinstance(raw, dict) or not str(raw.get("scene_id") or "").strip():
        raise ValueError("scene_id is missing")
    try:
        conf = min(max(float(raw.get("confidence", 0.5)), 0.0), 1.0)
    except (TypeError, ValueError):
        raise ValueError("confidence must be a number from 0 to 1")
    base = {"confidence": round(conf, 2), "reason": str(raw.get("reason") or "")[:300],
            "source": str(raw.get("source") or "external")[:40]}
    if isinstance(raw.get("title"), str) and raw["title"].strip():
        base["title"] = raw["title"].strip()[:200]
    for kind, table in (("studio", studios), ("performer", performers)):
        want = raw.get(kind)
        if not want:
            continue
        want = str(want)
        if want in table:
            hit = want
        else:
            key = norm_key(want)
            hits = [i for i, e in table.items() if key in [norm_key(n) for n in [e["name"]] + list(e.get("aliases") or [])]]
            hit = hits[0] if len(hits) == 1 else None
        if hit:
            return str(raw["scene_id"]), {"kind": kind, "id": hit, "name": table[hit]["name"], **base}
        if not raw.get("folder"):
            raise ValueError(f"no single {kind} in Stash is called that")
    for kind, table in (("studio", studios), ("performer", performers)):
        want = raw.get("new_" + kind)
        if not want:
            continue
        want = str(want).strip()[:100]
        hits = [i for i, e in table.items() if norm_key(want) in [norm_key(n) for n in [e["name"]] + list(e.get("aliases") or [])]]
        if len(hits) == 1:                  # it exists by now
            return str(raw["scene_id"]), {"kind": kind, "id": hits[0], "name": table[hits[0]]["name"], **base}
        if hits or not safe_component(want):
            raise ValueError(f"not usable as a new {kind}")
        return str(raw["scene_id"]), {"kind": "new_" + kind, "id": want, "name": want, **base}
    if raw.get("folder"):
        rel = safe_relpath(raw["folder"])
        return str(raw["scene_id"]), {"kind": "folder", "id": rel, "name": rel, **base}
    raise ValueError("needs a studio, a performer or a folder")


# ── What's on disk ────────────────────────────────────────────────────────────

class Disk:
    """Cached, read-only folder listings."""

    def __init__(self):
        self._dirs = {}

    def listing(self, folder):
        """{name: (is_dir, is_link, size)}, or None if the folder isn't there or can't be read."""
        if folder not in self._dirs:
            try:
                out = {}
                with os.scandir(folder) as it:
                    for e in it:
                        link = e.is_symlink()
                        try:
                            d = e.is_dir()
                            size = 0 if d else e.stat().st_size
                        except OSError:
                            d, size = False, 0
                        out[e.name] = (d, link, size)
                self._dirs[folder] = out
            except OSError:
                self._dirs[folder] = None
        return self._dirs[folder]

    def entry(self, path):
        return (self.listing(os.path.dirname(path)) or {}).get(os.path.basename(path))

    def real(self, path):
        return os.path.realpath(path)


# ── The plan ──────────────────────────────────────────────────────────────────

class PlanError(Exception):
    """The options can't be planned with; the message is for the user."""


def check_options(raw, library):
    o = dict(DEFAULT_OPTIONS)
    o.update({k: v for k, v in (raw or {}).items() if k in DEFAULT_OPTIONS})
    roots = [norm_path(s["path"]) for s in library["stashes"]]
    o["dest_root"] = norm_path(o["dest_root"])
    if o["dest_root"] not in roots:
        raise PlanError("Pick a destination from Stash's library folders.")
    for k in ("include", "exclude"):
        o[k] = [norm_path(p) for p in o[k] or [] if p]
        for p in o[k]:
            if not root_of(p, roots):
                raise PlanError("A chosen folder is outside Stash's library folders. Pick the folders again.")
    o["include"] = o["include"] or roots
    for k in ("studio_parent", "performer_parent", "unsorted"):
        given = str(o[k] or "").strip()
        o[k] = safe_component(given) if given else ""
        if given and not o[k]:
            raise PlanError(f"{given!r} can't be used as a folder name.")
    for k, allowed in CHOICES.items():
        if o[k] not in allowed:
            raise PlanError(f"{k} must be one of: {', '.join(allowed)}")
    for k in ("nest_parents", "include_gallery_folders", "keep_placed"):
        o[k] = bool(o[k])
    if o["reserve_bytes"] is not None:
        try:
            o["reserve_bytes"] = max(0, int(o["reserve_bytes"]))
        except (TypeError, ValueError):
            raise PlanError("The space to keep free must be a number.")
    return o


class _Folders:
    """Picks the folder for a name below a parent, reusing one that differs only by case, spaces or punctuation."""

    def __init__(self, disk, counts):
        self.disk, self.counts, self.chosen = disk, counts, {}

    def pick(self, parent, name):
        want = safe_component(name)
        if not want:
            return None
        key = (parent, norm_key(want))
        if key not in self.chosen:
            entries = self.disk.listing(parent) or {}
            same = [n for n, (is_dir, _, _) in entries.items() if is_dir and norm_key(n) == key[1]]
            if want in same:
                best = want
            elif same:
                best = min(same, key=lambda n: (-self.counts.get(os.path.join(parent, n), 0), n))
            else:
                best = want
            self.chosen[key] = best
        return self.chosen[key]

    def path(self, root, names):
        cur, rel = root, []
        for n in names:
            got = self.pick(cur, n)
            if not got:
                return None
            rel.append(got)
            cur = os.path.join(cur, got)
        return "/".join(rel)


def _studio_chain(studios, sid, nest):
    chain, seen, cur = [], set(), sid
    while cur and cur in studios and cur not in seen:
        seen.add(cur)
        chain.insert(0, studios[cur]["name"])
        cur = studios[cur].get("parent_id") if nest else None
    return chain


def performer_folder_name(pid, performers, shared):
    p = performers[pid]
    if p.get("disambiguation") and norm_key(p["name"]) in shared:
        return f'{p["name"]} ({p["disambiguation"]})'
    return p["name"]


def find_sidecars(path, listing, video_stems):
    """(sidecars, left) next to a video: sidecars is [(name, suffix after the stem)], left is [(name, reason)]."""
    base = os.path.basename(path)
    stem = os.path.splitext(base)[0]
    sidecars, left = [], []
    for name in sorted(listing or {}):
        is_dir, is_link, _ = listing[name]
        if name == base or is_dir or not name.startswith(stem + "."):
            continue
        # "Scene.1.srt" belongs to "Scene.1.mp4", not to "Scene.mp4"
        owner = max([s for s in video_stems if name.startswith(s + ".")], key=len, default=stem)
        if owner != stem or name in video_stems.get(stem, ()):
            continue
        if is_link:
            left.append((name, "it is a link"))
        elif os.path.splitext(name)[1].lower() in SIDECAR_EXTS:
            sidecars.append((name, name[len(stem):]))
        elif name.lower().endswith((".zip", ".cbz")):
            left.append((name, "gallery archives aren't moved by Organize"))
        else:
            left.append((name, "not a known sidecar type"))
    return sidecars, left


def _fps(f):
    return {t: v for t, v in (f.get("fingerprints") or {}).items() if v}


def _same_content(a, b):
    a, b = _fps(a), _fps(b)
    if any(a.get(t) and a.get(t) == b.get(t) for t in ("md5", "oshash")):
        return "same file content"
    if a.get("phash") and a.get("phash") == b.get("phash"):
        return "looks the same (phash)"
    return None


def build_plan(library, options, disk, volumes, decisions=None, selected=None, suggestions=None, placed=None,
               progress=None):
    """Plan moves. With selected (scene ids), only those move and everything else counts as staying put.

    decisions: {scene_id: {"action": "exclude", "studio": id, "performer": id, "folder": "rel/path", "stem": "name",
    "new_studio": name, "new_performer": name, "accept": true, "assign": true, "create": true, "title": "..."}}. suggestions: {scene_id: [suggestion]} from outside, already normalized.
    placed: {scene_id: folder} from earlier runs.
    """
    o = check_options(options, library)
    decisions, suggestions, placed = decisions or {}, suggestions or {}, placed or {}
    selected = None if selected is None else {str(s) for s in selected}
    root, roots = o["dest_root"], [norm_path(s["path"]) for s in library["stashes"]]
    studios, performers = library["studios"], library["performers"]
    no_video = {norm_path(s["path"]) for s in library["stashes"] if s.get("excludeVideo")}
    warnings = []

    if disk.listing(root) is None:
        raise PlanError(f"The destination {root} isn't there or can't be read. Is its drive mounted?")
    if root in no_video:
        raise PlanError(f"Stash is set to ignore videos in {root}, so scenes moved there would be lost to it. "
                        "Pick another destination or change that library setting.")
    scenes = library["scenes"]
    if not disk.listing(root) and any(is_under(f["path"], root) for s in scenes for f in s["files"]):
        raise PlanError(f"{root} is empty but Stash has scenes in it, so its drive is probably not mounted. "
                        "Mount it, then plan again.")

    excludes = []
    for pat in library.get("excludes") or []:
        try:
            excludes.append(re.compile(pat if pat.startswith("(?i)") else "(?i)" + pat))
        except re.error:
            warnings.append(f"Stash's exclude pattern {pat!r} couldn't be checked against the new paths.")

    counts, by_path, stems, db_names = {}, {}, {}, {}
    for s in scenes:
        for f in s["files"]:
            d, b = os.path.split(f["path"])
            by_path[f["path"]] = (s, f)
            stems.setdefault(d, {}).setdefault(os.path.splitext(b)[0], set()).add(b)
            db_names.setdefault(d, {})[b.casefold()] = f["path"]
            cur = d
            while is_under(cur, root) and cur != root:
                counts[cur] = counts.get(cur, 0) + 1
                cur = os.path.dirname(cur)
    folders = _Folders(disk, counts)

    seen, shared = {}, set()
    for p in performers.values():
        k = norm_key(p["name"])
        if k in seen:
            shared.add(k)
        seen[k] = 1

    index = NameIndex(common=library.get("tags") or ())
    for i, s in studios.items():
        index.add("studio", i, s["name"], s.get("aliases"))
    for i, p in performers.items():
        index.add("performer", i, p["name"], p.get("aliases"))

    def folder_for(kind, id_):
        if kind == "studio":
            names = _studio_chain(studios, id_, o["nest_parents"])
            return names and folders.path(root, ([o["studio_parent"]] if o["studio_parent"] else []) + names)
        if kind == "performer":
            if id_ not in performers:
                return None
            n = performer_folder_name(id_, performers, shared)
            return folders.path(root, ([o["performer_parent"]] if o["performer_parent"] else []) + [n])
        if kind in ("new_studio", "new_performer"):      # a name that isn't in Stash: the folder it would get if it were
            around = o["studio_parent"] if kind == "new_studio" else o["performer_parent"]
            return folders.path(root, ([around] if around else []) + [str(id_)])
        return folders.path(root, str(id_).split("/"))

    def target(scene, dec):
        """(relative folder or None, basis, basis id, reason, code)"""
        if dec.get("folder"):
            try:
                rel = safe_relpath(dec["folder"])
            except ValueError as e:
                return None, "override", None, f"The folder you typed can't be used: {e}", "bad_folder"
            return folders.path(root, rel.split("/")), "override", None, "Folder picked by you", None
        for kind in ("studio", "performer"):
            if dec.get(kind):
                i = str(dec[kind])
                table = studios if kind == "studio" else performers
                if i not in table:
                    return None, "suggestion", i, f"That {kind} no longer exists", "bad_folder"
                return folder_for(kind, i), "suggestion", f"{kind}:{i}", f'{kind.capitalize()} "{table[i]["name"]}", picked by you', None
        for kind in ("new_studio", "new_performer"):
            if dec.get(kind):
                name = str(dec[kind]).strip()[:100]
                rel = folder_for(kind, name)
                return rel, "suggestion", f"{kind}:{name}", f'{kind[4:].capitalize()} "{name}" (not in Stash yet), picked by you', \
                    None if rel else "bad_folder"
        sid = scene.get("studio_id")
        if sid and sid in studios:
            rel = folder_for("studio", sid)
            return rel, "studio", sid, f'Studio "{studios[sid]["name"]}"', None if rel else "bad_name"
        ps = sorted((p for p in scene.get("performer_ids") or [] if p in performers),
                    key=lambda p: (performers[p]["name"].casefold(), int(p) if p.isdigit() else 0))
        if len(ps) > 1:
            how = "first in the alphabet"
            pick = ps[0] if o["multi_performer"] == "first" else None
            if o["multi_performer"] == "favorite":
                favs = [p for p in ps if performers[p].get("favorite")]
                pick, how = (favs[0], "favorite") if favs else (None, "")
            if not pick:
                return None, None, None, f"No studio, and {len(ps)} performers to choose from", "multi_performer"
            rel = folder_for("performer", pick)
            return rel, "performer", pick, f'No studio; performer "{performers[pick]["name"]}" ({how} of {len(ps)})', \
                None if rel else "bad_name"
        if ps:
            rel = folder_for("performer", ps[0])
            return rel, "performer", ps[0], f'No studio; performer "{performers[ps[0]]["name"]}"', None if rel else "bad_name"
        return None, None, None, "No studio or performer set in Stash", "no_match"

    rows, in_place, out_of_scope, excluded = [], 0, 0, 0
    match_cache, image_cache, alike_cache, all_names = {}, {}, {}, None

    def loose_images(folder):
        """Images in a folder that aren't a picture of one of its scenes."""
        if folder not in image_cache:
            vs = stems.get(folder, {})
            image_cache[folder] = sum(
                1 for n, (is_dir, _, _) in (disk.listing(folder) or {}).items()
                if not is_dir and os.path.splitext(n)[1].lower() in IMAGE_EXTS
                and not any(n.startswith(s + ".") for s in vs))
        return image_cache[folder]

    for n, scene in enumerate(sorted(scenes, key=lambda s: int(s["id"]) if str(s["id"]).isdigit() else 0)):
        if progress and n % 200 == 0:
            progress(n, len(scenes))
        files = scene["files"]
        sid = str(scene["id"])
        dec = decisions.get(sid) or {}
        scoped = [f for f in files if in_scope(f["path"], o["include"], o["exclude"])]
        if not scoped:
            out_of_scope += 1
            continue
        if dec.get("action") == "exclude" or (selected is not None and sid not in selected):
            excluded += 1
            continue

        rel, basis, basis_id, reason, code = target(scene, dec)
        dirs = {os.path.dirname(f["path"]) for f in files}
        if not dec and o["keep_placed"] and placed.get(sid) and all(is_under(d, placed[sid]) for d in dirs):
            in_place += 1
            continue
        sugg = []
        if not dec and basis is None:
            first = scoped[0]["path"]
            sugg = [dict(s) for s in suggestions.get(sid, [])]
            own = [s for s in suggest([f["path"] for f in files], root_of(first, roots), index, match_cache)
                   if code != "multi_performer" or s["kind"] == "studio" or s["id"] in scene["performer_ids"]]
            if code == "multi_performer":
                have = {s["id"] for s in own if s["kind"] == "performer"}
                own += [{"kind": "performer", "id": p, "name": performers[p]["name"], "confidence": 0.5,
                         "reason": "one of the scene's performers", "source": "stash"}
                        for p in scene["performer_ids"] if p in performers and p not in have]
            if not any(s["confidence"] >= 0.7 and s["source"] == "names" for s in own):
                all_names = all_names or Names(library)
                have = {(s["kind"], s["id"]): s for s in own}
                for s in spelled_like(name_texts(first, scene.get("title"), roots), all_names, alike_cache):
                    table = studios if s["kind"] == "studio" else performers
                    if s["kind"] == "performer" and scene.get("performer_ids") and s["id"] not in scene["performer_ids"]:
                        continue
                    old = have.get((s["kind"], s["id"]))
                    if old and old["confidence"] >= s["confidence"]:
                        continue
                    own = [x for x in own if x is not old] + [{**s, "name": table[s["id"]]["name"]}]
            taken = {(s["kind"], s["id"]) for s in sugg}
            sugg += [s for s in own if (s["kind"], s["id"]) not in taken]
            for s in sugg:
                s["folder"] = folder_for(s["kind"], s["id"])
            sugg = sorted((s for s in sugg if s["folder"]), key=lambda s: -s["confidence"])[:6]
            # Already where a good suggestion would put it: nothing to propose.
            if any(s["confidence"] >= 0.5 and s["source"] not in ("local model", SPELLING) and all(is_under(d, os.path.join(root, s["folder"])) for d in dirs) for s in sugg):
                in_place += 1
                continue
            if code == "no_match" and o["unsorted"] and not sugg:
                rel, basis, reason, code = folders.path(root, [o["unsorted"]]), "unsorted", \
                    "No studio or performer; to the unsorted folder", None

        row = {"id": sid, "title": scene.get("title") or "", "status": "move", "basis": basis, "basis_id": basis_id,
               "reason": reason, "codes": [code] if code else [], "notes": [], "suggestions": sugg,
               "dest_folder": rel, "assign": bool(dec.get("assign")) and basis == "suggestion" and not str(basis_id).startswith("new_"),
               "create": bool(dec.get("create")) and basis == "suggestion" and str(basis_id).startswith("new_"),
               "set_title": str(dec.get("title") or "").strip()[:200] if not scene.get("title") else "",
               "manual": basis in ("override", "suggestion"), "files": [], "duplicates": []}
        dest = os.path.join(root, *rel.split("/")) if rel else None
        for f in files:
            row["files"].append({"id": str(f["id"]), "old": f["path"], "new": None, "size": int(f.get("size") or 0),
                                 "sidecars": [], "left": []})
        rows.append((row, scene, dest, dec))

    # ── Names, collisions and blockers ────────────────────────────────────────
    moving_from = {f["old"] for r, _, dest, _ in rows if dest for f in r["files"] if not is_under(f["old"], dest)}
    planned, arriving, out = {}, {}, []      # planned: {folder: {name, lower case: path}}

    def taken(folder, name, own):
        k = name.casefold()
        if k in planned.get(folder, {}):
            return planned[folder][k]
        for n in _names(folder).get(k, ()):
            p = os.path.join(folder, n)
            if p not in own:
                return p
        p = db_names.get(folder, {}).get(k)
        return p if p and p not in own else None

    names_cache = {}

    def _names(folder):
        if folder not in names_cache:
            d = {}
            for n in disk.listing(folder) or {}:
                d.setdefault(n.casefold(), []).append(n)
            names_cache[folder] = d
        return names_cache[folder]

    by_fp = {}
    for s in scenes:
        for f in s["files"]:
            for t, v in _fps(f).items():
                by_fp.setdefault((t, v), []).append((str(s["id"]), f["path"]))

    def block(row, code, reason):
        row["status"] = "blocked"
        row["codes"].append(code)
        row["reason"] = reason

    def soft(row, dec, code, why):
        row["notes"].append(why)
        row["codes"].append(code)
        if not dec.get("accept"):
            row["status"] = "review"

    for row, scene, dest, dec in rows:
        own = {f["old"] for f in row["files"]}
        bad = None
        for f, src in zip(row["files"], scene["files"]):
            e = disk.entry(f["old"])
            if src.get("zip"):
                bad = ("zip", "It is inside a zip file; Stash can't move single files out of a zip.")
            elif not e:
                bad = bad or ("missing", "A file isn't on disk where Stash expects it. Is its drive mounted? "
                                         "Otherwise scan the library first.")
            elif e[0] or e[1]:
                bad = bad or ("link", "A file is a link, and moving it could break it.")
            else:
                f["size"] = e[2]
        if bad:
            block(row, *bad)
            out.append(row)
            continue
        if not dest:
            row["status"] = "blocked" if row["codes"] and row["codes"][0] in ("bad_name", "bad_folder") else "review"
            if "bad_name" in row["codes"]:
                row["reason"] += ", but that name can't be used for a folder. Pick a folder yourself."
            out.append(row)
            continue
        if not is_under(disk.real(dest), disk.real(root)):
            block(row, "link", "The destination folder is a link that leads out of the library folder.")
            out.append(row)
            continue
        drel = os.path.join(dest, "x")
        r2 = root_of(drel, roots)
        if r2 in no_video:
            block(row, "ignored", f"Stash is set to ignore videos in {r2}.")
            out.append(row)
            continue

        moves = []
        for f in row["files"]:
            d, base = os.path.split(f["old"])
            stem, ext = os.path.splitext(base)
            new_dir = d if is_under(d, dest) else dest
            new_stem = stem
            if dec.get("stem") and len(row["files"]) == 1:
                new_stem = clean_stem(str(dec["stem"]))
            elif o["filenames"] == "clean":
                new_stem = clean_stem(stem)
            if new_dir == d and new_stem == stem:
                f["new"] = f["old"]
                continue
            listing = disk.listing(d)
            side, left = find_sidecars(f["old"], listing, stems.get(d, {}))
            twins = [os.path.join(d, b) for b in stems.get(d, {}).get(stem, ()) if b != base]
            if side and twins:
                # Two videos share this stem (x.mp4 and x.mkv): the sidecars go along only if all of them go.
                if all(t in own or (t in moving_from and t in by_path) for t in twins) and f["old"] > min(twins):
                    left += [(n, "moves with the other file of the same name") for n, _ in side]
                    side = []
                elif not all(t in moving_from for t in twins):
                    left += [(n, "another video with the same name still uses it") for n, _ in side]
                    side = []
            f["left"] = [{"path": os.path.join(d, n), "reason": why} for n, why in left]
            own_here = own | {os.path.join(d, n) for n, _ in side}

            def clash(s):
                for suffix in [ext] + [x for _, x in side]:
                    hit = taken(new_dir, s + suffix, own_here)
                    if hit:
                        return hit
                return None

            hit = clash(new_stem)
            if hit:
                other = by_path.get(hit) or arriving.get(hit)
                src = by_path[f["old"]][1]
                same = other and _same_content(src, other[1])
                if same:
                    row["duplicates"].append({"scene_id": str(other[0]["id"]), "path": other[1]["path"], "match": same})
                k = 2
                while k < 1000 and clash(_trim_bytes(new_stem, MAX_NAME_BYTES - 50) + f" ({k})"):
                    k += 1
                new_stem = _trim_bytes(new_stem, MAX_NAME_BYTES - 50) + f" ({k})"
                why = f'"{os.path.basename(hit)}" is already taken there; "{new_stem}{ext}" is free' \
                    + (f'. Likely a duplicate of scene {other[0]["id"]}: {same}' if same else "")
                if o["collision"] == "suffix" and not same:
                    row["notes"].append(why)
                    row["codes"].append("suffixed")
                else:
                    soft(row, dec, "collision", why)
            f["new"] = os.path.join(new_dir, new_stem + ext)
            f["sidecars"] = [{"old": os.path.join(d, n), "new": os.path.join(new_dir, new_stem + x),
                              "size": listing[n][2]} for n, x in side]
            moves.append(f)
        if not moves:
            in_place += 1
            continue
        for f in moves:
            new_dir = os.path.dirname(f["new"])
            for p in [f["new"]] + [s["new"] for s in f["sidecars"]]:
                planned.setdefault(new_dir, {})[os.path.basename(p).casefold()] = p
                arriving[p] = by_path[f["old"]]
            longest = max([f["new"]] + [s["new"] for s in f["sidecars"]], key=len)
            base = os.path.basename(f["new"])
            if len(longest.encode()) > MAX_PATH_BYTES or len(os.path.basename(longest).encode()) > MAX_NAME_BYTES:
                block(row, "too_long", "The new path would be too long.")
            elif any(x.search(f["new"]) for x in excludes):
                block(row, "ignored", "One of Stash's exclude patterns matches the new path, so a later clean would drop the scene.")
            if len(longest) > LONG_PATH:
                row["notes"].append(f"Long path ({len(longest)} characters): some Windows programs can't open it")
            if not smb_safe(base):
                row["notes"].append("The file name isn't valid on Windows or some network drives; \"Clean\" fixes that")
            f["copy"] = bool(volumes.needs_copy(os.path.dirname(f["old"]), new_dir))
        if row["status"] != "blocked":
            if len(files_dirs := {os.path.dirname(f["old"]) for f in row["files"]}) and not all(
                    in_scope(f["old"], o["include"], o["exclude"]) or is_under(f["old"], dest) for f in row["files"]):
                soft(row, dec, "outside_scope", "The scene also has a file outside the folders you picked; its files stay together")
            if not o["include_gallery_folders"]:
                for d in files_dirs:
                    if d in roots or is_under(d, dest):
                        continue
                    if d in library.get("gallery_folders", {}) and loose_images(d):
                        soft(row, dec, "gallery_folder", "Its folder is also a gallery in Stash. Images don't move, so this would split them")
                        break
                    if loose_images(d) >= IMAGE_SET_MIN:
                        soft(row, dec, "image_set", f"Its folder holds {loose_images(d)} other images that wouldn't move with it")
                        break
        if not row["duplicates"]:
            for f in scene["files"]:
                for t in ("md5", "oshash", "phash"):
                    v = _fps(f).get(t)
                    others = [x for x in by_fp.get((t, v), []) if x[0] != row["id"]] if v else []
                    if others and not row["duplicates"]:
                        row["duplicates"] = [{"scene_id": i, "path": p, "match": "looks the same (phash)" if t == "phash"
                                              else "same file content"} for i, p in others[:3]]
        out.append(row)

    plan = {"version": PLAN_VERSION, "options": o, "rows": out, "warnings": warnings,
            "counts": {"scenes": len(scenes), "in_place": in_place, "out_of_scope": out_of_scope, "excluded": excluded,
                       **{k: sum(r["status"] == k for r in out) for k in ("move", "review", "blocked")}}}
    going = [r for r in out if r["status"] == "move"]
    plan["folders"] = root_folders(going, o, roots, disk)
    plan["rules"] = affected_rules(library.get("rules") or [], going, scenes, disk)
    return plan


def moves_of(row):
    return [f for f in row["files"] if f["new"] and f["new"] != f["old"]]


def will_be_empty(folder, gone, disk, limit=5000):
    """True if every file below folder is in gone. Gives up (False) after limit entries."""
    stack, n = [folder], 0
    while stack:
        d = stack.pop()
        entries = disk.listing(d)
        if entries is None:
            return False
        for name, (is_dir, is_link, _) in entries.items():
            n += 1
            p = os.path.join(d, name)
            if n > limit or is_link:
                return False
            if is_dir:
                stack.append(p)
            elif p not in gone:
                return False
    return True


def root_folders(rows, o, roots, disk):
    """Folders directly in the chosen library folders, before and after."""
    gone, new = set(), set()
    for r in rows:
        for f in moves_of(r):
            gone.add(f["old"])
            gone.update(s["old"] for s in f["sidecars"])
            new.add(os.path.relpath(f["new"], o["dest_root"]).split(os.sep)[0])
    look = [r for r in roots if r == o["dest_root"] or any(is_under(p, r) or is_under(r, p) for p in o["include"])]
    top = {os.path.join(r, n) for r in look for n, (is_dir, _, _) in (disk.listing(r) or {}).items() if is_dir}
    top -= set(look)
    touched = {t for t in top if any(is_under(g, t) for g in gone)} if len(top) < 2000 else \
        {os.path.join(r, os.path.relpath(g, r).split(os.sep)[0]) for g in gone for r in look if is_under(g, r)} & top
    made = {os.path.join(o["dest_root"], n) for n in new} - top
    emptied = {t for t in touched if will_be_empty(t, gone, disk)} - {os.path.join(o["dest_root"], n) for n in new}
    return {"before": len(top), "created": len(made), "emptied": len(emptied),
            "after": len(top) + len(made), "after_cleanup": len(top) + len(made) - len(emptied)}


def affected_rules(rules, rows, scenes, disk):
    """Folder Tags rules whose folder loses files: how many go, how many scenes stay, and where a new rule could point."""
    moved = {f["old"]: f["new"] for r in rows for f in moves_of(r)}
    out = []
    for rule in rules:
        folder = norm_path(rule["folder_path"])
        here = [f["path"] for s in scenes for f in s["files"] if is_under(f["path"], folder)]
        go = {moved[p] for p in here if p in moved and not is_under(moved[p], folder)}
        if not go:
            continue
        dests = {os.path.dirname(p) for p in go}
        out.append({"plugin": rule.get("plugin", "MRStashSanitize"), "folder_path": rule["folder_path"],
                    "tags": [t.get("name", "") for t in rule.get("tags") or [] if isinstance(t, dict)],
                    "moving": len(go), "staying": len(here) - len(go), "folders": len(dests),
                    "suggested": dests.pop() if len(dests) == 1 else None})
    return out


# ── Space ─────────────────────────────────────────────────────────────────────

def default_reserve(total):
    return max(10 * 1024 ** 3, total // 20)


def space_check(rows, volumes, reserve=None):
    """Bytes to copy per destination drive, whether that fits, and which rows fit (smallest first)."""
    drives = {}
    for r in rows:
        for f in moves_of(r):
            for old, new, size in [(f["old"], f["new"], f["size"])] + [(s["old"], s["new"], s["size"]) for s in f["sidecars"]]:
                v = volumes.info(os.path.dirname(new))
                d = drives.setdefault(v["dev"], {"path": v["mount"], "total": v["total"], "free": v["free"],
                                                 "reserve": default_reserve(v["total"]) if reserve is None else reserve,
                                                 "copy_bytes": 0, "peak_bytes": 0, "rename_bytes": 0, "copies": 0, "items": {}})
                if not volumes.needs_copy(os.path.dirname(old), os.path.dirname(new)):
                    d["rename_bytes"] += size
                elif volumes.info(os.path.dirname(old))["dev"] == v["dev"]:
                    d["peak_bytes"] = max(d["peak_bytes"], size)     # same drive, other mount: only needs room meanwhile
                    d["copies"] += 1
                    d["items"].setdefault(r["id"], 0)
                else:
                    d["copy_bytes"] += size
                    d["copies"] += 1
                    d["items"][r["id"]] = d["items"].get(r["id"], 0) + size
    bad, out, warnings = set(), [], []
    for d in drives.values():
        room = d["free"] - d["reserve"] - d["peak_bytes"]
        d["free_after"] = d["free"] - d["copy_bytes"]
        d["fits"] = d["copies"] == 0 or d["copy_bytes"] <= room
        if not d["fits"]:
            used = 0
            for rid, size in sorted(d["items"].items(), key=lambda kv: (kv[1], kv[0])):
                if used + size <= room:
                    used += size
                else:
                    bad.add(rid)
        elif d["copy_bytes"] and d["free_after"] < max(d["total"] // 10, 2 * d["reserve"]):
            warnings.append(f"The drive of {d['path']} would be nearly full afterwards. Consider leaving large folders where "
                            "they are: one full drive slows down and leaves no room for new files.")
        del d["items"]
        out.append(d)
    return {"drives": out, "fits": all(d["fits"] for d in out), "fitting": [r["id"] for r in rows if r["id"] not in bad],
            "warnings": warnings}

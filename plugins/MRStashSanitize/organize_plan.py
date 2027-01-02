"""Organize: the planner. Pure decisions, no Stash calls and nothing on disk is changed.

build_plan(library, options, disk, volumes, ...) turns a snapshot of the library into rows that say
where each scene's files would go and why. organize_apply.py moves files; it never decides where to.
See README.md, "Organize", for the rules and for the suggestion interface.
"""

import difflib
import hashlib
import json
import os
import re
import unicodedata
from collections import Counter
from types import SimpleNamespace

import organize_folders as fo

PLAN_VERSION = 1

DEFAULT_OPTIONS = {
    "dest_root": "",
    "include": [],                 # library folders to take scenes from (default: every library path)
    "exclude": [],                 # folders below those to leave alone; the longest match wins
    "nest_parents": False,         # <Parent studio>/<Studio>/ instead of <Studio>/
    "multi_performer": "review",   # review | first | favorite
    "studio_parent": "",           # e.g. "Studios": <root>/Studios/<Studio>/
    "performer_parent": "",
    "consolidate": True,           # also go by the names folders start with, and give no scene a top folder of its own
    "singles": "Singles",          # with consolidate: where those scenes go; empty leaves them in a folder of their own
    "unsorted": "",                # e.g. "_Unsorted"; empty leaves those scenes in place, under Needs review
    "filenames": "keep",           # keep | clean
    "collision": "review",         # review | suffix
    "include_gallery_folders": False,
    "keep_placed": True,           # leave files alone that were put somewhere by hand in an earlier run
    "reserve_bytes": None,         # None: the larger of 10 GB and 5 percent of the drive
    "ask_model": True,             # Make plan also asks the local model, if one is connected
    "model_places": True,          # what it is sure of goes to To move; off: everything it says waits under Needs review
}
MODEL = "local model"              # the source of its suggestions
CHOICES = {"multi_performer": ("review", "first", "favorite"), "filenames": ("keep", "clean"),
           "collision": ("review", "suffix")}

MAX_FOLDER_BYTES = 120
MAX_NAME_BYTES = 255
MAX_PATH_BYTES = 4095
LONG_PATH = 240                    # Windows programs without long path support stop at 260
SIDECAR_EXTS = {".srt", ".vtt", ".funscript", ".nfo", ".json", ".jpg", ".jpeg", ".png", ".webp", ".gif"}
IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".avif", ".bmp"}
CAPTION_EXTS = {".srt", ".vtt"}
NO_RECORD_EXTS = CAPTION_EXTS | {".funscript", ".nfo", ".json", ".txt"}        # Stash has no file record for these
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

# Words after a first name that are no last name: "Jessica gets a visit" may well be about a performer called just Jessica.
NO_LAST_NAMES = set("""
a an as at be by do go he if in is it me my no of on or so to up us vs we about after again all alone also am are around back because been before
being both but came can come comes could did does down during each else ever every first for from gave get gets getting give gives go goes got had
has have her here hers him his how into is it its join joins just know knows let lets like likes look looks loves made make makes meet meets more
most much must need needs never next not now off on once onto or other our out over own plays please plus put puts ready shows she should some
soon still such take takes tells than that their them then there these they this those through till time today together too tries under until up
upon us very visits wants was we well went were what when where which while who whose why will wins with without works would yes yet you your
feat featuring ft starring presents part pt clip take test new mp mkv avi com net org www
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


def _marked(text):
    """[(word as tokens() gives it, starts with a capital, something like a comma or " - " stands before it)]"""
    s = _fold(text).replace("&", " and ")
    s = re.sub(r"(?<=[a-z])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", " ", s)
    out, end = [], 0
    for m in re.finditer(r"[^\W\d_]+|\d+", s):
        gap = s[end:m.start()]
        out.append((m[0].casefold(), m[0][0].isupper(), not out or bool(re.search(r"[,;+/|()\[\]{}:!?]|\s[-\u2013\u2014~]+\s|--|_-_", gap))))
        end = m.end()
    return out


class NameIndex:
    """Studio and performer names and aliases, looked up as whole runs of words (longest first)."""

    MAX_WORDS = 10

    def __init__(self, common=()):
        self.by_key = {}
        self.common = COMMON_WORDS | {"".join(tokens(c)) for c in common}
        self.first_names, self.last_names = set(), set()    # of performers

    def add(self, kind, id_, name, aliases=()):
        for i, n in enumerate([name] + list(aliases or [])):
            words = tokens(n)
            key = "".join(words)
            if len(key) < 3 or key.isdigit():
                continue
            if kind == "performer" and len(words) > 1:
                self.first_names.add(words[0])
                self.last_names.add(words[-1])
            hits = self.by_key.setdefault(key, [])
            if not any(h["kind"] == kind and h["id"] == id_ for h in hits):
                hits.append({"kind": kind, "id": id_, "name": name, "matched": n, "alias": i > 0, "words": words})

    def someone_else(self, text, word, marked=None):
        """Whether a performer's one-word name in text is only half of somebody else's name, as "Jessica" in "Jessica Jones" is.
        2: clearly everywhere it stands; 1: it may be; 0: it stands alone somewhere."""
        m = _marked(text) if marked is None else marked
        found = [self._half(m, i) for i in range(len(m)) if m[i][0] == word]
        return min(found, default=0)

    def _half(self, m, i):
        n, (word, capital, _) = len(m), m[i]

        def named(j):                               # a word or run from here on is a name, a tag or an ordinary word by itself
            return any(k in self.by_key or k in self.common for k in ("".join(w for w, _, _ in m[j:e]) for e in range(j + 1, min(n, j + 4) + 1)))
        if i and not m[i][2] and m[i - 1][0] in self.first_names and m[i - 1][1] >= capital and not named(i - 1):
            return 2                                # "Lisa Ann" isn't Ann
        if i + 1 >= n or m[i + 1][2]:
            return 0
        after, cap, _ = m[i + 1]
        if not after.isalpha() or len(after) < 3:
            return 0
        if after in self.last_names and after not in NO_LAST_NAMES and cap >= capital:
            return 2
        if after in NO_LAST_NAMES or (len(after) > 4 and after.endswith("ing")) or (capital and not cap) or named(i + 1):
            return 0
        ends = i + 2 >= n or m[i + 2][2] or m[i + 2][0].isdigit() or m[i + 2][0] in self.common or m[i + 2][0] in NO_LAST_NAMES
        return 2 if capital and cap and m[i][2] and ends else 1

    def find(self, text, whole=False):
        """Matches in text. whole=True also accepts a short or common name when it is the entire text."""
        words = tokens(text)
        out, used, n, marked = [], [False] * len(words), len(words), None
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
                    if size == 1 and h["kind"] == "performer" and not is_all:
                        marked = marked or _marked(text)
                        if self._half(marked, i):
                            continue        # a first name alone, and another last name follows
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


def _another_person(key, run, first, last):
    """Whether two run-together full names share a first or last name and clearly differ in the other one."""
    if run.startswith(first):
        a, b = key[len(first):], run[len(first):]
        if not b:
            return True                             # the first name alone says nothing
        return not a.startswith(b) and difflib.SequenceMatcher(None, a, b, autojunk=False).ratio() < 0.7
    if len(last) >= 4 and run.endswith(last):
        a, b = key[:-len(last)], run[:-len(last)]
        return not b or (len(b) > 1 and difflib.SequenceMatcher(None, a, b, autojunk=False).ratio() < 0.5)
    return False


def support(name, text, person=False):
    """0 to 1: how well a name is found in a text, as a run of whole words. 1: it is there; 0.6: only its initials are.
    person: a performer's name, where the same first name with another last name is somebody else."""
    key, words, parts = key_of(name), tokens(text), tokens(name)
    if not key or not words:
        return 0.0
    best, n, person = 0.0, len(parts), person and len(parts) > 1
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
            if min(len(run), len(key)) >= 5 and run[0] == key[0] and not (person and _another_person(key, run, parts[0], parts[-1])):
                m = difflib.SequenceMatcher(None, key, run, autojunk=False)
                if m.real_quick_ratio() > best and m.quick_ratio() > best:
                    best = max(best, m.ratio())
    return round(min(best, 0.99), 2)


def support_in(name, texts, person=False):
    return max((support(name, t, person) for t in texts), default=0.0)


def is_weak(name):
    """A name too short or ordinary to be recognised inside a longer one."""
    words = tokens(name)
    return len("".join(words)) < 4 or all(w in COMMON_WORDS or w.isdigit() for w in words)


PER_SCENE = 6                      # candidates of each kind


class Names:
    """Finds the few studios and performers worth offering for a text, out of thousands."""

    def __init__(self, lib):
        self.entries, self.grams, self.initials, self.by_key, self.spellings = [], {}, {}, {}, {}
        self.index = NameIndex(common=lib.get("tags") or ())
        for kind, table in (("studio", lib["studios"]), ("performer", lib["performers"])):
            for id_, e in table.items():
                self.spellings[kind, id_] = [e["name"]] + list(e.get("aliases") or [])
                self.index.add(kind, id_, e["name"], e.get("aliases"))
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

    def support(self, kind, id_, texts):
        """How well a studio or performer is found in some texts, by any of its names. A performer's one-word name counts less
        where a last name may follow, and not at all where one clearly does."""
        best = 0.0
        for n in self.spellings[kind, id_]:
            words = tokens(n)
            for t in texts:
                s = support(n, t, kind == "performer")
                if s == 1 and kind == "performer" and len(words) == 1:
                    s = (1.0, 0.8, 0.0)[self.index.someone_else(t, words[0])]
                best = max(best, s)
        return best

    def backed(self, kind, id_, texts):
        """Which of a scene's names ("file", "title", "folder") really has this studio or performer in it, or "". For a name that
        is only misspelled there, or stands there as a whole and belongs to nobody else."""
        for where in ("file", "title", "folder"):
            for part in (texts.get(where) or "").split(" / "):
                for n in self.spellings.get((kind, id_), ()):
                    s = support(n, part, kind == "performer")
                    if ALIKE <= s < 1 and len(key_of(n)) >= 8 and not is_weak(n):
                        return where
                    if s == 1:
                        for hits in self.index.find(part, whole=where == "folder"):
                            if [h["id"] for h in hits if h["kind"] == kind] == [id_]:
                                return where
        return ""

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
            if (kind, id_) not in best and support_in(name, texts, kind == "performer") >= 0.6:
                s = self.support(kind, id_, texts)
                if s >= 0.6:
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


def texts_key(texts):
    """Tells whether a scene still has the names the local model was asked about."""
    return hashlib.sha256(json.dumps([texts["folder"], texts["file"], texts["title"]]).encode()).hexdigest()[:16]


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
        where, text = max(texts, key=lambda wt: names.support(kind, i, [wt[1]]))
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
    for k in ("studio_parent", "performer_parent", "unsorted", "singles"):
        given = str(o[k] or "").strip()
        o[k] = safe_component(given) if given else ""
        if given and not o[k]:
            raise PlanError(f"{given!r} can't be used as a folder name.")
    for k, allowed in CHOICES.items():
        if o[k] not in allowed:
            raise PlanError(f"{k} must be one of: {', '.join(allowed)}")
    for k in ("nest_parents", "include_gallery_folders", "keep_placed", "ask_model", "model_places", "consolidate"):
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


PICKS = ("folder", "studio", "performer", "new_studio", "new_performer")
WHERE = {"file": "the file name", "title": "the title", "folder": "the folder name"}


def _list(names):
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


def _model_place(code, sure, others, performers, multi):
    """The suggestion a scene under Needs review is placed by, out of those the local model is sure of, or None. Not if the rules
    (or another tool) read another name as clearly: then it is really uncertain."""
    rivals = {(s["kind"], s["id"]) for s in others if s["confidence"] >= 0.7}
    of = lambda kind: [s for s in sure if s["kind"] == kind]
    pick = None
    if of("studio"):
        pick = of("studio")[0] if len(of("studio")) == 1 else None
    elif code == "no_match" and of("performer"):
        ps = sorted(of("performer"), key=lambda s: performers[s["id"]]["name"].casefold())
        if len(ps) == 1 or multi == "first":
            pick = ps[0]
        elif multi == "favorite":
            pick = next((s for s in ps if performers[s["id"]].get("favorite")), None)
    if not pick or any(k == "studio" and (k, i) != (pick["kind"], pick["id"]) for k, i in rivals):
        return None
    known = {s["id"] for s in of("performer")}
    return None if pick["kind"] == "performer" and any(k == "performer" and i not in known for k, i in rivals) else pick


def _model_note(answer, row, place, where, before, rejected, details):
    """What the local model did for a scene, for the list: {"result", "say", "rejected", "where"}."""
    mine = [s for s in row["suggestions"] if s["source"] == MODEL]
    had = f"the rules only had a guess ({before[0]['name']}, {round(before[0]['confidence'] * 100)}%)" if before else "the rules found nothing"
    if place:
        agreed = any((s["kind"], s["id"]) == (place["kind"], place["id"]) for s in before)
        say = f'Placed by the local model: {place["kind"]} "{place["name"]}", read in {where}. ' \
            + ("The rules had the same guess, which would have waited for you." if agreed else f"Without it: Needs review; {had}.")
        result = "placed"
    elif row["basis"] in ("studio", "performer"):
        if not details and not mine:
            return None
        say, result = "Placed by what Stash knows.", "details"
        if mine:
            say += f' The local model also read the studio "{mine[0]["name"]}"; pick it to use that folder instead.'
    elif mine:
        say, result = f"The local model suggests {_list([s['name'] for s in mine])}, but isn't sure enough to place it.", "suggested"
    elif answer:
        say, result = "The local model recognised no studio or performer in this scene's names.", "unknown"
    else:
        return None
    if details:
        say += f" The local model found {_list([d['name'] for d in details])} in the names; the scene has no performers in Stash."
    if rejected:
        say += f" It turned down {_list([s['name'] for s in rejected])}."
    return {"result": result, "say": say, "rejected": rejected, "where": where}


def model_counts(rows):
    """What the local model did for the rows of a plan, and who placed those that are to move."""
    notes = [r["model"] for r in rows if r.get("model")]
    c = {k: sum(n["result"] == k for n in notes) for k in ("placed", "suggested", "unknown")}
    going = [r for r in rows if r["status"] == "move"]
    c.update(rejected=sum(len(n["rejected"]) for n in notes), details=sum(bool(r.get("details")) for r in rows),
             move=len(going), move_model=sum(r["basis"] == "model" for r in going), review=sum(r["status"] == "review" for r in rows))
    return c


def build_plan(library, options, disk, volumes, decisions=None, selected=None, suggestions=None, placed=None,
               progress=None, answers=None):
    """Plan moves. With selected (scene ids), only those move and everything else counts as staying put.

    decisions: {scene_id: {"action": "exclude", "studio": id, "performer": id, "folder": "rel/path", "stem": "name",
    "new_studio": name, "new_performer": name, "accept": true, "assign": true, "create": true, "title": "..."}}. suggestions: {scene_id: [suggestion]} from outside, already normalized.
    placed: {scene_id: folder} from earlier runs. answers: {scene_id: {"key": texts_key, "rejected": [[kind, id]]}}, what the local
    model was asked and which guesses it turned down. Its suggestions marked "sure" place a scene if the scene's names back them.
    """
    o = check_options(options, library)
    decisions, suggestions, placed, answers = decisions or {}, suggestions or {}, placed or {}, answers or {}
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
    match_cache, image_cache, alike_cache, all_names = {}, {}, {}, []      # all_names: Names, made when first needed

    def loose_images(folder):
        """Images in a folder that aren't a picture of one of its scenes."""
        if folder not in image_cache:
            vs = stems.get(folder, {})
            image_cache[folder] = sum(
                1 for n, (is_dir, _, _) in (disk.listing(folder) or {}).items()
                if not is_dir and os.path.splitext(n)[1].lower() in IMAGE_EXTS
                and not any(n.startswith(s + ".") for s in vs))
        return image_cache[folder]

    def resolve(scene, dec, first):
        """What the rules, the names and the local model say about one scene, before looking at what else is in its folder."""
        sid, files = str(scene["id"]), scene["files"]
        rel, basis, basis_id, reason, code = target(scene, dec)
        dirs = {os.path.dirname(f["path"]) for f in files}
        chosen, home = any(dec.get(k) for k in PICKS), False
        texts = name_texts(first, scene.get("title"), roots)
        answer = answers.get(sid)
        answer = answer if answer and answer.get("key") == texts_key(texts) else None     # renamed since: what it said is about other names
        said = [dict(s) for s in suggestions.get(sid, []) if s["source"] == MODEL]
        if said:
            all_names.append(Names(library)) if not all_names else None
        sure = [s for s in said if s.get("sure") and all_names[0].backed(s["kind"], s["id"], texts)]
        sugg, before, rejected, place = [], [], [], None
        if not chosen and basis is None:
            others = [dict(s) for s in suggestions.get(sid, []) if s["source"] != MODEL]
            own = [s for s in suggest([f["path"] for f in files], root_of(first, roots), index, match_cache)
                   if code != "multi_performer" or s["kind"] == "studio" or s["id"] in scene["performer_ids"]]
            if code == "multi_performer":
                have = {s["id"] for s in own if s["kind"] == "performer"}
                own += [{"kind": "performer", "id": p, "name": performers[p]["name"], "confidence": 0.5,
                         "reason": "one of the scene's performers", "source": "stash"}
                        for p in scene["performer_ids"] if p in performers and p not in have]
            if not any(s["confidence"] >= 0.7 and s["source"] == "names" for s in own):
                all_names.append(Names(library)) if not all_names else None
                have = {(s["kind"], s["id"]): s for s in own}
                for s in spelled_like(texts, all_names[0], alike_cache):
                    table = studios if s["kind"] == "studio" else performers
                    if s["kind"] == "performer" and scene.get("performer_ids") and s["id"] not in scene["performer_ids"]:
                        continue
                    old = have.get((s["kind"], s["id"]))
                    if old and old["confidence"] >= s["confidence"]:
                        continue
                    own = [x for x in own if x is not old] + [{**s, "name": table[s["id"]]["name"]}]
            no = {tuple(x) for x in (answer or {}).get("rejected") or ()} - {(s["kind"], s["id"]) for s in said}
            rejected = [s for s in own if (s["kind"], s["id"]) in no and s["source"] in ("names", SPELLING)]
            own = [s for s in own if s not in rejected]
            before = sorted((s for s in own if s["source"] in ("names", SPELLING)), key=lambda s: -s["confidence"])
            if o["model_places"] and code in ("no_match", "multi_performer"):
                place = _model_place(code, sure, own + others, performers, o["multi_performer"])
            taken = {(s["kind"], s["id"]) for s in said + others}
            sugg = said + others + [s for s in own if (s["kind"], s["id"]) not in taken]
            for s in sugg + rejected:
                s["folder"] = folder_for(s["kind"], s["id"])
            sugg = sorted((s for s in sugg if s["folder"]), key=lambda s: -s["confidence"])[:6]
            rejected = [s for s in rejected if s["folder"]]
            if place and not place.get("folder"):
                place = None
            if place:
                rel, basis, basis_id, code = place["folder"], "model", f'{place["kind"]}:{place["id"]}', None
                reason = f'Local model: {place["kind"]} "{place["name"]}" ({place["reason"]})'
            # Already where a good suggestion would put it: nothing to propose.
            elif any(s["confidence"] >= 0.5 and s["source"] not in (MODEL, SPELLING) and all(is_under(d, os.path.join(root, s["folder"])) for d in dirs) for s in sugg):
                home = True
            elif o["consolidate"]:
                got = by_path_name(scene, first, code, own, rejected)
                if got:
                    rel, basis, basis_id, reason = got
                    code = None
            if not home and code == "no_match" and o["unsorted"] and not sugg:
                rel, basis, reason, code = folders.path(root, [o["unsorted"]]), "unsorted", \
                    "No studio or performer; to the unsorted folder", None
        elif basis == "performer" and not chosen:       # a studio would go before the performer, so this is a choice to offer
            sugg = [s for s in sure if s["kind"] == "studio"]
            for s in sugg:
                s["folder"] = folder_for(s["kind"], s["id"])
            sugg = [s for s in sugg if s["folder"] and s["folder"] != rel]
        return SimpleNamespace(rel=rel, basis=basis, basis_id=basis_id, reason=reason, code=code, sugg=sugg, sure=sure, answer=answer, before=before,
                               rejected=rejected, place=place, texts=texts, chosen=chosen, home=home, had=None, was=basis)

    # ── Fewer folders at the top (option "consolidate") ───────────────────────
    around = {k: folders.path(root, [o[k]]) if o[k] else None for k in ("studio_parent", "performer_parent", "singles", "unsorted")}
    if not o["consolidate"]:
        around["singles"] = None
    containers = {os.path.join(root, v) for v in around.values() if v}
    singles = around["singles"]
    units = fo.Units(scenes, roots, containers)
    scoped_units = {units.of(f["path"]) for s in scenes for f in s["files"]
                    if in_scope(f["path"], o["include"], o["exclude"]) or is_under(f["path"], root)} - {None} if o["consolidate"] else set()
    runs = fo.Runs(scoped_units, index.common).name

    def leading(text, performers_only=(), no=()):
        """(kind, id) of the one studio or performer a name starts with, or None."""
        hits = [h for h in fo.lead(text, index) if (h["kind"], h["id"]) not in no]
        for kind in ("performer",) if performers_only else ("studio", "performer"):
            ids = {h["id"] for h in hits if h["kind"] == kind and (not performers_only or h["id"] in performers_only)}
            if ids:
                return (kind, ids.pop()) if len(ids) == 1 else None
        return None

    def named(unit):
        """Where a folder's own name says that it belongs."""
        hit = leading(os.path.basename(unit))
        return folder_for(*hit) if hit else folder_for("new_performer", runs[unit]) if unit in runs else None

    together = {}                            # {folder: the top folders that belong in it}
    for u in scoped_units:
        together.setdefault(named(u), set()).add(u)

    def by_path_name(scene, first, code, own, rejected):
        """(folder, basis, basis id, reason) for a scene Stash knows too little about, from the name of its top folder."""
        unit, no = units.of(first), {(s["kind"], s["id"]) for s in rejected}
        alone, has = units.single(unit), [p for p in scene.get("performer_ids") or [] if p in performers]
        table = {"studio": studios, "performer": performers}
        hit, why = None, ""
        stem = os.path.splitext(os.path.basename(first))[0]
        if unit:
            hit = leading(os.path.basename(unit), has, no)
            why = f'Folder "{os.path.basename(unit)}" starts with'
            if not hit and unit in runs:
                rel, name = folder_for("new_performer", runs[unit]), runs[unit]
                if rel:
                    return rel, "path", f"run:{name}", f'{len(together.get(rel, ()))} folders start with "{name}"'
        if not hit and (alone or not unit):
            hit, why = leading(stem, has, no), f'File name "{stem}" starts with'
        if not hit and alone:
            clear = [s for s in own if s["source"] == "names" and s["confidence"] >= 0.7]
            of = [s for s in clear if s["kind"] == "studio"] or clear
            if len(of) == 1:
                hit, why = (of[0]["kind"], of[0]["id"]), "Its folder or file name contains"
        rel = hit and folder_for(*hit)
        if not rel or not (alone or len(together.get(rel, set()) | ({unit} if unit else set())) >= (2 if unit else 1)):
            return None
        return rel, "path", f"{hit[0]}:{hit[1]}", f'{why} the {hit[0]} "{table[hit[0]][hit[1]]["name"]}"'

    def by_performer(scene, first):
        """The same for the performer of a scene whose studio has no other scene."""
        has = [p for p in scene.get("performer_ids") or [] if p in performers]
        unit, hit = units.of(first), None
        if len(has) == 1:
            hit = has[0]
        elif has:
            for text in ([os.path.basename(unit)] if unit else []) + [os.path.splitext(os.path.basename(first))[0]]:
                hit = hit or (leading(text, has) or (None, None))[1]
            if not hit and o["multi_performer"] != "review":
                ps = sorted(has, key=lambda p: performers[p]["name"].casefold())
                hit = ps[0] if o["multi_performer"] == "first" else next((p for p in ps if performers[p].get("favorite")), None)
        if hit:
            return folder_for("performer", hit), "performer", hit, f'performer "{performers[hit]["name"]}"'
        if unit and not has:
            hit = leading(os.path.basename(unit))
            if hit and hit[0] == "performer":
                return folder_for(*hit), "path", f"performer:{hit[1]}", f'performer "{performers[hit[1]]["name"]}", whose name its folder starts with'
            if unit in runs:
                return folder_for("new_performer", runs[unit]), "path", f"run:{runs[unit]}", f'"{runs[unit]}", as its folder is called'
        return None

    def is_placed(scene):
        at = o["keep_placed"] and placed.get(str(scene["id"]))
        return bool(at) and all(is_under(os.path.dirname(f["path"]), at) for f in scene["files"])

    def scope_of(scene):
        return [f for f in scene["files"] if in_scope(f["path"], o["include"], o["exclude"])]

    def settle():
        """{scene id: resolve()} for every scene in scope, with small folders given up: a top folder needs two scenes. The user's
        decisions and selection don't count here, so that checking a selection gives what the plan showed."""
        found, count, small = {}, Counter(), {}
        top = lambda rel: rel.split("/")[0]
        own_folder = lambda rel: os.path.join(root, top(rel)) not in containers
        for n, scene in enumerate(ordered):
            if progress and n % 200 == 0:
                progress(n, len(scenes))
            sid, scoped, r = str(scene["id"]), scope_of(scene), None
            if scoped and not is_placed(scene):
                r = found[sid] = resolve(scene, {}, scoped[0]["path"])
                if not r.rel and not r.home and singles and (units.single(units.of(scoped[0]["path"])) or is_under(scoped[0]["path"], os.path.join(root, singles))):
                    why = "No studio or performer found" if r.code == "no_match" else r.reason
                    r.rel, r.basis, r.code, r.had = singles, "single", None, True
                    r.reason = f"{why}; the only scene in its folder"
                    continue
            if r and r.rel:
                count[top(r.rel)] += 1
            else:
                for t in {os.path.relpath(f["path"], root).split(os.sep)[0] for f in scene["files"] if is_under(f["path"], root) and os.path.dirname(f["path"]) != root}:
                    count[t] += 1
        for scene in ordered:
            r = found.get(str(scene["id"]))
            if r and r.rel and r.basis not in ("single", "unsorted") and own_folder(r.rel) and count[top(r.rel)] < 2:
                small[str(scene["id"])] = by_performer(scene, scope_of(scene)[0]["path"])
        for sid in small:
            count[top(found[sid].rel)] -= 1
        for alt in small.values():
            if alt and alt[0]:
                count[top(alt[0])] += 1
        for sid, alt in small.items():
            r = found[sid]
            kind, _, id_ = r.basis_id.partition(":") if ":" in r.basis_id else (r.basis, "", r.basis_id)
            name = id_ if kind == "run" else (studios if kind == "studio" else performers)[id_]["name"]
            kind = "name" if kind == "run" else kind
            if alt and alt[0] and (not own_folder(alt[0]) or count[top(alt[0])] > 1):
                if alt[0] == r.rel:
                    continue
                rel, basis, basis_id, to = alt
                reason = f'The only scene of the {kind} "{name}", so it goes to the {to}' if not to.startswith('"') else f'The only scene of the {kind} "{name}", so it goes to {to}'
            elif singles:
                rel, basis, reason = singles, "single", f'The only scene of the {kind} "{name}", so it gets no folder of its own'
                basis_id = r.basis_id if r.basis == "model" else None
            else:
                continue
            if kind != "name" and not any((s["kind"], s["id"]) == (kind, id_) for s in r.sugg):
                r.sugg = [{"kind": kind, "id": id_, "name": name, "confidence": 1.0, "reason": "a folder of its own", "source": "stash", "folder": r.rel}] + r.sugg
            r.rel, r.basis, r.basis_id, r.reason, r.had = rel, basis, basis_id, reason, True
        return found

    by_id = {str(s["id"]): s for s in scenes}
    ordered = sorted(scenes, key=lambda s: int(s["id"]) if str(s["id"]).isdigit() else 0)
    settled = settle() if o["consolidate"] else {}

    for n, scene in enumerate(ordered):
        if progress and n % 200 == 0 and not settled:
            progress(n, len(scenes))
        files = scene["files"]
        sid = str(scene["id"])
        dec = decisions.get(sid) or {}
        scoped = scope_of(scene)
        if not scoped:
            out_of_scope += 1
            continue
        if dec.get("action") == "exclude" or (selected is not None and sid not in selected):
            excluded += 1
            continue
        if not dec and is_placed(scene):
            in_place += 1
            continue
        first = scoped[0]["path"]
        res = settled.get(sid)
        if not res or any(dec.get(k) for k in PICKS):
            res = resolve(scene, dec, first)
        if res.home:
            in_place += 1
            continue
        rel, basis, basis_id, reason, code = res.rel, res.basis, res.basis_id, res.reason, res.code
        sugg, place, chosen = res.sugg, res.place, res.chosen
        # Performers to save on a scene that has none, besides what it is placed by.
        details = [s for s in res.sure if s["kind"] == "performer" and f'performer:{s["id"]}' != basis_id] \
            if res.was in ("studio", "model") and not chosen and not [p for p in scene.get("performer_ids") or [] if p in performers] else []

        row = {"id": sid, "title": scene.get("title") or "", "status": "move", "basis": basis, "basis_id": basis_id,
               "reason": reason, "codes": [code] if code else [], "notes": [], "suggestions": sugg,
               "dest_folder": rel, "assign": bool(dec.get("assign")) and (basis in ("suggestion", "model") or (basis == "single" and bool(basis_id))) and not str(basis_id).startswith("new_"),
               "details": details, "save_details": [s["id"] for s in details] if dec.get("assign") and dec.get("details") is not False else [],
               "create": bool(dec.get("create")) and basis == "suggestion" and str(basis_id).startswith("new_"),
               "set_title": str(dec.get("title") or "").strip()[:200] if not scene.get("title") else "",
               "manual": basis in ("override", "suggestion", "model") or (basis == "path" and basis_id.startswith("run:")),
               "had": {"studio": scene.get("studio_id"), "performers": sorted(scene.get("performer_ids") or [])} if res.had or basis == "path" else None,
               "files": [], "duplicates": []}
        where = WHERE.get(all_names[0].backed(place["kind"], place["id"], res.texts), "the names") if place else ""
        row["model"] = None if chosen else _model_note(res.answer, row, place, where, res.before, res.rejected, details)
        if place and basis != "model":
            row["model"].update(result="suggested", say=f'The local model read the {place["kind"]} "{place["name"]}" in {where}, but has no other scene for that folder.')
        dest = os.path.join(root, *rel.split("/")) if rel else None
        for f in files:
            row["files"].append({"id": str(f["id"]), "old": f["path"], "new": None, "size": int(f.get("size") or 0),
                                 "sidecars": [], "left": []})
        unit = units.of(first) if o["consolidate"] else None
        row["unit"] = unit if unit and dest and not is_under(unit, dest) and not is_under(dest, unit) else None
        row["whole"] = False                 # a folder with several scenes that goes one level down as it is
        if row["unit"] and not units.single(unit):
            row["whole"] = basis == "path" and norm_key(os.path.basename(unit)) != norm_key(rel.split("/")[-1])
            if row["whole"]:
                sub = folders.path(root, rel.split("/") + [os.path.basename(unit)])
                if sub:
                    row["dest_folder"], dest = sub, os.path.join(root, *sub.split("/"))
            if not row["whole"] or not sub:
                row["unit"], row["whole"] = None, False
        rows.append((row, scene, dest, dec))

    # ── Names, collisions and blockers ────────────────────────────────────────
    moving_from = {f["old"] for r, _, dest, _ in rows if dest for f in r["files"] if not is_under(f["old"], dest)}
    kept_dirs = set()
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

        # A scene alone in its folder takes the folder's other files along, so that nothing is orphaned and the folder ends up empty.
        unit, along, stay, keep = row["unit"], [], [], row["whole"]
        if unit and not keep:
            got = fo.companions(unit, own, disk, lambda p: in_scope(p, o["include"], o["exclude"]), library.get("gallery_folders") or {})
            along, stay = got or ([], [])
            if o["include_gallery_folders"]:         # chosen: the images stay
                stay += [(p, "images stay, as you chose") for p, _ in along if os.path.splitext(p)[1].lower() in IMAGE_EXTS]
                along = [x for x in along if os.path.splitext(x[0])[1].lower() not in IMAGE_EXTS]
            carrier = next(f for f in row["files"] if is_under(f["old"], unit))
            cstem = os.path.splitext(os.path.basename(carrier["old"]))[0]
            side = {os.path.join(os.path.dirname(f["old"]), n) for f in row["files"]
                    for n, _ in find_sidecars(f["old"], disk.listing(os.path.dirname(f["old"])), stems.get(os.path.dirname(f["old"]), {}))[0]}
            # Same-named files next to the video are its sidecars already. In a folder kept whole they also keep their names.
            along = [x for x in along if x[0] not in side]
            ends = [fo.suffix_of(p, unit, (cstem, os.path.basename(unit))) for p, _ in along]
            taken_ends = [p[len(os.path.splitext(carrier["old"])[0]):].casefold() for p in side | {carrier["old"]} if p.startswith(os.path.splitext(carrier["old"])[0])]
            images = sum(os.path.splitext(p)[1].lower() in IMAGE_EXTS for p, _ in along)
            keep = images >= IMAGE_SET_MIN or len(along) > fo.MOST_FLAT or any(len(e.encode()) > 80 for e in ends) \
                or len(set(e.casefold() for e in ends) | set(taken_ends)) < len(ends) + len(taken_ends)
            if keep:
                name = os.path.basename(unit)
                if norm_key(name) == norm_key(os.path.basename(dest)):
                    name = cstem
                name, k = safe_component(name) or cstem, 1
                free = name
                while free.casefold() in _names(dest) or os.path.join(dest, free).casefold() in kept_dirs:
                    k += 1
                    free = f"{name} ({k})"
                dest = os.path.join(dest, free)
                kept_dirs.add(dest.casefold())
            for v in {units.of(f["old"]) for f in row["files"]} - {None, unit}:       # the scene's files are in two folders
                if units.single(v) and not is_under(v, dest) and not is_under(dest, v):
                    more = fo.companions(v, own, disk, lambda p: in_scope(p, o["include"], o["exclude"]), library.get("gallery_folders") or {})
                    stay += [(p, "it is in the folder of the scene's other file") for p, _ in more[0] if p not in side] + more[1] if more else []
            if got is None:
                soft(row, dec, "companions", "Its folder holds too many other files, or one that can't be read; they would stay there")
            elif [p for p, why in stay if why != "images stay, as you chose" and os.path.dirname(p) not in (library.get("gallery_folders") or {})]:
                soft(row, dec, "companions", f"{len(stay)} other {'file' if len(stay) == 1 else 'files'} would stay in its folder: "
                     + _list([os.path.basename(p) for p, _ in stay[:5]]) + (" and more" if len(stay) > 5 else ""))

        moves = []
        for f in row["files"]:
            d, base = os.path.split(f["old"])
            stem, ext = os.path.splitext(base)
            inside = bool(unit) and is_under(d, unit)
            new_dir = d if is_under(d, dest) else os.path.normpath(os.path.join(dest, os.path.relpath(d, unit))) if inside and keep else dest
            new_stem = fo.carried_stem(stem, os.path.relpath(d, os.path.dirname(unit)).split(os.sep)) if inside and not keep and row["basis"] in ("path", "single") else stem
            if dec.get("stem") and len(row["files"]) == 1:
                new_stem = clean_stem(str(dec["stem"]))
            elif o["filenames"] == "clean":
                new_stem = clean_stem(new_stem)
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
            side = [(os.path.join(d, n), x, listing[n][2]) for n, x in side]
            if along and f is carrier:
                if not keep:
                    side += [(p, e, size) for (p, size), e in zip(along, ends)]
            if unit and not row["whole"] and f is carrier:
                gone = {p for p, _ in along}
                f["left"] = [x for x in f["left"] if x["path"] not in gone]
                f["left"] += [{"path": p, "reason": why} for p, why in stay if p not in {x["path"] for x in f["left"]}]
            own_here = own | {p for p, _, _ in side}

            def clash(s):
                for suffix in [ext] + [x for _, x, _ in side]:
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
            f["sidecars"] = [{"old": p, "new": os.path.join(new_dir, new_stem + x), "size": size} for p, x, size in side]
            if along and keep and f is carrier:
                f["sidecars"] += [{"old": p, "new": os.path.join(dest, os.path.relpath(p, unit)), "size": size} for p, size in along]
            if new_stem != stem and not dec.get("stem") and inside and not keep and row["basis"] in ("path", "single"):
                row["notes"].append("Its folder's name goes into the file name, so that it isn't lost")
            moves.append(f)
        if not moves:
            in_place += 1
            continue
        for f in moves:
            new_dir = os.path.dirname(f["new"])
            f["others"] = len([1 for p, _ in along]) if unit and not row["whole"] and f is carrier else 0
            for p in [f["new"]] + [s["new"] for s in f["sidecars"]]:
                planned.setdefault(os.path.dirname(p), {})[os.path.basename(p).casefold()] = p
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
                    if loose_images(d) >= IMAGE_SET_MIN and not (unit and is_under(d, unit) and (row["whole"] or along)):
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

    # A folder with several scenes that goes one level down: its other files go with the last scene, if all of them go.
    whole = {}
    for row in out:
        if row["whole"]:
            whole.setdefault(row["unit"], []).append(row)
    for unit, rs in whole.items():
        own = {p for r in rs for f in r["files"] for p in [f["old"]] + [s["old"] for s in f["sidecars"]]}
        known = {f["path"] for sid in units.scenes[unit] for s in [by_id[sid]] for f in s["files"]}
        got = fo.companions(unit, own | known, disk, lambda p: in_scope(p, o["include"], o["exclude"]), library.get("gallery_folders") or {})
        along, stay = got or ([], [])
        if o["include_gallery_folders"]:
            along = [x for x in along if os.path.splitext(x[0])[1].lower() not in IMAGE_EXTS]
        if not along and not stay and got:
            continue
        last, dest = rs[-1], os.path.join(root, *rs[-1]["dest_folder"].split("/"))
        if got and len(rs) == len(units.scenes[unit]) and all(r["status"] == "move" for r in rs):
            f = next(f for f in last["files"] if is_under(f["old"], unit))
            for p, size in along:
                new = os.path.join(dest, os.path.relpath(p, unit))
                if taken(os.path.dirname(new), os.path.basename(new), own):
                    stay.append((p, "that name is taken there"))
                    continue
                planned.setdefault(os.path.dirname(new), {})[os.path.basename(new).casefold()] = new
                f["sidecars"].append({"old": p, "new": new, "size": size})
                f["others"] += 1
            f["left"] += [{"path": p, "reason": why} for p, why in stay]
        else:
            last["notes"].append(f"{len(along) + len(stay) or 'Many'} other files stay in the folder until all its scenes can go")
    for row in out:
        row.pop("whole"), row.pop("unit")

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

"""Organize: what the folders directly below a library folder say. Part of the planner; changes nothing.

Units finds those folders, Runs the names that several of them start with, and companions() the files that belong to a folder's
only scene. organize_plan.build_plan uses them for the option "consolidate". See README.md, "Fewer folders at the top".
"""

import os
import re
from collections import Counter

import organize_plan as op

MOST_FLAT = 10                     # with more other files than this, a scene keeps its own folder, one level down
MOST_FILES = 1000                  # more than this in a single scene's folder isn't a scene's folder
VIDEO_EXTS = {".mp4", ".m4v", ".mkv", ".mov", ".wmv", ".avi", ".webm", ".flv", ".mpg", ".mpeg", ".ts", ".m2ts", ".mts", ".vob", ".divx", ".asf",
              ".rm", ".rmvb", ".3gp", ".f4v", ".ogv", ".iso"}


class Units:
    """The folders directly below a library folder, or below one of the containers (the folder around all studios, Singles...)."""

    def __init__(self, scenes, roots, containers):
        self.roots, self.containers, self.scenes, self._of = roots, containers, {}, {}
        for s in scenes:
            for f in s["files"]:
                u = self.of(f["path"])
                if u:
                    self.scenes.setdefault(u, set()).add(str(s["id"]))

    def of(self, path):
        """The unit a file is in, or None for one that lies loose."""
        d = os.path.dirname(path)
        if d not in self._of:
            self._of[d] = self._find(d)
        return self._of[d]

    def _find(self, d):
        root = op.root_of(d, self.roots)
        if not root or d == root:
            return None
        parts = os.path.relpath(d, root).split(os.sep)
        top = os.path.join(root, parts[0])
        if top in self.containers:
            if len(parts) < 2:
                return None
            top = os.path.join(top, parts[1])
        return None if any(op.is_under(r, top) for r in self.roots) else top

    def single(self, unit):
        return bool(unit) and len(self.scenes.get(unit, ())) == 1


def lead(text, index):
    """Studios and performers whose whole name a text starts with (a date or number may stand before it): [match of NameIndex.find]."""
    words = op.tokens(text)
    first = next((i for i, w in enumerate(words) if not w.isdigit()), len(words))
    for group in index.find(text, whole=True):
        hits = [m for m in group if m["pos"] == first and not m["weak"]]
        if hits:
            return hits
    return []


def _words(name):
    """[(word as written, its lower case form, something like " - " stands before it)] without numbers in front."""
    s = op._fold(name).replace("&", " and ")
    s = re.sub(r"(?<=[a-z])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", " ", s)
    written = re.findall(r"[^\W\d_]+|\d+", s)
    out = [(w, k, gap) for w, (k, _, gap) in zip(written, op._marked(name))]
    while out and out[0][1].isdigit():
        out.pop(0)
    return out


class Runs:
    """Names that Stash doesn't know and that two or more folders start with: "Jane Roe - Beach", "Jane.Roe.Kitchen.1080p"."""

    def __init__(self, units, common):
        plain = lambda k: not k.isalpha() or k in common or k in op.NO_LAST_NAMES
        words, heads, starts, strong = {u: _words(os.path.basename(u)) for u in units}, {}, {}, set()
        for u, ws in words.items():
            n = next((i for i, w in enumerate(ws) if i and w[2]), len(ws))
            keys = [k for _, k, _ in ws[:n]]
            if 1 <= n <= 4 and all(k.isalpha() for k in keys) and not plain(keys[0]) and (n > 1 or len(keys[0]) >= 4):
                heads.setdefault(tuple(keys), set()).add(u)
                if n < len(ws):
                    strong.add(tuple(keys))         # a name with something after it, set apart
            two = tuple(k for _, k, _ in ws[:2])
            if len(two) == 2 and min(map(len, two)) > 1 and not any(map(plain, two)):
                starts.setdefault(two, set()).add(u)
        members = {}
        for u, ws in words.items():
            for n in range(min(4, len(ws)), 0, -1):
                key = tuple(k for _, k, _ in ws[:n])
                if (key in strong and (n > 1 or u in heads[key])) or u in starts.get(key, ()):
                    members.setdefault(key, set()).add(u)
        self.name = {}                              # {unit: the name it is grouped under}
        for u, ws in words.items():
            for n in range(min(4, len(ws)), 0, -1):
                key = tuple(k for _, k, _ in ws[:n])
                if u in members.get(key, ()) and len(members[key]) > 1:
                    self.name[u] = self._written(key, [words[x] for x in members[key]])
                    break

    @staticmethod
    def _written(key, lists):
        """The spelling most folders use, one with capitals if there is any."""
        seen = Counter(" ".join(w for w, _, _ in ws[:len(key)]) for ws in lists)
        best = min(seen, key=lambda s: (s == s.lower(), s == s.upper(), -seen[s], s))
        return best.title() if best in (best.lower(), best.upper()) else best


def companions(unit, own, disk, usable, galleries):
    """(files, stay) in a scene's folder besides its own files: files is [(path, size)] that go along, stay is [(path, reason)].
    None if there are too many, or a folder can't be read."""
    files, stay, stack = [], [], [unit]
    while stack:
        d = stack.pop()
        entries = disk.listing(d)
        if entries is None:
            return None
        for name in sorted(entries):
            is_dir, is_link, size = entries[name]
            p, ext = os.path.join(d, name), os.path.splitext(name)[1].lower()
            if p in own:
                continue
            if is_link:
                stay.append((p, "it is a link"))
            elif is_dir:
                stack.append(p)
            elif not usable(p):
                stay.append((p, "it is in a folder you left out"))
            elif ext in (".zip", ".cbz"):
                stay.append((p, "gallery archives aren't moved by Organize"))
            elif ext in VIDEO_EXTS:
                stay.append((p, "a video that isn't part of this scene; scan the library if Stash doesn't know it"))
            elif ext in op.IMAGE_EXTS and d in galleries:
                stay.append((p, "its folder is a gallery in Stash"))
            else:
                files.append((p, size))
            if len(files) + len(stay) > MOST_FILES:
                return None
    return sorted(files), sorted(stay)


def suffix_of(path, unit, stems):
    """What a companion is called after the scene's own name: "Scene.nfo" -> ".nfo", "cover.jpg" -> ".cover.jpg"."""
    name = os.path.basename(path)
    for s in stems:
        if name.casefold().startswith(s.casefold() + "."):
            return name[len(s):]
    return "." + os.path.relpath(path, unit).replace(os.sep, " ").lstrip(".")


SAY_NOTHING = {"single", "singles", "sub", "subs", "subfolder", "scene", "scenes"}


def carried_stem(stem, folders):
    """The file's name with what only the names of its folders say (outermost first): nothing is lost when they go."""
    for folder in reversed(folders):
        have, more = op.tokens(stem), op.tokens(folder)
        if len(op.key_of(folder)) < 3 or all(w.isdigit() or w in op.COMMON_WORDS or w in SAY_NOTHING for w in more):
            continue                                # "new", "1080p"
        if not set(more) - set(have) or op.key_of(folder) in op.key_of(stem):
            continue
        stem = folder if have and not set(have) - set(more) else op._trim_bytes(folder, op.MAX_FOLDER_BYTES).rstrip(" .-") + " - " + stem
    return stem

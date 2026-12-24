#!/usr/bin/env python3
"""MRStash Sourcerer: fill Stash scenes from where their files came from.

Two features, both driven from the plugin's modal (the wand button in Stash's navbar):

Civitai collection sync (civitai_sync.py)
    Downloads Civitai collections into library folders over time, with the same pacing, backoff,
    archives and sidecars as Civitai Collection Sync, then asks Stash to scan the new files.

Civitai info
    Civitai Collection Sync (or the sync above) writes a `.json` sidecar next to every file it downloads
    (`48213380.mp4` -> `48213380.json`). For each scene whose file has one, this fills in

        title       the post title (or the uploaded filename when there is none)
        details     the post description as text, the prompt, the creator and the links
        date        published (or created) date
        code        the Civitai image id
        urls        image page, post page, creator profile (added; existing URLs are kept)
        studio      the creator, as a studio named after the Civitai username (optional
                    parent studio "Civitai"), or a performer, or both
        tags        the image's Civitai tags and the post's tags (added; existing tags kept)

    Only empty fields are filled unless "overwrite" is on; URLs and tags are only ever added,
    so a second run changes nothing. Ported from CivitaiCollectionSync's CivitaiSceneInfo
    plugin; the rules are the same.

Folder tags
    Rules saved by the Folder Tags tab (`folder_tag_rules` setting, a JSON list) say "every
    scene/image/gallery under this folder gets these tags". The Create.Post hooks apply them to
    new files as a scan finds them, and the "Apply folder tag rules" task re-applies them to
    everything already in the library. Same rule format as MRStashSanitize's Folder Tags tab.

Plugin modes (`args.mode`):
    civitai_preview         dry run over the library -> assets/civitai_report.json
    civitai_apply           apply to `args.scene_ids` ("all" or comma-separated ids)
    folder_rules_apply      re-apply every folder tag rule to what's already in its folder
    civitai_lookup          scenes named after a Civitai image id without a sidecar: query Civitai,
                            write the sidecar, fill the scene (`scene_ids`, `max`, `dry_run`)
    collections_list        the Civitai account's collections -> assets/civitai_collections.json
    collections_add         set up `collection` (id or link) to sync into `folder`
    collections_remove      stop syncing `collection` (its files stay)
    collections_recheck     forget what `collection` downloaded, so the next run re-checks it
    collections_status      refresh assets/civitai_sync.json (sizes, files and bytes on disk, backoff)
    collections_sync        the sync loop: a round every few hours, stepping aside for other jobs
    collections_sync_once   finish or start one round (`collection`: just that one, now)
    collections_stop        stop the loop
    collections_import      take over Civitai Collection Sync's (Docker) collections and archives:
                            `source` (its state folder), `map` (/media=/stash/path), `dry_run`
    civitai_recipes         the generation recipes in the library's sidecars -> assets/civitai_recipes.json,
                            for LewdGen's known-good recipes (also after each sync round and look-up)
    (hookContext)           Scene/Image/Gallery.Create.Post: folder rules, plus Civitai info
                            for new scenes unless civitai_disable_hook is on

It also runs from a shell for the Civitai part: `python3 MRStashSourcerer.py --help`.
Standard library only, so it runs inside the Stash container as it is.
"""
import argparse
import html
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from html.parser import HTMLParser

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import civitai_sync  # noqa: E402

PLUGIN_ID = "MRStashSourcerer"
SCHEMA_PREFIX = "civitai-collection-sync/"
SITE = "https://civitai.com"
IMAGE_CDN = "https://image.civitai.com/xG1nkqKTMzGDvpLrqFT7WA"
LINK_TAGS = 40   # at most this many tags per scene get an "open in a new tab" link in the preview
CREATOR_MODES = ("studio", "performer", "both", "none")
TAG_MODES = ("all", "existing", "none")

PLUGIN_DIR = os.path.dirname(os.path.abspath(__file__))
ASSETS_DIR = os.path.join(PLUGIN_DIR, "assets")
STATUS_FILE = "civitai_status.json"
RUN_ID = ""                       # set from args.run_id; echoed in the status so the UI knows it's its run
REPORT_FILE = "civitai_report.json"


# ---------------------------------------------------------------- logging

class Log:
    """Plain lines for the shell; Stash's level-prefixed stderr lines in plugin mode."""

    def __init__(self, plugin=False, verbose=False):
        self.plugin, self.verbose = plugin, verbose

    def _out(self, level, msg):
        if self.plugin:
            for line in str(msg).splitlines() or [""]:
                sys.stderr.write(f"\x01{level}\x02{line}\n")
            sys.stderr.flush()
        else:
            stream = sys.stderr if level in "we" else sys.stdout
            prefix = {"w": "warning: ", "e": "error: "}.get(level, "")
            stream.write(f"{prefix}{msg}\n")
            stream.flush()

    def debug(self, msg):
        if self.verbose:
            self._out("d", msg)

    def info(self, msg):
        self._out("i", msg)

    def warning(self, msg):
        self._out("w", msg)

    def error(self, msg):
        self._out("e", msg)

    def progress(self, frac):
        if self.plugin:
            sys.stderr.write(f"\x01p\x02{max(0.0, min(1.0, frac)):.3f}\n")
            sys.stderr.flush()


# ---------------------------------------------------------------- assets (read by the UI)

def write_asset(name, data):
    os.makedirs(ASSETS_DIR, exist_ok=True)
    tmp = os.path.join(ASSETS_DIR, name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh)
    os.replace(tmp, os.path.join(ASSETS_DIR, name))


def read_asset(name):
    try:
        with open(os.path.join(ASSETS_DIR, name), encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def write_status(status, message, progress, **extra):
    write_asset(STATUS_FILE, dict({"status": status, "message": message,
                                   "progress": int(progress), "updated_at": int(time.time()),
                                   "run_id": RUN_ID}, **extra))


# ---------------------------------------------------------------- sidecars

def sidecar_path(media_path):
    """Same rule as collsync/sidecar.py: `x.mp4` -> `x.json`, a JSON file -> `x.civitai.json`."""
    base, ext = os.path.splitext(media_path)
    return base + (".civitai.json" if ext.lower() == ".json" else ".json")


def load_sidecar(path):
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return None
    if isinstance(data, dict) and str(data.get("schema") or "").startswith(SCHEMA_PREFIX):
        return data
    return None


def sidecar_for(media_path):
    """The sidecar of a media file, if it has one written by Civitai Collection Sync."""
    side = sidecar_path(media_path)
    data = load_sidecar(side) if os.path.isfile(side) else None
    if data and data.get("file") and data["file"] != os.path.basename(media_path):
        return None
    return data


class PathMap:
    """--map STASH_PREFIX=LOCAL_PREFIX: where this machine sees the files Stash sees."""

    def __init__(self, pairs=()):
        self.pairs = []
        for p in pairs:
            if "=" not in p:
                raise ValueError(f"--map wants STASH_PATH=LOCAL_PATH, got {p!r}")
            s, l = p.split("=", 1)
            self.pairs.append((s.rstrip("/") or "/", l.rstrip("/") or "/"))

    def local(self, stash_path):
        for s, l in sorted(self.pairs, key=lambda x: -len(x[0])):
            if stash_path == s or stash_path.startswith(s + "/"):
                return l + stash_path[len(s):]
        return stash_path

    def stash_prefixes(self):
        return [s for s, _ in self.pairs]


def find_sidecar(paths, pmap):
    """The sidecar dict of the first file of a scene that has one, else None."""
    for p in paths:
        data = sidecar_for(pmap.local(p))
        if data:
            return data
    return None


# ---------------------------------------------------------------- sidecar -> scene values

class _Text(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []

    def handle_starttag(self, tag, attrs):
        if tag in ("br", "p", "div", "li", "h1", "h2", "h3", "h4", "ul", "ol"):
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in ("p", "div", "li", "h1", "h2", "h3", "h4"):
            self.parts.append("\n")

    def handle_data(self, data):
        self.parts.append(data)


def html_to_text(value):
    if not isinstance(value, str) or not value.strip():
        return ""
    if "<" not in value:
        return html.unescape(value).strip()
    p = _Text()
    p.feed(value)
    p.close()
    text = "".join(p.parts)
    text = re.sub(r"[ \t]+\n", "\n", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def _dig(d, *keys):
    for k in keys:
        if not isinstance(d, dict):
            return None
        d = d.get(k)
    return d


def creator(side):
    """{"username", "url", "avatar_url"} of the file's author, or None."""
    a = side.get("author") if isinstance(side.get("author"), dict) else None
    raw = _dig(side, "civitai", "image", "user") or _dig(side, "civitai", "model", "user") or {}
    name = (a or {}).get("username") or (raw.get("username") if isinstance(raw, dict) else None)
    if not name:
        return None
    avatar = (a or {}).get("avatar_url")
    img = raw.get("image") if isinstance(raw, dict) else None
    if not avatar and isinstance(img, str) and img.strip():
        img = img.strip()
        avatar = img if img.startswith(("http://", "https://")) else f"{IMAGE_CDN}/{img}/width=256/avatar.jpeg"
    return {"username": name, "url": (a or {}).get("url") or f"{SITE}/user/{name}", "avatar_url": avatar}


def _dedupe(items):
    out, seen = [], set()
    for i in items:
        if isinstance(i, str) and i.strip() and i.strip().lower() not in seen:
            seen.add(i.strip().lower())
            out.append(i.strip())
    return out


def scene_values(side, opts):
    """What the sidecar says each scene field should be (None/[] where it says nothing)."""
    who = creator(side)
    post = side.get("post") if isinstance(side.get("post"), dict) else {}
    coll = side.get("collection") if isinstance(side.get("collection"), dict) else {}
    model = side.get("model") if isinstance(side.get("model"), dict) else {}

    title = side.get("title")
    if not title and side.get("name"):
        stem = os.path.splitext(side["name"])[0]
        # "ComfyUI_00042_" or a bare id says nothing; a real upload name does
        if stem and not re.fullmatch(r"(?i)(comfyui|image|video|untitled|\d+)[_\- ]*\d*[_\- ]*", stem):
            title = stem

    date = side.get("published_at") or side.get("created_at") or _dig(side, "version", "published_at")
    date = date[:10] if isinstance(date, str) and re.match(r"\d{4}-\d{2}-\d{2}", date) else None

    urls = _dedupe([side.get("page_url"), post.get("url"), model.get("url"), who and who["url"]])

    lines = []
    desc = html_to_text(side.get("description"))
    if desc:
        lines += [desc, ""]
    if opts.include_prompt and side.get("prompt"):
        lines.append(f"Prompt: {side['prompt'].strip()}")
        if side.get("negative_prompt"):
            lines.append(f"Negative prompt: {side['negative_prompt'].strip()}")
        lines.append("")
    if who:
        lines.append(f"Creator: {who['username']} - {who['url']}")
    if side.get("page_url"):
        lines.append(f"Civitai: {side['page_url']}")
    if coll.get("name"):
        lines.append(f"Collection: {coll['name']}" + (f" - {coll['url']}" if coll.get("url") else ""))
    details = "\n".join(lines).strip() or None

    tags = []
    if opts.tag_mode != "none":
        tags = _dedupe(list(side.get("post_tags") or []) + list(side.get("tags") or []))
        if opts.max_tags and opts.max_tags > 0:
            tags = tags[:opts.max_tags]
    tags = _dedupe(tags + list(opts.extra_tags or []))

    return {
        "title": title or None,
        "details": details,
        "date": date,
        "code": str(side["id"]) if side.get("id") is not None else None,
        "urls": urls,
        "creator": who,
        "tags": tags,
    }


# ---------------------------------------------------------------- Stash GraphQL

class StashError(RuntimeError):
    pass


class Stash:
    def __init__(self, url, api_key=None, cookie=None, timeout=60):
        url = url.rstrip("/")
        self.url = url if url.endswith("/graphql") else url + "/graphql"
        self.headers = {"Content-Type": "application/json", "Accept": "application/json"}
        if api_key:
            self.headers["ApiKey"] = api_key
        elif cookie:
            self.headers["Cookie"] = cookie
        self.timeout = timeout

    def gql(self, query, variables=None):
        body = json.dumps({"query": query, "variables": variables or {}}).encode()
        req = urllib.request.Request(self.url, data=body, headers=self.headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            raise StashError(f"Stash answered HTTP {exc.code} ({exc.reason})") from None
        except (urllib.error.URLError, OSError, ValueError) as exc:
            raise StashError(f"can't reach Stash at {self.url}: {exc}") from None
        if payload.get("errors"):
            raise StashError("; ".join(e.get("message", str(e)) for e in payload["errors"]))
        return payload.get("data") or {}

    # -- scenes
    def scene_ids(self, path_filters=(), per_page=500):
        """(id, [file paths]) for every scene, or those whose path contains one of path_filters."""
        q = """query($f: FindFilterType, $sf: SceneFilterType) {
          findScenes(filter: $f, scene_filter: $sf) { count scenes { id files { path } } } }"""
        seen = set()
        for flt in (list(path_filters) or [None]):
            sf = {"path": {"value": flt, "modifier": "INCLUDES"}} if flt else None
            page = 1
            while True:
                data = self.gql(q, {"f": {"page": page, "per_page": per_page, "sort": "id",
                                          "direction": "ASC"}, "sf": sf})["findScenes"]
                for s in data["scenes"]:
                    if s["id"] not in seen:
                        seen.add(s["id"])
                        yield s["id"], [f["path"] for f in s.get("files") or []]
                if page * per_page >= data["count"] or not data["scenes"]:
                    break
                page += 1

    def scene(self, sid):
        q = """query($id: ID!) { findScene(id: $id) {
          id title details date code urls
          studio { id name } tags { id name } performers { id name } files { path } } }"""
        return self.gql(q, {"id": sid}).get("findScene")

    def update_scene(self, inp):
        self.gql("mutation($i: SceneUpdateInput!) { sceneUpdate(input: $i) { id } }", {"i": inp})

    # -- tags, studios, performers
    def all_tags(self):
        q = "query { findTags(filter: {per_page: -1}) { tags { id name aliases } } }"
        out = {}
        for t in self.gql(q)["findTags"]["tags"]:
            out.setdefault(t["name"].lower(), t["id"])
            for a in t.get("aliases") or ():
                out.setdefault(a.lower(), t["id"])
        return out

    def create_tag(self, name):
        return self.gql("mutation($i: TagCreateInput!) { tagCreate(input: $i) { id } }",
                        {"i": {"name": name}})["tagCreate"]["id"]

    def find_named(self, kind, name):
        field, ftype, farg, key = {"studio": ("findStudios", "StudioFilterType", "studio_filter", "studios"),
                                   "performer": ("findPerformers", "PerformerFilterType",
                                                 "performer_filter", "performers")}[kind]
        q = f"""query($f: {ftype}) {{ {field}(filter: {{per_page: 50}}, {farg}: $f) {{ {key} {{ id name }} }} }}"""
        for e in self.gql(q, {"f": {"name": {"value": name, "modifier": "EQUALS"}}})[field][key]:
            if e["name"].lower() == name.lower():
                return e["id"]
        return None

    def create_named(self, kind, inp):
        """studioCreate / performerCreate. Older Stash has `url` instead of `urls`, and a
        failing avatar download shouldn't stop the create: retry without each."""
        mut, typ = {"studio": ("studioCreate", "StudioCreateInput"),
                    "performer": ("performerCreate", "PerformerCreateInput")}[kind]
        q = f"mutation($i: {typ}!) {{ {mut}(input: $i) {{ id }} }}"
        attempts = [dict(inp)]
        if inp.get("urls"):
            old = {k: v for k, v in inp.items() if k != "urls"}
            old["url"] = inp["urls"][0]
            attempts.append(old)
        if inp.get("image"):
            attempts += [{k: v for k, v in a.items() if k != "image"} for a in list(attempts)]
        last = None
        for a in attempts:
            try:
                return self.gql(q, {"i": a})[mut]["id"]
            except StashError as exc:
                last = exc
        raise last

    def plugin_settings(self, plugin_id=PLUGIN_ID):
        try:
            return (self.gql("query { configuration { plugins } }")["configuration"]["plugins"] or {}).get(plugin_id) or {}
        except (StashError, KeyError, TypeError):
            return {}


# ---------------------------------------------------------------- Civitai: planning and applying

class Options:
    def __init__(self, dry_run=False, overwrite=False, creator_as="studio", parent_studio="Civitai",
                 tag_mode="all", max_tags=0, extra_tags=(), include_prompt=True):
        if creator_as not in CREATOR_MODES:
            raise ValueError(f"creator_as must be one of {', '.join(CREATOR_MODES)}")
        if tag_mode not in TAG_MODES:
            raise ValueError(f"tag mode must be one of {', '.join(TAG_MODES)}")
        self.dry_run, self.overwrite = dry_run, overwrite
        self.creator_as, self.parent_studio = creator_as, (parent_studio or "").strip()
        self.tag_mode, self.max_tags = tag_mode, int(max_tags or 0)
        self.extra_tags = [t for t in extra_tags if t]
        self.include_prompt = include_prompt


def _short(v, n=60):
    v = str(v).replace("\n", " ")
    return repr(v if len(v) <= n else v[:n - 1] + "…")


class Applier:
    """Works out and applies the update for one scene at a time; remembers tags, studios and
    performers it looked up or created so a whole-library run asks Stash once per name."""

    def __init__(self, stash, opts, log):
        self.stash, self.opts, self.log = stash, opts, log
        self._tags = None
        self._named = {}           # (kind, lower name) -> id, or a "new:<name>" placeholder in dry runs
        self._missing = set()      # (kind, lower name) looked up for links and not in Stash
        self.counts = {"updated": 0, "unchanged": 0, "no_sidecar": 0, "failed": 0}

    # -- lookups (create when not a dry run)
    def tag_id(self, name):
        if self._tags is None:
            self._tags = self.stash.all_tags()
        key = name.lower()
        if key in self._tags:
            return self._tags[key], False
        if self.opts.tag_mode == "existing":
            return None, False
        if self.opts.dry_run:
            self._tags[key] = f"new:{name}"
        else:
            self._tags[key] = self.stash.create_tag(name)
        return self._tags[key], True

    def named_id(self, kind, name, extra=None):
        key = (kind, name.lower())
        if key in self._named:
            return self._named[key], False
        found = self.stash.find_named(kind, name)
        if found:
            self._named[key] = found
            return found, False
        if self.opts.dry_run:
            self._named[key] = f"new:{name}"
        else:
            self._named[key] = self.stash.create_named(kind, dict({"name": name}, **(extra or {})))
        return self._named[key], True

    def creator_studio(self, who):
        extra = {"urls": [who["url"]]}
        if who.get("avatar_url"):
            extra["image"] = who["avatar_url"]
        notes = []
        if self.opts.parent_studio:
            pid, made = self.named_id("studio", self.opts.parent_studio, {"urls": [SITE]})
            if made:
                notes.append(f"new studio {self.opts.parent_studio!r}")
            if not str(pid).startswith("new:"):
                extra["parent_id"] = pid
        sid, made = self.named_id("studio", who["username"], extra)
        if made:
            notes.append(f"new studio {who['username']!r} ({who['url']})")
        return sid, made, notes

    def existing_id(self, kind, name):
        """Stash id of the studio/performer called name, or None. Never creates one; asks Stash at
        most once per name (shares named_id's cache)."""
        key = (kind, name.lower())
        hit = self._named.get(key)
        if hit is not None:
            return None if str(hit).startswith("new:") else hit
        if key in self._missing:
            return None
        found = self.stash.find_named(kind, name)
        if found:
            self._named[key] = found
        else:
            self._missing.add(key)
        return found

    def links(self, scene, side):
        """What the UI's "open in a new tab" links need (task #591): the creator with the Stash
        studio/performer named after them and their Civitai profile, and the sidecar's tags (at
        most LINK_TAGS) with their Stash ids. Ids are None for what isn't in Stash yet."""
        who = creator(side)
        out = {"creator": None, "tags": []}
        if who:
            name = who["username"].lower()
            cur = scene.get("studio")
            studio = cur["id"] if cur and (cur.get("name") or "").lower() == name else None
            if not studio and self.opts.creator_as in ("studio", "both"):
                studio = self.existing_id("studio", who["username"])
            perf = next((p["id"] for p in scene.get("performers") or [] if (p.get("name") or "").lower() == name), None)
            if not perf and self.opts.creator_as in ("performer", "both"):
                perf = self.existing_id("performer", who["username"])
            out["creator"] = {"username": who["username"], "url": who["url"], "studio_id": studio, "performer_id": perf}
        if self._tags is None:
            self._tags = self.stash.all_tags()
        have = {(t.get("name") or "").lower(): t["id"] for t in scene.get("tags") or []}
        for n in _dedupe(list(side.get("post_tags") or []) + list(side.get("tags") or []))[:LINK_TAGS]:
            tid = have.get(n.lower()) or self._tags.get(n.lower())
            out["tags"].append({"name": n, "id": None if tid is None or str(tid).startswith("new:") else str(tid)})
        return out

    # -- one scene
    def plan(self, scene, side):
        """(SceneUpdateInput without unchanged fields, [human-readable changes], diff for the UI)."""
        want = scene_values(side, self.opts)
        inp, changes, diff = {}, [], {}
        for f in ("title", "details", "date", "code"):
            new, cur = want[f], scene.get(f) or None
            if new and new != cur and (cur is None or self.opts.overwrite):
                inp[f] = new
                diff[f] = {"from": cur, "to": new}
                changes.append(f"{f}={_short(new)}" if f != "details" else "details")

        cur_urls = list(scene.get("urls") or [])
        add = [u for u in want["urls"] if u not in cur_urls]
        if add:
            inp["urls"] = cur_urls + add
            diff["urls"] = add
            changes.append(f"+{len(add)} url{'s' * (len(add) != 1)}")

        who = want["creator"]
        if who and self.opts.creator_as in ("studio", "both"):
            cur = scene.get("studio")
            if not cur or (self.opts.overwrite and cur["name"].lower() != who["username"].lower()):
                sid, made, notes = self.creator_studio(who)
                inp["studio_id"] = sid
                diff["studio"] = {"from": cur and cur["name"], "to": who["username"], "new": made}
                changes += notes + [f"studio={who['username']}"]
        if who and self.opts.creator_as in ("performer", "both"):
            cur = scene.get("performers") or []
            if not any(p["name"].lower() == who["username"].lower() for p in cur):
                extra = {"urls": [who["url"]], "details": f"Civitai creator: {who['url']}"}
                if who.get("avatar_url"):
                    extra["image"] = who["avatar_url"]
                pid, made = self.named_id("performer", who["username"], extra)
                inp["performer_ids"] = [p["id"] for p in cur] + [pid]
                diff["performer"] = {"to": who["username"], "new": made}
                changes.append(("new " if made else "") + f"performer={who['username']}")

        cur_tags = scene.get("tags") or []
        cur_ids = {t["id"] for t in cur_tags}
        cur_names = {t["name"].lower() for t in cur_tags}
        new_ids, new_names, created = [], [], []
        for name in want["tags"]:
            if name.lower() in cur_names:
                continue
            tid, made = self.tag_id(name)
            if tid is None or tid in cur_ids or tid in new_ids:
                continue
            new_ids.append(tid)
            new_names.append(name)
            if made:
                created.append(name)
        if new_ids:
            inp["tag_ids"] = [t["id"] for t in cur_tags] + new_ids
            diff["tags"] = [{"name": n, "new": n in created} for n in new_names]
            changes.append(f"+{len(new_ids)} tag{'s' * (len(new_ids) != 1)} ({', '.join(new_names[:8])}"
                           f"{', ...' if len(new_names) > 8 else ''})")
            if created:
                changes.append(f"{len(created)} new tag{'s' * (len(created) != 1)}")
        return inp, changes, diff

    def apply(self, scene, side):
        """Plans (and, unless a dry run, writes) one scene. Returns the report entry or None."""
        inp, changes, diff = self.plan(scene, side)
        where = (scene.get("files") or [{}])[0].get("path", "")
        if not inp:
            self.counts["unchanged"] += 1
            self.log.debug(f"scene {scene['id']} up to date: {where}")
            return None
        if not self.opts.dry_run:
            inp["id"] = scene["id"]
            self.stash.update_scene(inp)
        self.counts["updated"] += 1
        verb = "would update" if self.opts.dry_run else "updated"
        self.log.info(f"{verb} scene {scene['id']} {where}: {'; '.join(changes)}")
        entry = {"scene_id": str(scene["id"]), "path": where, "title": scene.get("title") or "",
                 "civitai_url": side.get("page_url"), "changes": changes, "diff": diff}
        if self.opts.dry_run:     # only the preview's list shows them; the scan hook shouldn't pay for them
            entry["links"] = self.links(scene, side)
        return entry

    def summary(self):
        c = self.counts
        verb = "would update" if self.opts.dry_run else "updated"
        return (f"{verb} {c['updated']}, already up to date {c['unchanged']}, "
                f"without a sidecar {c['no_sidecar']}, failed {c['failed']}")


def run_library(applier, pmap, path_filters=(), on_progress=None):
    """Every scene (or those under path_filters). Returns the report entries."""
    log = applier.log
    ids = list(applier.stash.scene_ids(path_filters))
    log.info(f"looking at {len(ids)} scene{'s' * (len(ids) != 1)}"
             + (f" under {', '.join(path_filters)}" if path_filters else "")
             + (" (dry run, nothing is written)" if applier.opts.dry_run else ""))
    entries = []
    for n, (sid, paths) in enumerate(ids, 1):
        if n % 25 == 0:
            log.progress(n / max(len(ids), 1))
            if on_progress:
                on_progress(n, len(ids))
        data = find_sidecar(paths, pmap)
        if not data:
            applier.counts["no_sidecar"] += 1
            continue
        try:
            scene = applier.stash.scene(sid)
            entry = scene and applier.apply(scene, data)
            if entry:
                entries.append(entry)
        except StashError as exc:
            applier.counts["failed"] += 1
            log.error(f"scene {sid}: {exc}")
    log.progress(1.0)
    log.info(applier.summary())
    return entries


def run_one(applier, scene_id, pmap):
    """One scene by id. Returns (entry or None, reason)."""
    scene = applier.stash.scene(scene_id)
    if not scene:
        return None, "scene not found"
    data = find_sidecar([f["path"] for f in scene.get("files") or []], pmap)
    if not data:
        applier.counts["no_sidecar"] += 1
        applier.log.debug(f"scene {scene_id}: no Civitai sidecar next to its file")
        return None, "no sidecar"
    entry = applier.apply(scene, data)
    return entry, "updated" if entry else "up to date"


# ---------------------------------------------------------------- settings

def _bool(v, default=False):
    if v is None or v == "":
        return default
    if isinstance(v, bool):
        return v
    return str(v).strip().lower() in ("1", "true", "yes", "on")


def options_from_settings(s, dry_run=False):
    creator_as = str(s.get("civitai_creator_as") or "studio").strip().lower()
    tag_mode = str(s.get("civitai_tag_mode") or "all").strip().lower()
    parent = s.get("civitai_parent_studio")
    try:
        max_tags = int(s.get("civitai_max_tags") or 0)
    except (TypeError, ValueError):
        max_tags = 0
    return Options(
        dry_run=dry_run, overwrite=_bool(s.get("civitai_overwrite")),
        creator_as=creator_as if creator_as in CREATOR_MODES else "studio",
        parent_studio="Civitai" if parent is None or parent == "" else (
            "" if str(parent).strip().lower() in ("-", "none") else str(parent)),
        tag_mode=tag_mode if tag_mode in TAG_MODES else "all",
        max_tags=max_tags,
        extra_tags=[t.strip() for t in str(s.get("civitai_extra_tags") or "").split(",") if t.strip()],
        include_prompt=not _bool(s.get("civitai_skip_prompt")))


def path_filters_from_settings(s):
    return [p.strip() for p in str(s.get("civitai_path_filter") or "").split(",") if p.strip()]


# ---------------------------------------------------------------- folder tag rules
#
# Saved by the Folder Tags tab as a JSON list in the folder_tag_rules setting:
#   [{"folder_path": "/data/Inbox", "tags": [{"id": "12", "name": "Inbox"}],
#     "kinds": ["scenes", "images", "galleries"]}]

FOLDER_RULES_SETTING = "folder_tag_rules"
ALL_KINDS = ["scenes", "images", "galleries"]

# hook entity -> (rule kind, find query, bulk mutation, bulk input type, path fields)
HOOK_ENTITIES = {
    "Scene":   ("scenes",    "findScene",   "bulkSceneUpdate",   "BulkSceneUpdateInput",   "files { path }"),
    "Image":   ("images",    "findImage",   "bulkImageUpdate",   "BulkImageUpdateInput",   "files { path }"),
    "Gallery": ("galleries", "findGallery", "bulkGalleryUpdate", "BulkGalleryUpdateInput", "files { path } folder { path }"),
}

# rule kind -> (find many, filter arg, filter type, list key, bulk mutation, bulk input type)
KIND_QUERIES = {
    "scenes":    ("findScenes",    "scene_filter",   "SceneFilterType",   "scenes",    "bulkSceneUpdate",   "BulkSceneUpdateInput"),
    "images":    ("findImages",    "image_filter",   "ImageFilterType",   "images",    "bulkImageUpdate",   "BulkImageUpdateInput"),
    "galleries": ("findGalleries", "gallery_filter", "GalleryFilterType", "galleries", "bulkGalleryUpdate", "BulkGalleryUpdateInput"),
}
BULK_CHUNK = 200


def parse_rules(settings):
    raw = settings.get(FOLDER_RULES_SETTING) or "[]"
    try:
        rules = json.loads(raw) if isinstance(raw, str) else raw
    except ValueError:
        return []
    if not isinstance(rules, list):
        return []
    return [r for r in rules
            if isinstance(r, dict) and r.get("folder_path") and isinstance(r.get("tags"), list)]


def path_is_under(path, folder):
    """True if path is folder itself or anywhere below it (/ or \\ separators)."""
    folder = folder.rstrip("/\\")
    if path == folder:
        return True
    return path.startswith(folder) and path[len(folder):len(folder) + 1] in ("/", "\\")


def rule_tag_ids(rule):
    out = []
    for t in rule.get("tags") or []:
        tid = str(t.get("id", "")) if isinstance(t, dict) else ""
        if tid and tid not in out:
            out.append(tid)
    return out


def matching_tag_ids(rules, kind, paths):
    tag_ids = []
    for rule in rules:
        if kind not in (rule.get("kinds") or ALL_KINDS):
            continue
        if not any(path_is_under(p, rule["folder_path"]) for p in paths):
            continue
        for tid in rule_tag_ids(rule):
            if tid not in tag_ids:
                tag_ids.append(tid)
    return tag_ids


def hook_folder_tags(stash, rules, hook_type, item_id, log):
    """Adds the tags of every rule matching a new scene/image/gallery. Returns the tag ids added."""
    entity = hook_type.split(".")[0]
    if entity not in HOOK_ENTITIES or not item_id or not rules:
        return []
    kind, find, bulk, input_type, fields = HOOK_ENTITIES[entity]
    item = stash.gql(f"query Item($id: ID!) {{ {find}(id: $id) {{ {fields} }} }}", {"id": str(item_id)}).get(find)
    if not item:
        log.warning(f"{entity} {item_id} not found for the folder tag hook")
        return []
    paths = [f["path"] for f in item.get("files") or []]
    if item.get("folder"):
        paths.append(item["folder"]["path"])
    tag_ids = matching_tag_ids(rules, kind, paths)
    if tag_ids:
        stash.gql(f"mutation Tag($input: {input_type}!) {{ {bulk}(input: $input) {{ id }} }}",
                  {"input": {"ids": [str(item_id)], "tag_ids": {"ids": tag_ids, "mode": "ADD"}}})
        log.info(f"folder tags: added tag ids {tag_ids} to {entity} {item_id}")
    return tag_ids


def find_folder_by_path(stash, path):
    for p in dict.fromkeys([path, path.rstrip("/\\")]):
        if not p:
            continue
        try:
            f = stash.gql("query F($path: String) { findFolder(path: $path) { id path } }", {"path": p}).get("findFolder")
        except StashError:
            f = None
        if f:
            return f
    return None


def kind_filter(kind, folder):
    """Everything in folder or below (same filter as the Folder Tags tab)."""
    pf = {"value": [folder["id"]], "modifier": "INCLUDES", "depth": -1}
    if kind == "galleries":
        return {"parent_folder": pf, "OR": {"folders_filter": {"path": {"value": folder["path"], "modifier": "EQUALS"}}}}
    return {"files_filter": {"parent_folder": pf}}


def apply_rule(stash, rule, log):
    """Adds a rule's tags to everything already under its folder. Returns {kind: count} or a reason."""
    folder = find_folder_by_path(stash, rule["folder_path"])
    if not folder:
        return "folder not found (not scanned yet?)"
    tag_ids = rule_tag_ids(rule)
    if not tag_ids:
        return "no tags"
    done = {}
    for kind in rule.get("kinds") or ALL_KINDS:
        if kind not in KIND_QUERIES:
            continue
        find, farg, ftype, key, bulk, binput = KIND_QUERIES[kind]
        d = stash.gql(f"query I($f: {ftype}) {{ {find}({farg}: $f, filter: {{ per_page: -1 }}) {{ {key} {{ id }} }} }}",
                      {"f": kind_filter(kind, folder)})
        ids = [x["id"] for x in d[find][key]]
        for i in range(0, len(ids), BULK_CHUNK):
            stash.gql(f"mutation B($input: {binput}!) {{ {bulk}(input: $input) {{ id }} }}",
                      {"input": {"ids": ids[i:i + BULK_CHUNK], "tag_ids": {"ids": tag_ids, "mode": "ADD"}}})
        done[kind] = len(ids)
    log.info(f"folder rule {rule['folder_path']}: " + ", ".join(f"{n} {k}" for k, n in done.items()))
    return done


# ---------------------------------------------------------------- Stash plugin mode

def stash_from_connection(conn):
    host = conn.get("Host") or "localhost"
    host = "localhost" if host in ("0.0.0.0", "::", "") else host
    cookie = conn.get("SessionCookie") or {}
    return Stash(f"{conn.get('Scheme', 'http')}://{host}:{conn.get('Port', 9999)}",
                 api_key=conn.get("ApiKey"),
                 cookie=f"{cookie.get('Name', 'session')}={cookie['Value']}" if cookie.get("Value") else None)


def civitai_preview(stash, settings, log):
    applier = Applier(stash, options_from_settings(settings, dry_run=True), log)
    flt = path_filters_from_settings(settings)
    write_status("running", "Looking for Civitai sidecars…", 1)

    def prog(n, total):
        write_status("running", f"Checking scene {n}/{total}…", 1 + int(n / max(total, 1) * 98))

    entries = run_library(applier, PathMap(), flt, prog)
    report = {"generated_at": int(time.time()), "path_filter": flt, "counts": applier.counts,
              "pending": entries}
    write_asset(REPORT_FILE, report)
    c = applier.counts
    msg = (f"{len(entries)} scene{'s' * (len(entries) != 1)} to update; {c['unchanged']} already up to date, "
           f"{c['no_sidecar']} without a sidecar" + (f", {c['failed']} failed" if c["failed"] else "") + ".")
    write_status("done", msg, 100)
    return msg


def civitai_apply(stash, settings, scene_ids_arg, log):
    applier = Applier(stash, options_from_settings(settings), log)
    report = read_asset(REPORT_FILE) or {"pending": []}
    pending = report.get("pending") or []
    arg = str(scene_ids_arg or "all").strip()
    ids = [p["scene_id"] for p in pending] if arg == "all" else [i.strip() for i in arg.split(",") if i.strip()]
    write_status("running", f"Updating {len(ids)} scene{'s' * (len(ids) != 1)}…", 1)
    done, failed = [], []
    for n, sid in enumerate(ids, 1):
        try:
            entry, reason = run_one(applier, sid, PathMap())
            done.append(sid)
            if not entry and reason not in ("up to date",):
                log.info(f"scene {sid}: {reason}")
        except StashError as exc:
            applier.counts["failed"] += 1
            failed.append({"scene_id": sid, "error": str(exc)})
            log.error(f"scene {sid}: {exc}")
        log.progress(n / max(len(ids), 1))
        if n % 5 == 0 or n == len(ids):
            write_status("running", f"Updated {n}/{len(ids)}…", 1 + int(n / max(len(ids), 1) * 98))
    done_set = set(done)
    report["pending"] = [p for p in pending if p["scene_id"] not in done_set]
    report["last_apply"] = {"done": len(done), "failed": failed, "timestamp": int(time.time()),
                            "counts": applier.counts}
    write_asset(REPORT_FILE, report)
    msg = (f"Updated {applier.counts['updated']} scene{'s' * (applier.counts['updated'] != 1)}"
           + (f", {len(failed)} failed" if failed else "") + ".")
    write_status("done", msg, 100, failed=failed)
    log.info(msg)
    return msg


LOOKUP_MAX_DEFAULT = 100
LOOKUP_STOP_AFTER_ERRORS = 3


def lookup_candidates(stash, scene_ids_arg, path_filters):
    """[(scene id, media path, Civitai image id)] for scenes whose file is named after a Civitai image id
    and has no Civitai sidecar yet. scene_ids_arg: "all"/"" for the library (under path_filters), or ids."""
    arg = str(scene_ids_arg or "all").strip()
    if arg == "all":
        scenes = stash.scene_ids(path_filters)
    else:
        scenes = []
        for sid in (i.strip() for i in arg.split(",") if i.strip()):
            sc = stash.scene(sid)
            if sc:
                scenes.append((sc["id"], [f["path"] for f in sc.get("files") or []]))
    out = []
    for sid, paths in scenes:
        if find_sidecar(paths, PathMap()):
            continue
        for path in paths:
            iid = civitai_sync.image_id_of(path)
            if iid and os.path.isfile(path):
                out.append((str(sid), path, iid))
                break
    return out


def civitai_lookup(stash, settings, args, log, api=None):
    """Look up on Civitai the scenes whose file is named after a Civitai image id but has no sidecar:
    write the sidecar (the same one the sync writes) and fill the scene from it. Paced like the sync
    (civitai_sync_api_sleep between calls), at most `max` (default 100) per run, stops on a 429.
    dry_run=true only counts the candidates. Writes assets/civitai_lookup.json."""
    s = civitai_sync.SyncSettings(settings)
    key = s.key
    dry = _bool(args.get("dry_run"))
    try:
        limit = int(args.get("max") or settings.get("civitai_lookup_max") or LOOKUP_MAX_DEFAULT)
    except (TypeError, ValueError):
        limit = LOOKUP_MAX_DEFAULT
    write_status("running", "Looking for files named after a Civitai id without a sidecar…", 1)
    flt = path_filters_from_settings(settings)
    cands = lookup_candidates(stash, args.get("scene_ids"), flt)
    todo = cands[:limit] if limit > 0 else cands
    report = {"generated_at": int(time.time()), "dry_run": dry, "candidates": len(cands),
              "limit": limit, "items": [], "counts": {}}
    counts = {"written": 0, "filled": 0, "not_found": 0, "failed": 0, "left": len(cands) - len(todo)}
    if dry or not todo:
        report["items"] = [{"scene_id": sid, "path": p, "image_id": iid, "result": "pending"}
                           for sid, p, iid in cands[:500]]
        report["counts"] = counts
        write_asset(civitai_sync.LOOKUP_FILE, report)
        msg = (f"{len(cands)} scene{'s' * (len(cands) != 1)} named after a Civitai id without a sidecar"
               + (f"; a run looks up {len(todo)}" if dry and len(todo) < len(cands) else "") + ".")
        write_status("done", msg, 100)
        return msg
    if not key:
        log.warning("no Civitai API key saved: only public, safe-for-work images can be looked up")
    api = api or civitai_sync.Civitai(key, s.site, api_sleep=s.api_sleep, sleep_429=s.sleep_429)
    applier = Applier(stash, options_from_settings(settings), log)
    stopped, errors_in_row = "", 0
    for n, (sid, path, iid) in enumerate(todo, 1):
        item = {"scene_id": sid, "path": path, "image_id": iid}
        write_status("running", f"Looking up {n}/{len(todo)} on Civitai…", 1 + int((n - 1) / len(todo) * 98))
        try:
            civitai_sync.lookup_sidecar(api, path, iid, workflows=s.workflows)
            counts["written"] += 1
            errors_in_row = 0
            entry, _ = run_one(applier, sid, PathMap())
            counts["filled"] += bool(entry)
            item["result"] = "filled" if entry else "written"
        except civitai_sync.NotFound:
            counts["not_found"] += 1
            item["result"] = "not_found"
        except civitai_sync.RateLimited as exc:
            item.update(result="rate_limited", error=civitai_sync.redact(str(exc), key))
            stopped = "Civitai rate-limited the look-ups; run it again later"
        except (civitai_sync.CivitaiError, OSError, StashError) as exc:
            counts["failed"] += 1
            errors_in_row += 1
            item.update(result="error", error=civitai_sync.redact(str(exc), key))
            log.warning(f"scene {sid}: {item['error']}")
            if isinstance(exc, civitai_sync.CivitaiError) and exc.status in (401, 403):
                stopped = item["error"]
            elif errors_in_row >= LOOKUP_STOP_AFTER_ERRORS:
                stopped = f"stopped after {errors_in_row} errors in a row: {item['error']}"
        report["items"].append(item)
        log.progress(n / len(todo))
        if stopped:
            counts["left"] += len(todo) - n + (item["result"] == "rate_limited")
            break
    report["counts"] = counts
    report["stopped"] = stopped or None
    write_asset(civitai_sync.LOOKUP_FILE, report)
    msg = (f"Wrote {counts['written']} sidecar{'s' * (counts['written'] != 1)} and filled {counts['filled']} "
           f"scene{'s' * (counts['filled'] != 1)}"
           + (f"; {counts['not_found']} not on Civitai" if counts["not_found"] else "")
           + (f"; {counts['failed']} failed" if counts["failed"] else "")
           + (f"; {counts['left']} left for the next run" if counts["left"] else "") + "."
           + (f" {stopped}." if stopped else ""))
    msg = civitai_sync.redact(msg, key)
    if counts["written"]:
        try:
            export_recipes(stash, settings, log)
        except Exception as exc:          # the look-up itself worked
            log.warning(f"couldn't write {civitai_sync.RECIPES_FILE} ({exc.__class__.__name__})")
    write_status("error" if stopped and not counts["written"] else "done", msg, 100)
    log.info(msg)
    return msg


def export_recipes(stash, settings, log):
    """assets/civitai_recipes.json: the generation recipes (prompt, checkpoint, LoRAs and weights, settings) of the
    newest Civitai sidecars in the library, which LewdGen imports as known-good recipes (task #692)."""
    most = civitai_sync.recipes_max(settings)
    if most <= 0:
        try:
            os.unlink(os.path.join(ASSETS_DIR, civitai_sync.RECIPES_FILE))   # nothing stale stays served
        except OSError:
            pass
        msg = f"the recipe export is off ({civitai_sync.RECIPES_SETTING} is 0)"
    else:
        summary = civitai_sync.export_recipes(civitai_sync.library_paths(stash), ASSETS_DIR, time.time(), most)
        msg = civitai_sync.recipes_message(summary)
    log.info(msg)
    return msg


def folder_rules_apply(stash, settings, log):
    rules = parse_rules(settings)
    if not rules:
        return "no folder tag rules saved"
    lines = []
    for n, rule in enumerate(rules, 1):
        try:
            res = apply_rule(stash, rule, log)
        except StashError as exc:
            res = f"failed: {exc}"
            log.error(f"folder rule {rule['folder_path']}: {exc}")
        lines.append(f"{rule['folder_path']}: " + (res if isinstance(res, str) else
                                                    ", ".join(f"{c} {k}" for k, c in res.items())))
        log.progress(n / len(rules))
    return "; ".join(lines)


SYNC_MODES = ("collections_list", "collections_add", "collections_remove", "collections_recheck",
              "collections_status", "collections_sync", "collections_sync_once", "collections_stop",
              "collections_import")


def sync_state_dir(settings):
    return str(settings.get("civitai_sync_state_dir") or "").strip() or ASSETS_DIR


def scenes_by_path(stash, path):
    q = """query($sf: SceneFilterType) { findScenes(filter: {per_page: 5}, scene_filter: $sf) {
      scenes { id files { path } } } }"""
    data = stash.gql(q, {"sf": {"path": {"value": path, "modifier": "EQUALS"}}})
    return [s["id"] for s in (data.get("findScenes") or {}).get("scenes") or []
            if any(f.get("path") == path for f in s.get("files") or [])]


def fill_info_for_paths(stash, settings, paths, log):
    """Files that got their sidecar after Stash already had their scene: fill the scene now
    (the Create.Post hook only sees new scenes)."""
    if _bool(settings.get("civitai_disable_hook")):
        return 0
    applier = Applier(stash, options_from_settings(settings), log)
    n = 0
    for path in paths:
        for sid in scenes_by_path(stash, path):
            entry, _ = run_one(applier, sid, PathMap())
            n += bool(entry)
    return n


def collections_task(stash, settings, mode, args, log):
    """The Civitai collection sync modes (civitai_sync.py)."""
    state_dir = sync_state_dir(settings)
    cs = civitai_sync
    if mode == "collections_sync" or mode == "collections_sync_once":
        syncer = cs.Syncer(stash, settings, state_dir, ASSETS_DIR, log, PLUGIN_ID, RUN_ID, args,
                           on_info=lambda paths: fill_info_for_paths(stash, settings, paths, log))
        return syncer.run(mode)
    if mode == "collections_list":
        msg = cs.task_list(stash, settings, ASSETS_DIR)
    elif mode == "collections_add":
        msg = cs.task_add(stash, settings, PLUGIN_ID, args)
        settings = stash.plugin_settings()
    elif mode == "collections_remove":
        msg = cs.task_remove(stash, settings, PLUGIN_ID, args)
        settings = stash.plugin_settings()
    elif mode == "collections_recheck":
        msg = cs.task_recheck(settings, state_dir, args)
    elif mode == "collections_stop":
        msg = cs.task_stop(state_dir)
    elif mode == "collections_import":
        msg = cs.task_import(stash, settings, PLUGIN_ID, state_dir, args, ASSETS_DIR)
        settings = stash.plugin_settings()
    else:
        msg = "status refreshed"
    # Refresh (collections_status) recounts every folder; the other modes reuse unchanged folders' counts.
    view = cs.write_view(cs.Store(state_dir), cs.SyncSettings(settings), ASSETS_DIR, time.time(),
                         fresh=mode == "collections_status")
    if mode == "collections_status":
        msg = f"{len(view['collections'])} collection{'s' * (len(view['collections']) != 1)} set up"
    sync_status("done", msg, 100, settings)
    log.info(civitai_sync.redact(msg, _sync_key(settings)))
    return msg


def _sync_key(settings):
    return str((settings or {}).get(civitai_sync.KEY_SETTING) or "").strip()


def sync_status(status, message, progress, settings):
    key = _sync_key(settings)
    data = {"status": status, "message": civitai_sync.redact(message, key), "progress": int(progress),
            "updated_at": int(time.time()), "run_id": RUN_ID}
    os.makedirs(ASSETS_DIR, exist_ok=True)
    civitai_sync.write_json_atomic(os.path.join(ASSETS_DIR, civitai_sync.STATUS_FILE), data, indent=None)


def plugin_main(raw):
    log = Log(plugin=True)
    global ASSETS_DIR, RUN_ID
    conn = raw.get("server_connection") or {}
    if conn.get("PluginDir"):
        ASSETS_DIR = os.path.join(conn["PluginDir"], "assets")
    args = raw.get("args") or {}
    RUN_ID = str(args.get("run_id") or "")
    mode = args.get("mode", "")
    settings = {}
    try:
        stash = stash_from_connection(conn)
        settings = stash.plugin_settings()
        hook = args.get("hookContext")
        if isinstance(hook, dict):
            htype = str(hook.get("type") or "")
            out = []
            tags = hook_folder_tags(stash, parse_rules(settings), htype, hook.get("id"), log)
            if tags:
                out.append(f"folder tags {tags}")
            if htype == "Scene.Create.Post" and not _bool(settings.get("civitai_disable_hook")):
                applier = Applier(stash, options_from_settings(settings), log)
                entry, _ = run_one(applier, str(hook.get("id")), PathMap())
                if entry:
                    out.append("civitai info")
            try:
                if civitai_sync.maybe_resume(stash, sync_state_dir(settings), PLUGIN_ID):
                    out.append("restarted the Civitai sync")
            except Exception as exc:          # never let this break a scan
                log.debug(f"sync resume check: {exc.__class__.__name__}")
            return {"output": ", ".join(out) or "nothing to do"}
        if mode == "browse":        # runPluginOperation from the Move over file browser; read-only
            libs = civitai_sync.library_paths(stash)
            return {"output": civitai_sync.browse_dir(args.get("path") or (libs[0] if libs else "/"), libs)}
        if mode == "civitai_preview":
            return {"output": civitai_preview(stash, settings, log)}
        if mode == "civitai_apply":
            return {"output": civitai_apply(stash, settings, args.get("scene_ids"), log)}
        if mode == "folder_rules_apply":
            return {"output": folder_rules_apply(stash, settings, log)}
        if mode == "civitai_lookup":
            return {"output": civitai_lookup(stash, settings, args, log)}
        if mode == "civitai_recipes":
            return {"output": export_recipes(stash, settings, log)}
        if mode in SYNC_MODES:
            return {"output": civitai_sync.redact(collections_task(stash, settings, mode, args, log),
                                                  _sync_key(settings))}
        raise ValueError(f"unknown mode {mode!r}")
    except Exception as exc:          # Stash shows "error" in the task list
        msg = civitai_sync.redact(str(exc), _sync_key(settings))
        log.error(f"{exc.__class__.__name__}: {msg}")
        if mode in ("civitai_preview", "civitai_apply", "civitai_lookup"):
            try:
                write_status("error", msg, 100)
            except OSError:
                pass
        if mode in SYNC_MODES:
            try:
                sync_status("error", msg, 100, settings)
            except OSError:
                pass
        return {"error": msg}


# ---------------------------------------------------------------- command line (Civitai info)

def cli(argv=None):
    ap = argparse.ArgumentParser(
        description="Fill Stash scene info (title, details, date, URLs, creator studio, tags) "
                    "from Civitai Collection Sync's .json sidecars.")
    ap.add_argument("--stash", default=os.environ.get("STASH_URL", "http://localhost:9999"),
                    help="Stash URL (env STASH_URL; default %(default)s)")
    ap.add_argument("--api-key-file", help="file holding the Stash API key (else env STASH_API_KEY)")
    ap.add_argument("--map", action="append", default=[], metavar="STASH_PATH=LOCAL_PATH",
                    help="where this machine sees the files Stash sees, e.g. "
                         "/data/civitai=/srv/civitai-collections (repeatable). Also limits the run "
                         "to scenes under STASH_PATH unless --path-filter is given.")
    ap.add_argument("--path-filter", action="append", default=[], metavar="TEXT",
                    help="only scenes whose path contains TEXT (repeatable)")
    ap.add_argument("--scene", action="append", default=[], metavar="ID", help="only this scene id (repeatable)")
    ap.add_argument("--dry-run", "-n", action="store_true", help="show what would change, write nothing")
    ap.add_argument("--overwrite", action="store_true",
                    help="replace title, details, date, code and studio that are already set")
    ap.add_argument("--creator-as", choices=CREATOR_MODES, default="studio",
                    help="how to record the Civitai creator (default %(default)s)")
    ap.add_argument("--parent-studio", default="Civitai",
                    help="parent studio for creator studios; '' for none (default %(default)s)")
    ap.add_argument("--tags", choices=TAG_MODES, default="all", dest="tag_mode",
                    help="all: add the sidecar's tags, creating missing ones; existing: only tags "
                         "Stash already has; none (default %(default)s)")
    ap.add_argument("--max-tags", type=int, default=0, help="at most this many Civitai tags per scene (0 = all)")
    ap.add_argument("--add-tag", action="append", default=[], metavar="NAME",
                    help="also add this tag to every matched scene (repeatable)")
    ap.add_argument("--no-prompt", action="store_true", help="leave the prompt out of the details")
    ap.add_argument("-v", "--verbose", action="store_true", help="also list scenes already up to date")
    a = ap.parse_args(argv)

    log = Log(verbose=a.verbose)
    key = os.environ.get("STASH_API_KEY") or None
    if a.api_key_file:
        with open(a.api_key_file, encoding="utf-8") as fh:
            key = fh.read().strip() or None
    try:
        pmap = PathMap(a.map)
        opts = Options(dry_run=a.dry_run, overwrite=a.overwrite, creator_as=a.creator_as,
                       parent_studio=a.parent_studio, tag_mode=a.tag_mode, max_tags=a.max_tags,
                       extra_tags=a.add_tag, include_prompt=not a.no_prompt)
    except ValueError as exc:
        ap.error(str(exc))
    applier = Applier(Stash(a.stash, api_key=key), opts, log)
    try:
        if a.scene:
            for sid in a.scene:
                entry, reason = run_one(applier, sid, pmap)
                if not entry:
                    log.info(f"scene {sid}: nothing to do ({reason})")
            log.info(applier.summary())
        else:
            run_library(applier, pmap, a.path_filter or pmap.stash_prefixes())
    except StashError as exc:
        log.error(str(exc))
        return 2
    return 1 if applier.counts["failed"] else 0


def main():
    if len(sys.argv) == 1 and not sys.stdin.isatty():
        raw = sys.stdin.read()
        if raw.strip().startswith("{"):
            print(json.dumps(plugin_main(json.loads(raw))))
            return 0
    return cli()


if __name__ == "__main__":
    sys.exit(main())

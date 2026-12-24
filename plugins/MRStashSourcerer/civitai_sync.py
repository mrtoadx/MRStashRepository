"""Civitai collection sync, running inside Stash (Sourcerer's download engine).

A standard-library port of Civitai Collection Sync (`collsync/`): what that Docker service did with
gallery-dl, this does with urllib, as Sourcerer plugin tasks.

- Lists the account's collections, private ones too (tRPC collection.getAllUser, with the packed
  answers decoded), or takes a pasted collection link.
- Each configured collection syncs into its own folder inside the Stash library.
- Fetches only files it doesn't have (a per-collection download archive, plus a file-exists check),
  never deletes a local file, sleeps before each file and between API calls, caps bandwidth and takes
  at most N new files per collection per round. Partial downloads (`.part`) are resumed.
- A 429 is waited out inside the run (sleep_429, random up to 3x, 4 retries). A run that saw one rests
  its collection for 30 min, 1 h, 2 h ... up to 24 h and ends the round; a clean run resets that.
- Videos come from image.civitai.com first (transcode=true,original=true,quality=100); the
  image-b2 media-cache is only the fallback (task #303).
- Writes the same `<id>.json` sidecar (schema civitai-collection-sync/1) and `<id>.workflow.json`
  / `<id>.prompt.json` for ComfyUI images, so Sourcerer's Civitai Info reads them unchanged.
- Asks Stash to scan just the new files, so the Create.Post hook tags them and fills their info.
- After each round, exports the generation recipes in the library's sidecars (prompt, checkpoint, LoRAs
  and weights, settings) to `assets/civitai_recipes.json`, which LewdGen imports as known-good recipes
  (task #692).

Over time: Stash runs one job at a time, so a task that loops forever would hold up every scan.
The "keeps running" task loops (rounds every interval_hours, waiting in between) but steps aside:
whenever another Stash job is waiting it queues itself again and exits, and it hands over to a fresh
copy of itself every RELAY_SECONDS (a plugin task's session cookie stops working after Stash's
session max age). Round progress lives in the state file, so the next copy carries on mid-round.

The API key is a plugin setting. It is only ever sent to the Civitai API (never to the image CDN),
and every message that reaches a log, a status file or the browser goes through redact().
"""
import datetime
import hashlib
import json
import os
import random
import re
import struct
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib

try:
    import fcntl
except ImportError:                 # not on Linux; the state file is then unlocked
    fcntl = None

SCHEMA = "civitai-collection-sync/1"
SITE = "https://civitai.com"
DEFAULT_API_SITE = "https://civitai.red"     # civitai.com hides adult content from the API
IMAGE_CDN = "https://image.civitai.com/xG1nkqKTMzGDvpLrqFT7WA"
MEDIA_CACHE = "https://image-b2.civitai.com/file/civitai-media-cache"
IMAGE_QUALITY = "original=true"
VIDEO_QUALITY = "transcode=true,original=true,quality=100"
RATINGS = {1: "PG", 2: "PG-13", 4: "R", 8: "X", 16: "XXX", 32: "Blocked"}
SYNCABLE_TYPES = ("Image", "Post")
USER_AGENT = "MRStashSourcerer"

BACKOFF_FIRST = 30 * 60
BACKOFF_MAX = 24 * 3600
RETRIES = 4                          # after the first try, like gallery-dl's "retries": 4
TIMEOUT = 60
CHUNK = 64 * 1024
SLICE = 30                           # longest uninterrupted wait: heartbeat and queue check
RELAY_SECONDS = 40 * 60              # one task copy runs at most this long, then hands over
STALE_SECONDS = 15 * 60              # a loop without a heartbeat this long is gone
SCAN_CHUNK = 100

LOOP_TASK = "Sync Civitai collections (keeps running)"
ONCE_TASK = "Sync Civitai collections once"
STATE_FILE = "civitai_sync_state.json"
VIEW_FILE = "civitai_sync.json"
USAGE_FILE = "civitai_sync_usage.json"   # per-folder counts and bytes, keyed by the folder's mtime
USAGE_SETTLE_NS = 2 * 10**9              # a folder changed less than this ago is counted again next time
STATUS_FILE = "civitai_sync_status.json"
LIST_FILE = "civitai_collections.json"
COLLECTIONS_SETTING = "civitai_sync_collections"
KEY_SETTING = "civitai_api_key"


class CivitaiError(RuntimeError):
    def __init__(self, msg, status=None):
        super().__init__(msg)
        self.status = status


class RateLimited(CivitaiError):
    """Still 429 after the retries."""


class NotFound(CivitaiError):
    pass


class SyncError(RuntimeError):
    pass


class Handover(Exception):
    """Leave the Stash job queue to someone else. requeue: queue this task again first."""

    def __init__(self, reason, requeue=True):
        super().__init__(reason)
        self.reason, self.requeue = reason, requeue


class Capped(Exception):
    pass


def redact(text, key):
    text = str(text)
    if key and len(key) >= 4:
        text = text.replace(key, "***")
    return text


# ---------------------------------------------------------------- settings

def parse_range(value, default):
    """'4-10' -> (4.0, 10.0); '3' -> (3.0, 3.0); empty -> default. Raises ValueError."""
    s = str(value if value is not None else "").strip()
    if not s:
        s = default
    m = re.fullmatch(r"(\d+(?:\.\d+)?)(?:\s*-\s*(\d+(?:\.\d+)?))?", s)
    if not m:
        raise ValueError(f"'{value}' is not a number of seconds or a range like 4-10")
    lo = float(m.group(1))
    hi = float(m.group(2)) if m.group(2) is not None else lo
    if hi < lo:
        raise ValueError(f"'{value}': the range must go low-high")
    return lo, hi


def parse_rate(value, default="2M"):
    """Bandwidth per download in bytes/s: '2M', '500k', '1.5M'. '0', 'none' or 'off' = no cap."""
    s = str(value if value is not None else "").strip()
    if not s:
        s = default
    if s.lower() in ("0", "none", "off", "-"):
        return None
    m = re.fullmatch(r"(\d+(?:\.\d+)?)\s*([kKmMgG]?)[bB]?", s)
    if not m:
        raise ValueError(f"rate '{value}' should look like 2M, 500k or 0 for no cap")
    mult = {"": 1, "k": 1024, "m": 1024 ** 2, "g": 1024 ** 3}[m.group(2).lower()]
    return float(m.group(1)) * mult or None


def _num(value, default, minimum=0.0):
    if value is None or value == "":
        return default
    try:
        n = float(value)
    except (TypeError, ValueError):
        return default
    return max(n, minimum)


def _flag(value):
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on")
    return bool(value)


class SyncSettings:
    """The civitai_sync_* plugin settings, with collsync's defaults."""

    def __init__(self, raw):
        s = raw or {}
        self.raw = s
        self.key = str(s.get(KEY_SETTING) or "").strip()
        self.site = (str(s.get("civitai_sync_site") or "").strip() or DEFAULT_API_SITE).rstrip("/")
        self.root = norm_folder(s.get("civitai_sync_root") or "")
        self.state_dir = str(s.get("civitai_sync_state_dir") or "").strip()
        self.interval_hours = max(_num(s.get("civitai_sync_interval_hours"), 6.0), 0.25)
        self.max_files = int(_num(s.get("civitai_sync_max_files"), 300))
        self.max_backfill = int(_num(s.get("civitai_sync_max_backfill"), 200))
        self.sleep_429 = _num(s.get("civitai_sync_sleep_429"), 120.0)
        self.pause_between = _num(s.get("civitai_sync_pause_between"), 30.0)
        self.file_sleep = parse_range(s.get("civitai_sync_file_sleep"), "4-10")
        self.api_sleep = parse_range(s.get("civitai_sync_api_sleep"), "2-5")
        self.rate = parse_rate(s.get("civitai_sync_rate"))
        self.nsfw = 1 if _flag(s.get("civitai_sync_pg_only")) else 31
        self.workflows = not _flag(s.get("civitai_sync_no_workflows"))
        self.scan = not _flag(s.get("civitai_sync_no_scan"))
        self.collections = parse_collections(s)


def norm_folder(path):
    p = str(path or "").strip().replace("\\", "/")
    if not p:
        return ""
    p = os.path.normpath(p).replace("\\", "/")
    return p if p == "/" else p.rstrip("/")


def parse_collections(settings):
    """The civitai_sync_collections setting: a JSON list of
    {"id": "123", "name": "Faves", "type": "Image", "folder": "/data/civitai/faves", "enabled": true}."""
    raw = settings.get(COLLECTIONS_SETTING) if isinstance(settings, dict) else None
    if isinstance(raw, str):
        try:
            raw = json.loads(raw) if raw.strip() else []
        except ValueError:
            raw = []
    out, seen = [], set()
    for c in raw if isinstance(raw, list) else []:
        if not isinstance(c, dict):
            continue
        cid = str(c.get("id") or "").strip()
        folder = norm_folder(c.get("folder"))
        if not cid.isdigit() or cid in seen or not folder.startswith("/"):
            continue
        seen.add(cid)
        out.append({"id": cid, "name": str(c.get("name") or f"Collection {cid}")[:200],
                    "type": str(c.get("type") or "Image"), "folder": folder,
                    "enabled": c.get("enabled", True) is not False and _flag(c.get("enabled", True)),
                    "added": c.get("added") or 0, "max_files": parse_limit(c.get("max_files"))})
    return out


def parse_limit(value):
    """A collection's own max new files per round: None (use civitai_sync_max_files), 0 = no cap."""
    if value is None or value == "" or isinstance(value, bool):
        return None
    try:
        n = int(float(value))
    except (TypeError, ValueError):
        return None
    return n if n >= 0 else None


def collection_id(text):
    """'https://civitai.com/collections/123456', 'civitai.red/collections/123456?x' or '123456'."""
    s = str(text or "").strip()
    if s.isdigit():
        return s
    m = re.search(r"civitai\.(?:com|red|green)/collections/(\d+)", s)
    if m:
        return m.group(1)
    raise ValueError("paste a collection link like https://civitai.com/collections/123456 or its number")


def slug(name):
    s = re.sub(r"[^\w\- ]+", "", str(name or "")).strip()
    s = re.sub(r"\s+", " ", s)
    return s[:80] or "collection"


def path_is_under(path, folder):
    path, folder = norm_folder(path), norm_folder(folder)
    return bool(folder) and (path == folder or path.startswith(folder.rstrip("/") + "/"))


def backoff_seconds(level):
    return min(BACKOFF_FIRST * 2 ** max(level - 1, 0), BACKOFF_MAX)


# ---------------------------------------------------------------- tRPC answers

def unpack(pack):
    """Civitai's packed form: a flat JSON array; pack[0] is the root, and every value inside a
    dict or list is the index of its value in the array (negative = undefined)."""
    def resolve(item):
        if isinstance(item, dict):
            if all(type(v) is int for v in item.values()):
                for k, v in item.items():
                    item[k] = resolve(pack[v]) if v >= 0 else None
        elif isinstance(item, list):
            if all(type(v) is int for v in item):
                for i, v in enumerate(item):
                    item[i] = resolve(pack[v]) if v >= 0 else None
        return item
    return resolve(pack[0])


def decode_trpc(body):
    """{"result": {"data": {"json": X}}}, {"result": {"data": "<packed JSON>"}} or {"result": {"data": X}}."""
    data = body["result"]["data"]
    if isinstance(data, str):
        return unpack(json.loads(data))
    if isinstance(data, dict) and "json" in data:
        return data["json"]
    return data


def describe(body):
    if isinstance(body, dict):
        res = body.get("result")
        if isinstance(res, dict):
            d = res.get("data")
            return f"result.data is a {type(d).__name__}" + (f" with keys {sorted(d)[:6]}" if isinstance(d, dict) else "")
        return f"keys {sorted(body)[:6]}"
    return f"a {type(body).__name__}"


# ---------------------------------------------------------------- HTTP

class Clock:
    def now(self):
        return time.time()

    def sleep(self, seconds):
        if seconds > 0:
            time.sleep(seconds)

    def uniform(self, lo, hi):
        return random.uniform(lo, hi)


def default_opener(req, timeout):
    """urlopen, but HTTP errors come back as responses (they have getcode/headers/read too)."""
    try:
        return urllib.request.urlopen(req, timeout=timeout)
    except urllib.error.HTTPError as exc:
        return exc


OPENER = default_opener              # the tests swap in a fake Civitai here


def _read_all(resp):
    try:
        return resp.read()
    finally:
        try:
            resp.close()
        except Exception:
            pass


def _retry_after(resp):
    try:
        return float((resp.headers or {}).get("Retry-After"))
    except (TypeError, ValueError):
        return None


class Civitai:
    """Just enough of Civitai's internal tRPC API (the documented /api/v1 can't list private
    collections or a collection's items). Paced: api_sleep seconds between calls. 429s and 5xx
    are retried RETRIES times; any 429 calls on_429()."""

    def __init__(self, key, site, opener=None, clock=None, wait=None, api_sleep=(2.0, 5.0),
                 sleep_429=120.0, on_429=None, nsfw=31):
        self.key, self.site = key, site.rstrip("/")
        self.opener = opener or OPENER
        self.clock = clock or Clock()
        self.wait = wait or self.clock.sleep
        self.api_sleep, self.sleep_429 = api_sleep, sleep_429
        self.on_429 = on_429 or (lambda: None)
        self.nsfw = nsfw
        self._last = None
        self.calls = 0

    def _gap(self):
        if self._last is not None:
            gap = self.clock.uniform(*self.api_sleep) - (self.clock.now() - self._last)
            if gap > 0:
                self.wait(gap)
        self._last = self.clock.now()

    def delay_429(self, resp):
        base = self.clock.uniform(self.sleep_429, self.sleep_429 * 3)
        ra = _retry_after(resp)
        return min(max(base, ra or 0), 900)

    def get_json(self, url):
        backoff = 5.0
        for attempt in range(RETRIES + 1):
            last = attempt == RETRIES
            self._gap()
            req = urllib.request.Request(url, headers={
                "content-type": "application/json", "x-client": "web", "x-client-version": "5.0.2142",
                "x-client-date": str(int(self.clock.now() * 1000)), "x-fingerprint": "undefined",
                "User-Agent": USER_AGENT})
            if self.key:
                # unredirected: never forwarded if the API redirects somewhere else
                req.add_unredirected_header("Authorization", "Bearer " + self.key)
            self.calls += 1
            try:
                resp = self.opener(req, TIMEOUT)
            except (urllib.error.URLError, OSError, ValueError) as exc:
                if last:
                    raise CivitaiError(f"couldn't reach Civitai ({exc.__class__.__name__})") from None
                self.wait(backoff)
                backoff *= 2
                continue
            code = resp.getcode()
            body = _read_all(resp)
            if code == 429:
                self.on_429()
                if last:
                    raise RateLimited("Civitai answered HTTP 429 (rate limited)", 429)
                self.wait(self.delay_429(resp))
                continue
            if code >= 500:
                if last:
                    raise CivitaiError(f"Civitai answered HTTP {code}", code)
                self.wait(backoff)
                backoff *= 2
                continue
            if code in (401, 403):
                raise CivitaiError(f"Civitai refused the API key (HTTP {code})", code)
            if code >= 400:
                raise CivitaiError(f"Civitai answered HTTP {code}", code)
            try:
                return json.loads(body.decode("utf-8"))
            except ValueError:
                raise CivitaiError("Civitai answered with something that isn't JSON") from None
        raise CivitaiError("unreachable")

    def trpc(self, proc, inp, meta=None):
        payload = {"json": inp, "meta": {"values": meta}} if meta else {"json": inp}
        q = urllib.parse.quote(json.dumps(payload, separators=(",", ":")))
        body = self.get_json(f"{self.site}/api/trpc/{proc}?input={q}")
        try:
            return decode_trpc(body)
        except (KeyError, TypeError, ValueError, IndexError):
            raise CivitaiError(f"Civitai's {proc} answered in an unexpected shape ({describe(body)}); "
                               "the internal API may have changed") from None

    def pages(self, proc, params):
        params = dict(params, cursor=None)
        data = self.trpc(proc, params, {"cursor": ["undefined"]})
        for _ in range(100000):
            if not isinstance(data, dict):
                raise CivitaiError(f"Civitai's {proc} answered in an unexpected shape")
            yield from data.get("items") or []
            nxt = data.get("nextCursor")
            if not nxt or nxt == params["cursor"]:
                return
            params["cursor"] = nxt
            data = self.trpc(proc, params)

    # -- collections
    @staticmethod
    def norm(c):
        cid = c.get("id") if isinstance(c, dict) else None
        if not isinstance(cid, int):
            return None
        ctype = c.get("type") or "Image"
        return {"id": str(cid), "name": str(c.get("name") or f"Collection {cid}")[:200], "type": ctype,
                "read": c.get("read"), "syncable": ctype in SYNCABLE_TYPES}

    def my_collections(self):
        if not self.key:
            raise CivitaiError("No Civitai API key: paste yours into the civitai_api_key setting")
        try:
            res = self.trpc("collection.getAllUser", {})
            items = res.get("items") if isinstance(res, dict) else res
            if not isinstance(items, list):
                raise CivitaiError("collection.getAllUser answered in an unexpected shape")
        except RateLimited:
            raise
        except CivitaiError as first:
            try:
                items = self._public_collections()
            except CivitaiError as second:
                raise CivitaiError(f"{first}. The public-list fallback failed too: {second}") from None
        out = {}
        for c in items:
            n = self.norm(c)
            if n:
                out[n["id"]] = n
        return sorted(out.values(), key=lambda c: c["name"].lower())

    def _public_collections(self):
        me = self.get_json(f"{self.site}/api/v1/me")
        uid = me.get("id") if isinstance(me, dict) else None
        if not isinstance(uid, int):
            raise CivitaiError("/api/v1/me didn't return a user id")
        return list(self.pages("collection.getInfinite", {"userId": uid, "browsingLevel": 31, "sort": "Newest"}))

    def collection(self, cid):
        res = self.trpc("collection.getById", {"id": int(cid)})
        c = res.get("collection") if isinstance(res, dict) else None
        n = self.norm(c)
        if not n:
            raise CivitaiError(f"Collection {cid} not found (or private to someone else)")
        return n

    def _collection_params(self, cid):
        return {"collectionId": int(cid), "period": "AllTime", "sort": "Newest",
                "browsingLevel": self.nsfw, "include": ["cosmetics"]}

    def collection_images(self, cid):
        return self.pages("image.getInfinite", self._collection_params(cid))

    def collection_posts(self, cid):
        return self.pages("post.getInfinite", self._collection_params(cid))

    def post_images(self, pid):
        return self.pages("image.getInfinite", {
            "postId": int(pid), "pending": True, "useIndex": True, "period": "AllTime", "sort": "Newest",
            "withMeta": False, "fromPlatform": False, "browsingLevel": self.nsfw, "include": ["cosmetics"]})

    def post(self, pid):
        return self.trpc("post.get", {"id": int(pid)})

    def votable_tags(self, iid):
        return self.trpc("tag.getVotableTags", {"id": int(iid), "type": "image"})

    def generation_data(self, iid):
        return self.trpc("image.getGenerationData", {"id": int(iid)})

    def image(self, iid):
        """One image by id (gallery-dl's CivitaiTrpcAPI.image); NotFound if Civitai doesn't have it."""
        try:
            res = self.trpc("image.get", {"id": int(iid)})
        except CivitaiError as exc:
            if exc.status == 404:
                raise NotFound(f"image {iid} isn't on Civitai (or isn't visible to this key)", 404) from None
            raise
        if not isinstance(res, dict) or not isinstance(res.get("id"), int):
            raise NotFound(f"image {iid} isn't on Civitai (or isn't visible to this key)", 404)
        return res


# ---------------------------------------------------------------- media URLs

def _ext_of(name):
    base = urllib.parse.unquote(str(name or "")).rsplit("/", 1)[-1].split("?", 1)[0]
    ext = os.path.splitext(base)[1][1:].lower()
    return ext if re.fullmatch(r"[a-z0-9]{1,5}", ext) else ""


def media_urls(f):
    """(urls to try in order, extension) for a listing item, like gallery-dl's _url() with
    collsync's swap: a video's image.civitai.com URL first, the image-b2 media cache after."""
    url = str(f.get("url") or "")
    video = f.get("type") == "video"
    if not url:
        raise CivitaiError(f"item {f.get('id')} has no file URL")
    if "/" in url:
        parts = url.rsplit("/", 3)
        f["uuid"] = parts[1] if len(parts) == 4 else url
        if len(parts) == 4:
            parts[2] = VIDEO_QUALITY if video else IMAGE_QUALITY
        primary = "/".join(parts)
        urls = [primary]
    else:
        f["uuid"] = url
        name = f.get("name")
        if not name or not _ext_of(name):
            mime = str(f.get("mimeType") or "")
            sub = mime.rpartition("/")[2] if "/" in mime else ""
            name = f"{f.get('id')}.{sub or ('webm' if video else 'png')}"
        name = urllib.parse.quote(str(name), safe="._-~()")
        base = f"{IMAGE_CDN}/{url}/"
        if video:
            urls = [f"{base}{VIDEO_QUALITY}/{name}", f"{MEDIA_CACHE}/{url}/original"]
        else:
            urls = [f"{base}{IMAGE_QUALITY}/{name}"]
    ext = _ext_of(urls[0]) or ("webm" if video else "png")
    return urls, ext


# ---------------------------------------------------------------- sidecars (port of collsync/sidecar.py)

NOT_CHECKED = object()


def sidecar_path(media_path):
    base, ext = os.path.splitext(media_path)
    return base + (".civitai.json" if ext.lower() == ".json" else ".json")


def _plain(value):
    if isinstance(value, dict):
        return {str(k): _plain(v) for k, v in value.items() if not str(k).startswith("_")}
    if isinstance(value, (list, tuple)):
        return [_plain(v) for v in value]
    if isinstance(value, (datetime.datetime, datetime.date)):
        return value.isoformat()
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return str(value)


def _rating(level):
    if not isinstance(level, int) or level <= 0:
        return None
    return "/".join(n for bit, n in RATINGS.items() if level & bit) or None


def avatar_url(image):
    if not isinstance(image, str) or not image.strip():
        return None
    image = image.strip()
    if image.startswith(("http://", "https://")):
        return image
    return f"{IMAGE_CDN}/{image}/width=256/avatar.jpeg"


def _user(u):
    if not isinstance(u, dict):
        return None
    name = u.get("username")
    return {"id": u.get("id"), "username": name, "url": f"{SITE}/user/{name}" if name else None,
            "avatar_url": avatar_url(u.get("image"))}


def _tag_names(tags):
    out = []
    for t in tags or ():
        name = t.get("name") if isinstance(t, dict) else t if isinstance(t, str) else None
        if name and name not in out:
            out.append(name)
    return out


def _with_comfy(out, comfy):
    if comfy is not NOT_CHECKED:
        civ = out.pop("civitai")
        out["comfyui"] = comfy
        out["civitai"] = civ
    return out


GENERATION_KEYS = ("steps", "sampler", "cfgScale", "seed", "Size", "clipSkip", "Model", "Model hash", "scheduler",
                   "Schedule type", "denoise")


def _generation(meta):
    """The sidecar's `generation`: the settings in Civitai's generation meta (flat values only)."""
    return {k: meta.get(k) for k in GENERATION_KEYS
            if meta.get(k) is not None and not isinstance(meta.get(k), (dict, list))} or None


def _meta_hashes(meta):
    """{"model": <AutoV2>, "lora:<name>": <hash>, ...} from the generation meta, or None."""
    h = meta.get("hashes")
    return {str(k): str(v) for k, v in h.items() if isinstance(v, (str, int))} or None if isinstance(h, dict) else None


def _meta_resources(meta):
    """meta.civitaiResources [{type, modelVersionId, modelVersionName, weight}], the most exact list Civitai
    gives (on-site generations), or None."""
    r = meta.get("civitaiResources")
    return _plain([x for x in r if isinstance(x, dict)]) or None if isinstance(r, list) else None


def build_sidecar(kwdict, media_name, tags=None, generation=None, post=None, comfy=NOT_CHECKED, now=None):
    """The sidecar for one file; the same fields as collsync's sidecar.build()."""
    f = kwdict.get("file") if isinstance(kwdict.get("file"), dict) else {}
    post = post if isinstance(post, dict) else (kwdict.get("post") if isinstance(kwdict.get("post"), dict) else None)
    gen = generation if isinstance(generation, dict) else {}
    meta = gen.get("meta") if isinstance(gen.get("meta"), dict) else (f.get("meta") if isinstance(f.get("meta"), dict) else {})
    fmeta = f.get("metadata") if isinstance(f.get("metadata"), dict) else {}
    iid = f.get("id")
    author = _user(kwdict.get("user") or f.get("user") or (post or {}).get("user"))
    col = kwdict.get("collection") if isinstance(kwdict.get("collection"), dict) else {}
    post_id = f.get("postId") or (post or {}).get("id")
    post_title = (post or {}).get("title") or f.get("postTitle")
    tag_list = tags if isinstance(tags, list) else None
    stamp = datetime.datetime.fromtimestamp(now if now is not None else time.time(), datetime.timezone.utc)
    out = {
        "schema": SCHEMA,
        "id": iid,
        "file": media_name,
        "title": post_title or None,
        "name": f.get("name"),
        "description": (post or {}).get("detail") or None,
        "tags": _tag_names(tag_list) if tag_list is not None else None,
        "post_tags": _tag_names((post or {}).get("tags")),
        "type": f.get("type"),
        "mime_type": f.get("mimeType"),
        "width": f.get("width") or fmeta.get("width"),
        "height": f.get("height") or fmeta.get("height"),
        "duration": fmeta.get("duration"),
        "size": fmeta.get("size"),
        "nsfw_level": f.get("nsfwLevel"),
        "rating": _rating(f.get("nsfwLevel")),
        "created_at": f.get("createdAt"),
        "published_at": f.get("publishedAt") or (post or {}).get("publishedAt"),
        "author": author,
        "page_url": f"{SITE}/images/{iid}" if iid else None,
        "file_url": kwdict.get("url"),
        "post": {"id": post_id, "title": post_title or None, "url": f"{SITE}/posts/{post_id}"} if post_id else None,
        "collection": {"id": col.get("id"), "name": col.get("name"),
                       "url": f"{SITE}/collections/{col.get('id')}"} if col.get("id") else None,
        "base_model": f.get("baseModel") or meta.get("baseModel"),
        "prompt": meta.get("prompt"),
        "negative_prompt": meta.get("negativePrompt"),
        "generation": _generation(meta),
        "resources": _plain(gen.get("resources")) if gen.get("resources") else None,
        # task #692: what LewdGen maps onto installed models (also in civitai.generation, lifted out here)
        "hashes": _meta_hashes(meta),
        "civitai_resources": _meta_resources(meta),
        "stats": _plain(f.get("stats")) if isinstance(f.get("stats"), dict) else None,
        "synced_at": stamp.replace(microsecond=0).isoformat(),
        "civitai": {"image": _plain(f), "tags": _plain(tag_list),
                    "generation": _plain(generation) if generation is not None else None,
                    "post": _plain(post)},
    }
    return _with_comfy(out, comfy)


def write_json_atomic(path, data, indent=1):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=indent, ensure_ascii=False)
        fh.write("\n")
    os.replace(tmp, path)


# ---------------------------------------------------------------- ComfyUI (port of collsync/comfy.py)

PNG_SIG = b"\x89PNG\r\n\x1a\n"
MAX_TEXT = 64 * 1024 * 1024
WORKFLOW_SUFFIX = ".workflow.json"
PROMPT_SUFFIX = ".prompt.json"


def png_text(path, keys=("workflow", "prompt")):
    out = {}
    try:
        with open(path, "rb") as fh:
            if fh.read(8) != PNG_SIG:
                return {}
            while True:
                head = fh.read(8)
                if len(head) < 8:
                    break
                length, ctype = struct.unpack(">I4s", head)
                if ctype in (b"tEXt", b"zTXt", b"iTXt") and length <= MAX_TEXT:
                    data = fh.read(length)
                    fh.seek(4, os.SEEK_CUR)
                    kv = _text_chunk(ctype, data)
                    if kv and kv[0] in keys and kv[0] not in out:
                        out[kv[0]] = kv[1]
                elif ctype == b"IEND":
                    break
                else:
                    fh.seek(length + 4, os.SEEK_CUR)
    except (OSError, struct.error):
        pass
    return out


def _text_chunk(ctype, data):
    try:
        key, _, rest = data.partition(b"\0")
        key = key.decode("latin-1")
        if ctype == b"tEXt":
            return key, rest.decode("latin-1")
        if ctype == b"zTXt":
            return key, zlib.decompress(rest[1:]).decode("latin-1")
        flag = rest[0]
        rest = rest[2:]
        _, _, rest = rest.partition(b"\0")
        _, _, rest = rest.partition(b"\0")
        if flag:
            rest = zlib.decompress(rest)
        return key, rest.decode("utf-8")
    except (IndexError, ValueError, zlib.error, UnicodeDecodeError):
        return None


def _as_graph(value):
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return None
    return value if isinstance(value, dict) and value else None


def find_workflows(path, generation=None, read_from=None):
    """(found, source): the PNG's own chunks win; Civitai's generation data (meta.comfy) fills in."""
    found = {"workflow": None, "prompt": None}
    if str(path).lower().endswith(".png"):
        t = png_text(read_from or path)
        found = {"workflow": _as_graph(t.get("workflow")), "prompt": _as_graph(t.get("prompt"))}
    source = "file" if found["workflow"] or found["prompt"] else None
    if not found["workflow"] or not found["prompt"]:
        meta = generation.get("meta") if isinstance(generation, dict) else None
        comfy = _as_graph(meta.get("comfy")) if isinstance(meta, dict) else None
        gen = ({"workflow": _as_graph(comfy.get("workflow")), "prompt": _as_graph(comfy.get("prompt"))}
               if comfy else {"workflow": None, "prompt": None})
        filled = [k for k in ("workflow", "prompt") if not found[k] and gen[k]]
        for k in filled:
            found[k] = gen[k]
        if filled:
            source = source + "+civitai" if source else "civitai"
    return found, source


def save_workflows(path, generation=None, read_from=None):
    """<stem>.workflow.json / <stem>.prompt.json next to the image; the sidecar's "comfyui" value.
    An existing file is left alone."""
    found, source = find_workflows(path, generation, read_from)
    if not source:
        return None
    info = {"workflow": None, "prompt": None, "source": source}
    stem = os.path.splitext(path)[0]
    for key, suffix in (("workflow", WORKFLOW_SUFFIX), ("prompt", PROMPT_SUFFIX)):
        if found[key]:
            out = stem + suffix
            if not os.path.exists(out):
                write_json_atomic(out, found[key])
            info[key] = os.path.basename(out)
    return info


# ---------------------------------------------------------------- state

def count_files(folder):
    """Media files in a collection's folder: no .part downloads, .json sidecars or hidden files."""
    n = 0
    try:
        with os.scandir(folder) as it:
            for e in it:
                name = e.name
                if name.startswith(".") or name.endswith((".part", ".json", ".tmp")):
                    continue
                if e.is_file(follow_symlinks=False):
                    n += 1
    except OSError:
        return 0
    return n


def folder_counts(folder):
    """(media files, media files with a Civitai .json sidecar) in a collection's folder; the files
    counted are count_files'."""
    media, names = [], set()
    try:
        with os.scandir(folder) as it:
            for e in it:
                name = e.name
                if name.startswith(".") or not e.is_file(follow_symlinks=False):
                    continue
                names.add(name)
                if not name.endswith((".part", ".json", ".tmp")):
                    media.append(name)
    except OSError:
        return 0, 0
    meta = sum(1 for m in media if os.path.basename(sidecar_path(m)) in names)
    return len(media), meta


def folder_scan(folder):
    """One pass over a collection's folder: {"files", "with_metadata", "bytes"}. files and
    with_metadata are folder_counts'; bytes is every regular file in it (media, .json sidecars,
    workflows) but not .part/.tmp downloads in progress or hidden files."""
    media, names, size = [], set(), 0
    try:
        with os.scandir(folder) as it:
            for e in it:
                name = e.name
                if name.startswith(".") or not e.is_file(follow_symlinks=False):
                    continue
                names.add(name)
                if name.endswith((".part", ".tmp")):
                    continue
                try:
                    size += e.stat(follow_symlinks=False).st_size
                except OSError:
                    pass
                if not name.endswith(".json"):
                    media.append(name)
    except OSError:
        return {"files": 0, "with_metadata": 0, "bytes": 0}
    meta = sum(1 for m in media if os.path.basename(sidecar_path(m)) in names)
    return {"files": len(media), "with_metadata": meta, "bytes": size}


def folder_usage(folders, cache_path, fresh=False):
    """{folder: folder_scan(folder)} for every folder, cached in cache_path by the folder's mtime.
    Files only appear, vanish or get replaced by a rename (downloads and sidecars are written to a
    .part/.tmp first and moved into place), and each of those changes the folder's mtime, so an
    unchanged mtime means the cached counts and bytes still hold and the folder isn't read again
    (a folder that changed in the last USAGE_SETTLE_NS is always read).
    fresh=True (Refresh) recounts every folder anyway."""
    try:
        with open(cache_path, encoding="utf-8") as fh:
            cache = json.load(fh)
        if not isinstance(cache, dict):
            cache = {}
    except (OSError, ValueError):
        cache = {}
    out, new_cache, changed = {}, {}, False
    for folder in folders:
        if folder in out:
            continue
        try:
            mtime = os.stat(folder).st_mtime_ns
        except OSError:
            mtime = None
        hit = cache.get(folder)
        if (not fresh and mtime is not None and isinstance(hit, dict) and hit.get("mtime") == mtime
                and all(isinstance(hit.get(k), int) for k in ("files", "with_metadata", "bytes"))):
            row = {k: hit[k] for k in ("files", "with_metadata", "bytes")}
        else:
            row = folder_scan(folder)
            changed = True
        out[folder] = row
        # A folder changed in the last moments may change again within the same mtime tick
        # (filesystems store it coarser than ns), so its counts are only trusted once it's quiet.
        if mtime is not None and time.time_ns() - mtime > USAGE_SETTLE_NS:
            new_cache[folder] = dict(row, mtime=mtime)
    if changed or set(new_cache) != set(cache):
        try:
            os.makedirs(os.path.dirname(cache_path) or ".", exist_ok=True)
            write_json_atomic(cache_path, new_cache, indent=None)
        except OSError:
            pass
    return out


def empty_state():
    return {"version": 1, "collections": {}, "round": None, "next_round_at": 0,
            "loop": {"wanted": False}, "pending_scan": [], "pending_info": []}


class Store:
    """The sync state (state.json-like) and the per-collection download archives, in state_dir.
    Every change is a locked read-modify-write, so tasks and hooks never lose each other's changes."""

    def __init__(self, state_dir):
        self.dir = state_dir
        self.path = os.path.join(state_dir, STATE_FILE)

    def load(self):
        try:
            with open(self.path, encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, ValueError):
            data = {}
        st = empty_state()
        if isinstance(data, dict):
            st.update(data)
        st["loop"] = st.get("loop") or {"wanted": False}
        return st

    def update(self, fn):
        os.makedirs(self.dir, exist_ok=True)
        with open(self.path + ".lock", "a") as lock:
            if fcntl:
                fcntl.flock(lock, fcntl.LOCK_EX)
            data = self.load()
            result = fn(data)
            write_json_atomic(self.path, data)
            return result

    def cstatus(self, cid, **fields):
        def fn(data):
            st = data["collections"].setdefault(str(cid), {})
            for k, v in fields.items():
                if v is None:
                    st.pop(k, None)
                else:
                    st[k] = v
        self.update(fn)

    # -- archives: one image id per line, appended as files land
    def archive_path(self, cid, folder):
        h = hashlib.sha1(norm_folder(folder).encode()).hexdigest()[:10]
        return os.path.join(self.dir, "civitai_sync_archives", f"{cid}-{h}.txt")

    def archive_load(self, cid, folder):
        try:
            with open(self.archive_path(cid, folder), encoding="utf-8") as fh:
                return {line.strip() for line in fh if line.strip()}
        except OSError:
            return set()

    def archive_add(self, cid, folder, iid):
        path = self.archive_path(cid, folder)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(f"{iid}\n")

    # -- the Docker service's archive, imported: file uuids (what gallery-dl's archive keys on)
    def uuids_path(self, cid, folder):
        return self.archive_path(cid, folder)[:-len(".txt")] + ".uuids.txt"

    def uuids_load(self, cid, folder):
        try:
            with open(self.uuids_path(cid, folder), encoding="utf-8") as fh:
                return {line.strip() for line in fh if line.strip()}
        except OSError:
            return set()

    def uuids_add(self, cid, folder, uuids):
        new = set(uuids) - self.uuids_load(cid, folder)
        if not new:
            return 0
        path = self.uuids_path(cid, folder)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "a", encoding="utf-8") as fh:
            fh.writelines(f"{u}\n" for u in sorted(new))
        return len(new)

    def archive_forget(self, cid):
        """Re-check: forget what was downloaded (our own archive files and the imported Docker
        archive; no media is touched)."""
        d = os.path.join(self.dir, "civitai_sync_archives")
        n = 0
        try:
            names = os.listdir(d)
        except OSError:
            return 0
        for name in names:
            if name.startswith(f"{cid}-") and name.endswith(".txt"):
                os.replace(os.path.join(d, name), os.path.join(d, name + ".forgotten"))
                n += 1
        return n

    # -- the listing of the collection being synced, kept for the rest of the round
    def listing_path(self, cid):
        return os.path.join(self.dir, "civitai_sync_listings", f"{cid}.json")

    def listing_load(self, cid, round_id):
        try:
            with open(self.listing_path(cid), encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, ValueError):
            return None
        return data if isinstance(data, dict) and data.get("round") == round_id else None

    def listing_save(self, cid, round_id, kind, entries):
        path = self.listing_path(cid)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        write_json_atomic(path, {"round": round_id, "kind": kind, "entries": entries}, indent=None)

    def listing_drop(self, cid):
        try:
            os.unlink(self.listing_path(cid))
        except OSError:
            pass


# ---------------------------------------------------------------- Stash calls

def library_paths(stash):
    d = stash.gql("query { configuration { general { stashes { path } } } }")
    return [norm_folder(s.get("path")) for s in ((d.get("configuration") or {}).get("general") or {}).get("stashes") or []
            if s.get("path")]


def scan_paths(stash, paths):
    for i in range(0, len(paths), SCAN_CHUNK):
        stash.gql("mutation Scan($input: ScanMetadataInput!) { metadataScan(input: $input) }",
                  {"input": {"paths": paths[i:i + SCAN_CHUNK]}})


def job_queue(stash):
    try:
        return stash.gql("query { jobQueue { id status description } }").get("jobQueue") or []
    except Exception:
        return []


def run_plugin_task(stash, plugin_id, task_name, args):
    stash.gql("mutation Run($plugin_id: ID!, $task_name: String!, $args: [PluginArgInput!]) "
              "{ runPluginTask(plugin_id: $plugin_id, task_name: $task_name, args: $args) }",
              {"plugin_id": plugin_id, "task_name": task_name,
               "args": [{"key": k, "value": {"str": str(v)}} for k, v in args.items()]})


def save_plugin_settings(stash, plugin_id, patch):
    """configurePlugin replaces the whole map, so merge into what's there (the API key included)."""
    current = dict(stash.plugin_settings(plugin_id) or {})
    current.update(patch)
    stash.gql("mutation Configure($id: ID!, $input: Map!) { configurePlugin(plugin_id: $id, input: $input) }",
              {"id": plugin_id, "input": current})


def sync_jobs(jobs, statuses=("READY",)):
    return [j for j in jobs if j.get("status") in statuses and "Sync Civitai collections" in str(j.get("description") or "")]


# ---------------------------------------------------------------- the engine

class Syncer:
    """One plugin task's worth of syncing. mode: "loop" (keeps running), "once" (finish or start a
    round, then stop) or "one" (one collection now, ignoring its backoff)."""

    def __init__(self, stash, raw_settings, state_dir, assets_dir, log, plugin_id, run_id="", args=None,
                 clock=None, opener=None, on_info=None, relay_seconds=RELAY_SECONDS):
        self.stash = stash
        self.s = SyncSettings(raw_settings)
        self.store = Store(state_dir)
        self.assets_dir = assets_dir
        self.log = log
        self.plugin_id = plugin_id
        self.run_id = run_id
        self.args = args or {}
        self.clock = clock or Clock()
        self.opener = opener or OPENER
        self.on_info = on_info                 # callback(paths): fill Civitai info for backfilled files
        self.started = self.clock.now()
        self.relay_seconds = relay_seconds
        self.api = Civitai(self.s.key, self.s.site, self.opener, self.clock, self.wait, self.s.api_sleep,
                           self.s.sleep_429, self._saw_429, self.s.nsfw)
        self._libs = None
        self.cur = None                        # what the status file shows
        self.prog = None                       # the running collection's round progress
        self.task_name = LOOP_TASK
        self.mode_arg = "collections_sync"

    # -- output (always redacted)
    def say(self, level, msg):
        msg = redact(msg, self.s.key)
        getattr(self.log, {"i": "info", "w": "warning", "e": "error"}[level])(msg)
        return msg

    def status(self, status, message, progress=0, **extra):
        message = redact(message, self.s.key)
        data = {"status": status, "message": message, "progress": int(progress), "run_id": self.run_id,
                "updated_at": int(self.clock.now())}
        if self.cur:
            data["current"] = self.cur
        data.update(extra)
        if hasattr(self.log, "progress"):
            self.log.progress(progress / 100)
        os.makedirs(self.assets_dir, exist_ok=True)
        write_json_atomic(os.path.join(self.assets_dir, STATUS_FILE),
                          json.loads(redact(json.dumps(data), self.s.key)), indent=None)

    def write_view(self):
        write_view(self.store, self.s, self.assets_dir, self.clock.now())

    # -- waiting, heartbeats and stepping aside
    def heartbeat(self, state=None, message=None):
        def fn(data):
            loop = data["loop"]
            loop.update(heartbeat=self.clock.now(), pid=os.getpid(), run_id=self.run_id, mode=self.mode_arg)
            if state:
                loop["state"] = state
            if message is not None:
                loop["message"] = redact(message, self.s.key)
        self.store.update(fn)

    def check_queue(self):
        if self.clock.now() - self.started >= self.relay_seconds:
            raise Handover("handing over to a fresh copy of the task (session renewal)")
        jobs = job_queue(self.stash)
        ready = [j for j in jobs if j.get("status") == "READY"]
        if not ready:
            return
        mine = sync_jobs(ready)
        if self.mode_arg == "collections_sync" and any(LOOP_TASK in str(j.get("description")) for j in mine):
            raise Handover("another copy of the sync task is queued; leaving it to that one", requeue=False)
        raise Handover("other Stash tasks are waiting; letting them run first")

    def wait(self, seconds):
        end = self.clock.now() + max(seconds, 0)
        while True:
            left = end - self.clock.now()
            if left <= 0:
                return
            self.clock.sleep(min(left, SLICE))
            self.heartbeat()
            self.check_queue()

    def _saw_429(self):
        if self.prog is not None:
            self.prog["saw_429"] = True

    def export_recipes(self):
        """assets/civitai_recipes.json for LewdGen (task #692), after a round. Never fails the round."""
        most = recipes_max(self.s.raw)
        if most <= 0:
            return None
        try:
            out = export_recipes(self.libraries(), self.assets_dir, self.clock.now(), most)
        except Exception as exc:
            self.say("w", f"couldn't write {RECIPES_FILE} ({exc.__class__.__name__})")
            return None
        self.say("i", recipes_message(out))
        return out

    # -- library folders
    def libraries(self):
        if self._libs is None:
            self._libs = library_paths(self.stash)
        return self._libs

    def check_folder(self, folder):
        if not folder.startswith("/"):
            raise SyncError(f"{folder!r} isn't an absolute path")
        if not any(path_is_under(folder, lib) for lib in self.libraries()):
            raise SyncError(f"{folder} isn't inside a Stash library folder ({', '.join(self.libraries()) or 'none set'})")

    # -- scans
    def queue_scan(self, path):
        self.store.update(lambda d: d["pending_scan"].append(path))

    def queue_info(self, path):
        self.store.update(lambda d: d["pending_info"].append(path))

    def flush(self):
        """Ask Stash to scan the new files (the hook then tags them and fills their info), and fill
        the info of files that only now got their sidecar."""
        taken = {}

        def take(data):
            taken["scan"], taken["info"] = data["pending_scan"], data["pending_info"]
            data["pending_scan"], data["pending_info"] = [], []
        self.store.update(take)
        scan, info = taken["scan"], taken["info"]
        if scan and self.s.scan:
            try:
                scan_paths(self.stash, scan)
                self.say("i", f"asked Stash to scan {len(scan)} new file{'s' * (len(scan) != 1)}")
            except Exception as exc:
                self.say("w", f"couldn't ask Stash to scan the new files ({exc}); a library scan will find them")
        if info and self.on_info:
            try:
                self.on_info(info)
            except Exception as exc:
                self.say("w", f"couldn't fill Civitai info for files with new sidecars ({exc})")

    # -- one task
    def run(self, mode):
        """mode: collections_sync | collections_sync_once. Returns a summary line."""
        self.mode_arg = mode
        self.task_name = LOOP_TASK if mode == "collections_sync" else ONCE_TASK
        relay = _flag(self.args.get("relay"))
        if not self.s.key:
            raise SyncError("No Civitai API key: paste yours into the civitai_api_key setting")
        try:
            # a copy of the loop already queued (a double start): leave it to that one
            if mode == "collections_sync":
                if not relay:
                    self.store.update(lambda d: d["loop"].update(wanted=True))
                elif not self.store.load()["loop"].get("wanted"):
                    return self._end("stopped", "Civitai sync is stopped")
            one = str(self.args.get("collection") or "").strip()
            if one and not relay:
                self._queue_one(collection_id(one))
            self.heartbeat("syncing", "starting")
            self.check_queue()
            msg = self._loop() if mode == "collections_sync" else self._once(relay)
            return msg
        except Handover as h:
            self.flush()
            if h.requeue:
                args = {"mode": self.mode_arg, "relay": "1", "run_id": self.run_id}
                rnd = self.store.load().get("round")
                if self.mode_arg != "collections_sync" and rnd:
                    args["round"] = rnd.get("id")
                run_plugin_task(self.stash, self.plugin_id, self.task_name, args)
            self.heartbeat("handed over", h.reason)
            self.write_view()
            self.status("running", f"Paused: {h.reason}", self._round_pct(), handed_over=True)
            return self.say("i", f"Civitai sync: {h.reason}")
        finally:
            self.prog = None

    def _end(self, state, message, status="done"):
        self.flush()
        self.heartbeat(state, message)
        self.write_view()
        self.cur = None
        self.status(status, message, 100)
        return self.say("i", message)

    def _queue_one(self, cid):
        cfg = {c["id"]: c for c in self.s.collections}
        if cid not in cfg:
            raise SyncError(f"collection {cid} isn't set up for syncing; add it first")

        def fn(data):
            rnd = data.get("round")
            if rnd:
                # next in line (ahead of the rest of the round); a finished one runs again
                if cid in rnd["done"]:
                    rnd["done"].remove(cid)
                    rnd["progress"].pop(cid, None)
                if cid in rnd["ids"]:
                    rnd["ids"].remove(cid)
                at = next((i for i, x in enumerate(rnd["ids"]) if x not in rnd["done"]), len(rnd["ids"]))
                rnd["ids"].insert(at, cid)
                rnd.setdefault("force", []).append(cid)
            else:
                data["round"] = self._new_round([cid], only=True)
                data["round"]["force"] = [cid]
        self.store.update(fn)

    def _new_round(self, ids, only=False):
        now = self.clock.now()
        return {"id": f"{int(now)}-{random.randint(1000, 9999)}", "started_at": now, "ids": ids, "done": [],
                "progress": {}, "only": only, "force": []}

    def _start_round(self):
        ids = [c["id"] for c in sorted(self.s.collections, key=lambda c: c.get("added") or 0)
               if c["enabled"] and c["type"] in SYNCABLE_TYPES]

        def fn(data):
            if not data.get("round"):
                data["round"] = self._new_round(ids)
            return data["round"]
        return self.store.update(fn)

    def _loop(self):
        while True:
            st = self.store.load()
            if not st["loop"].get("wanted"):
                return self._end("stopped", "Civitai sync stopped")
            if st.get("round"):
                self._continue_round()
                continue
            due = st.get("next_round_at") or 0
            now = self.clock.now()
            if now >= due:
                self._start_round()
                continue
            when = time.strftime("%Y-%m-%d %H:%M", time.localtime(due))
            self.cur = None
            self.heartbeat("waiting", f"next round at {when}")
            self.write_view()
            self.status("running", f"Waiting; the next round starts at {when}.", 100, next_round_at=due)
            self.wait(min(due - now, SLICE))

    def _once(self, relay):
        st = self.store.load()
        if relay:
            want = str(self.args.get("round") or "")
            if not st.get("round") or (want and st["round"].get("id") != want):
                return self._end("idle", "Civitai sync round finished")
        elif not st.get("round"):
            self._start_round()
        msg = self._continue_round()
        return self._end("idle", msg)

    def _round_pct(self):
        rnd = self.store.load().get("round")
        if not rnd or not rnd.get("ids"):
            return 0
        return int(len(rnd["done"]) / len(rnd["ids"]) * 100)

    def _continue_round(self):
        cfg = {c["id"]: c for c in self.s.collections}
        first = True
        summary = []
        while True:
            rnd = self.store.load().get("round")
            if not rnd:
                return "nothing to sync"
            left = [cid for cid in rnd["ids"] if cid not in rnd["done"]]
            if not left:
                return self._finish_round(rnd, summary)
            cid = left[0]
            c = cfg.get(cid)
            cst = self.store.load()["collections"].get(cid) or {}
            forced = cid in (rnd.get("force") or [])
            skip = None
            if not c:
                skip = "no longer set up"
            elif not forced and not c["enabled"]:
                skip = "turned off"
            elif not forced and (cst.get("backoff_until") or 0) > self.clock.now() and cid not in rnd["progress"]:
                skip = "resting after a 429"
            if skip:
                self.store.update(lambda d: d["round"]["done"].append(cid) if d.get("round") else None)
                summary.append(f"{c['name'] if c else cid}: skipped ({skip})")
                continue
            if not first and cid not in rnd["progress"] and self.s.pause_between:
                self.status("running", "Pausing between collections…", self._round_pct())
                self.wait(self.s.pause_between)
            first = False
            res = self.sync_collection(c, rnd["id"])
            summary.append(f"{c['name']}: {res['result']}, {res['downloaded']} new")

            def mark(d):
                if d.get("round"):
                    d["round"]["done"].append(cid)
            self.store.update(mark)
            self.flush()
            if res["rate_limited"]:
                rnd = self.store.load().get("round")
                summary.append("round ended early: Civitai rate-limited us")
                return self._finish_round(rnd, summary)

    def _finish_round(self, rnd, summary):
        only = bool(rnd and rnd.get("only"))

        def fn(d):
            d["round"] = None
            if not only:
                d["next_round_at"] = self.clock.now() + self.s.interval_hours * 3600
        self.store.update(fn)
        self.write_view()
        self.export_recipes()
        msg = "Round done. " + ("; ".join(summary) if summary else "Nothing to sync.")
        self.say("i", msg)
        return msg

    # -- one collection
    def _progress(self, round_id, cid):
        def fn(d):
            rnd = d.get("round")
            if not rnd or rnd["id"] != round_id:
                return None
            p = rnd["progress"].setdefault(cid, self._fresh_progress())
            return dict(p)
        return self.store.update(fn) or self._fresh_progress()

    def _fresh_progress(self):
        return {"position": 0, "downloaded": 0, "skipped": 0, "metadata": 0, "workflows": 0, "backfilled": 0,
                "failed": 0, "counted": 0, "saw_429": False, "started_at": self.clock.now()}

    def _save_progress(self, round_id, cid):
        p = dict(self.prog)

        def fn(d):
            rnd = d.get("round")
            if rnd and rnd["id"] == round_id:
                rnd["progress"][cid] = p
        self.store.update(fn)

    def sync_collection(self, c, round_id):
        cid, folder = c["id"], c["folder"]
        self.prog = self._progress(round_id, cid)
        self.cur = {"collection": cid, "name": c["name"], "checked": self.prog["position"], "total": None,
                    "new": self.prog["downloaded"], "skipped": self.prog["skipped"]}
        self.store.cstatus(cid, running=True, last_start=self.prog["started_at"])
        self.status("running", f"Syncing {c['name']}…", self._round_pct())
        self.say("i", f"syncing collection {cid} ({c['name']}) into {folder}")
        result, error = "ok", None
        try:
            self.check_folder(folder)
            self._warn_overlap(c)
            os.makedirs(folder, exist_ok=True)
            self._sync_items(c, round_id)
            if self.prog["failed"]:
                result, error = "error", self.prog.get("last_failure") or "some files failed"
        except Capped:
            result = "capped"
        except RateLimited as exc:
            result, error = "rate_limited", str(exc)
            self.prog["saw_429"] = True
        except (CivitaiError, SyncError, OSError) as exc:
            result, error = "error", str(exc)
            self.say("e", f"collection {cid}: {exc}")
        self._save_progress(round_id, cid)
        return self._close_collection(c, result, error)

    def _warn_overlap(self, c):
        hits = docker_overlap_map(self.s.raw, self.clock.now())[0].get(c["id"])
        if hits:
            self.say("w", f"collection {c['id']}: {overlap_message(hits)}")

    def _close_collection(self, c, result, error):
        cid, p = c["id"], self.prog
        prev = self.store.load()["collections"].get(cid) or {}
        fields = {"running": None, "last_end": self.clock.now(), "last_result": result,
                  "last_downloaded": p["downloaded"], "last_skipped": p["skipped"],
                  "last_metadata": p["metadata"], "last_workflows": p["workflows"],
                  "last_failed": p["failed"], "on_disk": count_files(c["folder"]), "folder": c["folder"]}
        if result == "ok" and p.get("counted_items") is not None:
            fields.update(remote_total=p["counted_items"], remote_total_at=self.clock.now())
        if p.get("saw_429"):
            level = int(prev.get("backoff_level") or 0) + 1
            fields.update(backoff_level=level, backoff_until=self.clock.now() + backoff_seconds(level),
                          last_error="Civitai rate-limited this run; backing off")
        else:
            fields.update(backoff_level=None, backoff_until=None,
                          last_error=redact(error, self.s.key)[:300] if error else None)
        self.store.cstatus(cid, **fields)
        self.store.listing_drop(cid)
        self.write_view()
        self.say("i", f"collection {cid}: {result}, {p['downloaded']} new, {p['skipped']} already had, "
                      f"{p['metadata']} metadata files, {p['workflows']} workflows")
        return {"result": result, "downloaded": p["downloaded"], "skipped": p["skipped"],
                "metadata": p["metadata"], "rate_limited": bool(p.get("saw_429"))}

    def _listing(self, cid, round_id, ctype):
        cached = self.store.listing_load(cid, round_id)
        if cached:
            return cached["entries"]
        self.status("running", f"Listing {self.cur['name']} to count its files…", self._round_pct())
        entries = list(self.api.collection_images(cid) if ctype == "Image" else self.api.collection_posts(cid))
        self.store.listing_save(cid, round_id, ctype, entries)
        if ctype == "Image":
            self.store.cstatus(cid, remote_total=len(entries), remote_total_at=self.clock.now())
        return entries

    def _sync_items(self, c, round_id):
        cid = c["id"]
        info = self.api.collection(cid)
        if info["type"] not in SYNCABLE_TYPES:
            raise SyncError(f"{info['type']} collections aren't synced by Sourcerer "
                            "(Civitai Collection Sync handles Model collections)")
        col = {"id": int(cid), "name": info["name"]}
        archive = self.store.archive_load(cid, c["folder"])
        entries = self._listing(cid, round_id, info["type"])
        self.cur["total"] = len(entries) if info["type"] == "Image" else None
        # also skipped: what the Docker service downloaded (its archive, imported as uuids) and files
        # already in the folder under their image id, whatever their extension or name pattern
        ctx = {"col": col, "archive": archive, "posts": {}, "broken": False,
               "uuids": self.store.uuids_load(cid, c["folder"]), "on_disk": folder_ids(c["folder"])}
        for i in range(self.prog["position"], len(entries)):
            entry = entries[i]
            if info["type"] == "Image":
                item = dict(entry)
                user = item.pop("user", None)
                self._one(c, {"file": item, "user": user, "collection": col}, ctx)
            else:
                self.prog["counted"] += self._post_entry(c, entry, ctx)
            self.prog["position"] = i + 1
            self.cur["checked"] = i + 1
            self._save_progress(round_id, cid)
        if info["type"] == "Post":
            self.prog["counted_items"] = self.prog["counted"]     # a post can hold several files

    def _post_entry(self, c, post_entry, ctx):
        pid = post_entry.get("id")
        images = post_entry.get("images")
        if not isinstance(images, list):
            images = list(self.api.post_images(pid))
        holder = {"post": None}

        def post():
            if holder["post"] is None:
                full = self.api.post(pid) or {}
                full = dict(full)
                holder["user"] = full.pop("user", None)
                holder["post"] = full
            return holder["post"], holder.get("user")
        for img in images:
            item = dict(img)
            item.pop("user", None)
            self._one(c, {"file": item, "collection": ctx["col"], "_post": post}, ctx)
        return len(images)

    def _kwdict(self, kw):
        """Resolve a Post collection's lazily fetched post into the item's metadata."""
        if "_post" in kw:
            post, user = kw.pop("_post")()
            kw["post"], kw["user"] = post, user
        return kw

    def _one(self, c, kw, ctx):
        f = kw["file"]
        iid = f.get("id")
        if not isinstance(iid, int):
            return
        urls, ext = media_urls(f)
        kw["url"] = urls[0]
        name = f"{iid}.{ext}"
        path = os.path.join(c["folder"], name)
        have = path if os.path.exists(path) else None
        if not have and ctx["on_disk"].get(str(iid)):
            have = os.path.join(c["folder"], ctx["on_disk"][str(iid)])
        uuid = str(f.get("uuid") or "")
        if str(iid) in ctx["archive"] or (uuid and uuid in ctx["uuids"]) or have:
            if str(iid) not in ctx["archive"]:
                self.store.archive_add(c["id"], c["folder"], iid)
                ctx["archive"].add(str(iid))
            self.prog["skipped"] += 1
            self.cur["skipped"] = self.prog["skipped"]
            if have and os.path.exists(have):
                self._backfill(have, kw, ctx)
            return
        cap = c["max_files"] if c.get("max_files") is not None else self.s.max_files
        if cap and self.prog["downloaded"] >= cap:
            raise Capped()
        self.status("running", f"{c['name']}: waiting before {name}", self._round_pct())
        self.wait(self.clock.uniform(*self.s.file_sleep))
        self.status("running", f"{c['name']}: downloading {name}", self._round_pct())
        part = path + ".part"
        try:
            self.fetch(urls, part)
        except RateLimited:
            raise
        except CivitaiError as exc:
            self.prog["failed"] += 1
            self.prog["last_failure"] = f"{name}: {exc}"
            self.say("w", f"couldn't download {name}: {exc}")
            return
        self._write_sidecar(path, kw, ctx, src=part)
        os.replace(part, path)
        self.store.archive_add(c["id"], c["folder"], iid)
        ctx["archive"].add(str(iid))
        self.prog["downloaded"] += 1
        self.cur["new"] = self.prog["downloaded"]
        self.store.cstatus(c["id"], total_downloaded=int((self.store.load()["collections"].get(c["id"]) or {})
                                                        .get("total_downloaded") or 0) + 1)
        self.queue_scan(path)
        self.say("i", f"got {name}")

    # -- sidecars
    def _backfill(self, path, kw, ctx):
        side = sidecar_path(path)
        if os.path.exists(side):
            if self.s.workflows:
                self._workflows_backfill(path, side)
            return
        if self.prog["backfilled"] >= self.s.max_backfill or ctx["broken"]:
            return
        self.prog["backfilled"] += 1
        if self._write_sidecar(path, kw, ctx, backfill=True):
            self.queue_info(path)

    def _workflows_backfill(self, path, side):
        try:
            with open(side, encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, ValueError):
            return
        if not isinstance(data, dict) or "comfyui" in data:
            return
        civ = data.get("civitai") if isinstance(data.get("civitai"), dict) else {}
        info = self._save_workflows(path, civ.get("generation"))
        try:
            write_json_atomic(side, _with_comfy(data, info))
        except OSError:
            pass

    def _save_workflows(self, path, generation, src=None):
        try:
            info = save_workflows(path, generation, src)
        except OSError as exc:
            self.say("w", f"couldn't save the ComfyUI workflow of {os.path.basename(path)} ({exc})")
            return None
        if info:
            self.prog["workflows"] += 1
        return info

    def _meta_call(self, what, fn, *args):
        try:
            return fn(*args)
        except RateLimited:
            raise
        except CivitaiError as exc:
            if exc.status and 400 <= exc.status < 500:
                return None                     # e.g. generation data hidden for this image
            raise

    def _write_sidecar(self, path, kw, ctx, backfill=False, src=None):
        if ctx["broken"]:
            return False
        f = kw["file"]
        try:
            kw = self._kwdict(kw)
            tags = self._meta_call("tags", self.api.votable_tags, f["id"])
            gen = None
            if f.get("hasMeta") is not False and f.get("hideMeta") is not True:
                gen = self._meta_call("generation", self.api.generation_data, f["id"])
            post = kw.get("post") if isinstance(kw.get("post"), dict) else None
            if post is None and f.get("postId"):
                pid = f["postId"]
                if pid not in ctx["posts"]:
                    ctx["posts"][pid] = self._meta_call("post", self.api.post, pid)
                post = ctx["posts"][pid]
        except CivitaiError as exc:
            # files still come down; their sidecars are filled in by a later run
            ctx["broken"] = True
            self.say("w", f"metadata lookups failed ({exc}); the remaining sidecars are left for the next run")
            return False
        info = self._save_workflows(path, gen, src) if self.s.workflows else NOT_CHECKED
        side = sidecar_path(path)
        try:
            write_json_atomic(side, build_sidecar(kw, os.path.basename(path), tags, gen, post, info,
                                                  now=self.clock.now()))
        except OSError as exc:
            self.say("w", f"couldn't write {os.path.basename(side)} ({exc})")
            return False
        self.prog["metadata"] += 1
        return True

    # -- downloading
    def fetch(self, urls, part):
        """Download into part, resuming what's there. On failure (not a 429) the next URL is tried."""
        last = None
        for n, url in enumerate(urls):
            if n and os.path.exists(part):
                os.unlink(part)                 # our own partial file from the previous URL
            try:
                self._fetch_one(url, part)
                return url
            except RateLimited:
                raise
            except CivitaiError as exc:
                last = exc
        raise last or CivitaiError("no URL to download")

    def _fetch_one(self, url, part):
        tries, backoff = 0, 5.0
        while True:
            have = os.path.getsize(part) if os.path.exists(part) else 0
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            if have:
                req.add_header("Range", f"bytes={have}-")
            try:
                resp = self.opener(req, TIMEOUT)
            except (urllib.error.URLError, OSError, ValueError) as exc:
                tries += 1
                if tries > RETRIES:
                    raise CivitaiError(f"download failed ({exc.__class__.__name__})") from None
                self.wait(backoff)
                backoff *= 2
                continue
            code = resp.getcode()
            if code == 416 and have:
                _read_all(resp)
                return                              # nothing more to send: it's complete
            if code == 429:
                _read_all(resp)
                self._saw_429()
                tries += 1
                if tries > RETRIES:
                    raise RateLimited("Civitai answered HTTP 429 (rate limited) for a download", 429)
                self.wait(self.api.delay_429(resp))
                continue
            if code == 404:
                _read_all(resp)
                raise NotFound("HTTP 404", 404)
            if code >= 500:
                _read_all(resp)
                tries += 1
                if tries > RETRIES:
                    raise CivitaiError(f"download failed (HTTP {code})", code)
                self.wait(backoff)
                backoff *= 2
                continue
            if code >= 400:
                _read_all(resp)
                raise CivitaiError(f"download failed (HTTP {code})", code)
            headers = resp.headers or {}
            if code == 206:
                m = re.match(r"bytes (\d+)-", str(headers.get("Content-Range") or ""))
                start = int(m.group(1)) if m else have
                mode = "ab" if start == have else "wb"
                if mode == "wb":
                    have = 0
            else:
                mode, have = "wb", 0
            try:
                length = int(headers.get("Content-Length"))
            except (TypeError, ValueError):
                length = None
            got = self._copy(resp, part, mode)
            if length is not None and got < length:
                tries += 1
                if tries > RETRIES:
                    raise CivitaiError("download kept breaking off")
                continue                            # resume from what arrived
            return

    def _copy(self, resp, part, mode):
        rate = self.s.rate
        got = 0
        t0 = self.clock.now()
        try:
            with open(part, mode) as out:
                while True:
                    try:
                        chunk = resp.read(CHUNK)
                    except (OSError, ValueError):
                        break
                    if not chunk:
                        break
                    out.write(chunk)
                    got += len(chunk)
                    if rate:
                        ahead = got / rate - (self.clock.now() - t0)
                        if ahead > 0:
                            self.clock.sleep(ahead)
        finally:
            try:
                resp.close()
            except Exception:
                pass
        return got


# ---------------------------------------------------------------- taking over from Civitai Collection Sync

IMPORT_FILE = "civitai_import.json"
IMPORT_STATE_SETTING = "civitai_sync_import_state"
IMPORT_MAP_SETTING = "civitai_sync_import_map"
COLLSYNC_MEDIA = "/media"            # the Docker service's media volume, as its container sees it
ACTIVE_GRACE = 3600                  # a Docker collection that ran within 2 intervals + this is "active"


def parse_path_map(text):
    """'/media=/data/civitai' (several separated by ';' or new lines): Docker path -> Stash path.
    Longest prefix first. Raises SyncError for a malformed pair."""
    pairs = []
    for part in re.split(r"[\n;]+", str(text or "")):
        part = part.strip()
        if not part:
            continue
        src, sep, dst = part.partition("=")
        src, dst = norm_folder(src), norm_folder(dst)
        if not sep or not src.startswith("/") or not dst.startswith("/"):
            raise SyncError(f"path mapping {part!r}: write it as /docker/path=/stash/path")
        pairs.append((src, dst))
    pairs.sort(key=lambda p: len(p[0]), reverse=True)
    return pairs


def map_path(path, pairs):
    """The Stash path for a Docker path, or None when no pair covers it. With no pairs the path is
    taken as it is (the Docker service and Stash see the files at the same path)."""
    path = norm_folder(path)
    if not pairs:
        return path
    for src, dst in pairs:
        if path_is_under(path, src):
            rest = path[len(src):].lstrip("/") if src != "/" else path.lstrip("/")
            return norm_folder(f"{dst}/{rest}") if rest else dst
    return None


def collsync_target_path(target):
    t = str(target or "").strip().strip("/")
    return f"{COLLSYNC_MEDIA}/{t}" if t else COLLSYNC_MEDIA


def collsync_archive_path(state_dir, cid, target):
    """collsync/state.py archive_path(): one gallery-dl SQLite archive per collection and target."""
    h = hashlib.sha1(str(target).encode()).hexdigest()[:10]
    return os.path.join(state_dir, "archives", f"{cid}-{h}.sqlite3")


def load_collsync_state(state_dir):
    path = os.path.join(state_dir, "state.json")
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except OSError as exc:
        raise SyncError(f"can't read {path} ({exc.__class__.__name__}): is the Docker service's state "
                        "folder mounted into Stash, and is this the path Stash sees it at?") from None
    except ValueError:
        raise SyncError(f"{path} isn't valid JSON") from None
    if not isinstance(data, dict) or not isinstance(data.get("collections"), dict):
        raise SyncError(f"{path} doesn't look like Civitai Collection Sync's state.json")
    return data


def read_gdl_archive(path):
    """The entries of a gallery-dl download archive (SQLite, table `archive`, column `entry`), as
    (image uuids, model file keys). collsync's entries are "civitai" + file[uuid]: the image's
    uuid for images and videos, "model-<model>-<version>-<file>" for a Model collection's files.
    Opened read-only; the Docker service may still be running."""
    import sqlite3
    uuids, models = set(), set()
    if not os.path.isfile(path):
        return uuids, models
    uri = "file:" + urllib.parse.quote(os.path.abspath(path)) + "?mode=ro"
    rows = None
    for extra in ("", "&immutable=1"):          # immutable: a read-only mount with a journal next to it
        try:
            con = sqlite3.connect(uri + extra, uri=True, timeout=10)
            try:
                rows = [r[0] for r in con.execute("SELECT entry FROM archive")]
            finally:
                con.close()
            break
        except sqlite3.Error as exc:
            err = exc
    if rows is None:
        raise SyncError(f"can't read the download archive {os.path.basename(path)} ({err})")
    for entry in rows:
        key = str(entry or "")
        if key.startswith("civitai"):
            key = key[len("civitai"):]
        if not key:
            continue
        (models if key.startswith("model-") else uuids).add(key)
    return uuids, models


ID_NAME = re.compile(r"^(\d+)(?=[._\- ]|$)")


def folder_ids(folder):
    """{image id: file name} for the media files in a collection's folder whose name starts with a
    Civitai image id (collsync's default {file[id]}.{extension}, any pattern starting with the id,
    and whatever extension the file ended up with). .json, .part and hidden files don't count."""
    out = {}
    try:
        with os.scandir(folder) as it:
            for e in it:
                name = e.name
                if name.startswith(".") or name.endswith((".part", ".json", ".tmp")):
                    continue
                m = ID_NAME.match(name)
                if m and e.is_file(follow_symlinks=True):
                    out.setdefault(m.group(1), name)
    except OSError:
        pass
    return out


def overlaps(a, b):
    return path_is_under(a, b) or path_is_under(b, a)


def docker_collections(source, pairs, now=None):
    """The Docker service's collections with their folders as Stash sees them, and whether each is
    still being synced there: {"id", "name", "type", "enabled", "target", "folder", "last_run",
    "active"}. active = on, and running or ran within two of its intervals (+1 h)."""
    data = load_collsync_state(source)
    now = time.time() if now is None else now
    try:
        interval = float((data.get("settings") or {}).get("interval_hours") or 6) * 3600
    except (TypeError, ValueError):
        interval = 6 * 3600
    out = []
    for cid, c in sorted(data["collections"].items(), key=lambda kv: (kv[1] or {}).get("added") or 0):
        if not isinstance(c, dict) or not str(cid).isdigit():
            continue
        status = c.get("status") or {}
        last = max(float(status.get("last_start") or 0), float(status.get("last_end") or 0))
        enabled = c.get("enabled", True) is not False
        out.append({
            "id": str(cid), "name": str(c.get("name") or f"Collection {cid}")[:200],
            "type": str(c.get("type") or "Image"), "enabled": enabled, "target": str(c.get("target") or ""),
            "docker_folder": collsync_target_path(c.get("target")),
            "folder": map_path(collsync_target_path(c.get("target")), pairs),
            "added": c.get("added") or 0, "status": status, "last_run": last or None,
            "active": enabled and (bool(status.get("running")) or (bool(last) and now - last < 2 * interval + ACTIVE_GRACE)),
        })
    return out


BROWSE_MAX = 2000      # entries per kind a browse answer lists


def guess_media_map(targets, libs, depth=2):
    """The path mapping ('/media=<folder>') that puts the most of the Docker service's collection
    targets on folders that exist, looking in each Stash library folder and up to `depth` levels
    below it. None when no folder holds any of them."""
    targets = [t.strip("/") for t in targets if str(t or "").strip("/")]
    if not targets:
        return None
    best, best_score = None, 0

    def score(folder):
        return sum(1 for t in targets if os.path.isdir(os.path.join(folder, t)))

    def walk(folder, level):
        nonlocal best, best_score
        n = score(folder)
        if n > best_score:
            best, best_score = folder, n
        if level >= depth:
            return
        try:
            with os.scandir(folder) as it:
                subs = sorted(e.path for e in it if not e.name.startswith(".") and e.is_dir(follow_symlinks=True))
        except OSError:
            return
        for sub in subs[:200]:
            walk(sub, level + 1)
    for lib in libs:
        walk(norm_folder(lib), 0)
    return f"{COLLSYNC_MEDIA}={best}" if best else None


def browse_dir(path, libs=()):
    """mode browse (a plugin operation, answered at once): one folder of the filesystem Stash sees,
    for the Move over panel's file browser. {"path", "parent", "dirs": [name], "files": [{"name",
    "size"}], "truncated", "state": None | {"collections": [...], "archives": n, "map": guess}}.
    "state" is set when the folder holds Civitai Collection Sync's state.json."""
    path = norm_folder(path or "/") or "/"
    if not os.path.isabs(path):
        raise SyncError(f"{path}: give an absolute path")
    if not os.path.isdir(path):
        raise SyncError(f"{path} isn't a folder Stash can see")
    dirs, files = [], []
    try:
        with os.scandir(path) as it:
            for e in it:
                try:
                    if e.is_dir(follow_symlinks=True):
                        dirs.append(e.name)
                    else:
                        files.append({"name": e.name, "size": e.stat(follow_symlinks=True).st_size})
                except OSError:
                    continue
    except OSError as exc:
        raise SyncError(f"can't list {path} ({exc.__class__.__name__})") from None
    dirs.sort(key=str.lower)
    files.sort(key=lambda f: f["name"].lower())
    parent = os.path.dirname(path) if path != "/" else None
    out = {"path": path, "parent": parent, "dirs": dirs[:BROWSE_MAX], "files": files[:BROWSE_MAX],
           "truncated": len(dirs) > BROWSE_MAX or len(files) > BROWSE_MAX, "state": None}
    if any(f["name"] == "state.json" for f in files):
        try:
            cols = docker_collections(path, [])
        except SyncError as exc:
            out["state"] = {"error": str(exc)}
        else:
            try:
                archives = sum(1 for n in os.listdir(os.path.join(path, "archives")) if n.endswith(".sqlite3"))
            except OSError:
                archives = 0
            out["state"] = {
                "collections": [{k: c[k] for k in ("id", "name", "type", "enabled", "target")} for c in cols],
                "archives": archives,
                "map": guess_media_map([c["target"] for c in cols if c["type"] in SYNCABLE_TYPES], libs),
            }
    return out


def docker_overlap_map(raw_settings, now=None):
    """{Sourcerer collection id: [Docker collections syncing the same folder]} for every enabled
    Sourcerer collection, plus an error string when the Docker state can't be read. Empty when no
    Docker state folder is set (nothing to compare with)."""
    s = raw_settings or {}
    source = str(s.get(IMPORT_STATE_SETTING) or "").strip()
    if not source:
        return {}, None
    try:
        docker = docker_collections(source, parse_path_map(s.get(IMPORT_MAP_SETTING)), now)
    except SyncError as exc:
        return {}, str(exc)
    out = {}
    for c in parse_collections(s):
        if not c["enabled"]:
            continue
        hits = [{k: d[k] for k in ("id", "name", "folder", "docker_folder", "last_run", "active")}
                for d in docker if d["enabled"] and d["folder"] and overlaps(d["folder"], c["folder"])]
        if hits:
            out[c["id"]] = hits
    return out, None


def overlap_message(hits):
    names = ", ".join(f"'{h['name']}'" for h in hits)
    if any(h["active"] for h in hits):
        return (f"Civitai Collection Sync (Docker) is also syncing this folder ({names}). Turn the collection off "
                "in its web UI or stop the container, or both will download into it.")
    return (f"Civitai Collection Sync (Docker) still has {names} switched on for this folder, though it hasn't run "
            "lately. Turn it off there (or remove it) if the container could start again.")


def task_import(stash, raw_settings, plugin_id, state_dir, args, assets_dir, clock=None):
    """collections_import: take over the Docker service's collections without downloading again.

    args: source (the Docker service's state folder as Stash sees it), map ("/media=/data/civitai",
    the Docker paths -> Stash paths), dry_run. For each Image/Post collection there: its folder is
    mapped, checked against the Stash libraries and the disk, its gallery-dl archive is copied (as
    uuids, checked by the engine next to its own id archive), the image ids in the folder's file
    names go into the id archive, and it is added to civitai_sync_collections with its on/off state.
    Model collections stay with the Docker service. Writes assets/civitai_import.json."""
    s = raw_settings or {}
    clock = clock or Clock()
    dry = _flag(args.get("dry_run"))
    source = str(args.get("source") if args.get("source") not in (None, "") else s.get(IMPORT_STATE_SETTING) or "").strip()
    map_text = str(args.get("map") if args.get("map") is not None else s.get(IMPORT_MAP_SETTING) or "")
    if not source:
        raise SyncError("give the Docker service's state folder (the folder holding state.json and archives/), "
                        "as Stash sees it")
    source = norm_folder(source)
    pairs = parse_path_map(map_text)
    docker = docker_collections(source, pairs, clock.now())
    libs = library_paths(stash)
    current = SyncSettings(s).collections
    cols = [dict(c) for c in current]
    by_id = {c["id"]: c for c in cols}
    store = Store(state_dir)
    rows, added, merged = [], 0, 0
    for d in docker:
        row = {k: d[k] for k in ("id", "name", "type", "enabled", "docker_folder", "folder", "active")}
        row.update(archive=0, archive_models=0, on_disk=0, action="", note="")
        rows.append(row)
        folder = d["folder"]
        if d["type"] == "Model":
            row.update(action="kept", note="Model collection (poses, workflows): stays with the Docker service")
            continue
        if d["type"] not in SYNCABLE_TYPES:
            row.update(action="kept", note=f"{d['type']} collections aren't synced by either")
            continue
        if not folder:
            row.update(action="error", note=f"no path mapping covers {d['docker_folder']}; add one like "
                                            f"{COLLSYNC_MEDIA}=/your/stash/library/path")
            continue
        if not any(path_is_under(folder, lib) for lib in libs):
            row.update(action="error", note=f"{folder} isn't inside a Stash library folder "
                                            f"({', '.join(libs) or 'none set'}); check the path mapping")
            continue
        try:
            uuids, models = read_gdl_archive(collsync_archive_path(source, d["id"], d["target"]))
        except SyncError as exc:
            row.update(action="error", note=str(exc))
            continue
        ids = folder_ids(folder)
        row.update(archive=len(uuids), archive_models=len(models), on_disk=len(ids))
        if not os.path.isdir(folder):
            if uuids:
                row.update(action="error", note=f"{folder} doesn't exist, but the Docker service downloaded "
                                                f"{len(uuids)} files for it: check the path mapping")
                continue
            row["note"] = "folder not created yet; nothing downloaded"
        existing = by_id.get(d["id"])
        if existing and norm_folder(existing["folder"]) != norm_folder(folder):
            row.update(action="skipped", note=f"already synced by Sourcerer into {existing['folder']}; left as it is")
            continue
        row["action"] = "merged" if existing else "added"
        if dry:
            continue
        store.uuids_add(d["id"], folder, uuids)
        have = store.archive_load(d["id"], folder)
        for iid in sorted(set(ids) - have, key=int):
            store.archive_add(d["id"], folder, iid)
        status = d["status"]
        carry = {k: status.get(k) for k in ("remote_total", "remote_total_at") if status.get(k) is not None}
        carry["imported_from_docker"] = int(clock.now())
        if not existing:
            carry["total_downloaded"] = int(status.get("total_downloaded") or 0)
        store.cstatus(d["id"], **carry)
        if existing:
            merged += 1
        else:
            entry = {"id": d["id"], "name": d["name"], "type": d["type"], "folder": folder,
                     "enabled": d["enabled"], "added": d["added"] or clock.now()}
            cols.append(entry)
            by_id[d["id"]] = entry
            added += 1
    if not dry:
        patch = {IMPORT_STATE_SETTING: source, IMPORT_MAP_SETTING: map_text.strip()}
        if added:
            patch[COLLECTIONS_SETTING] = json.dumps(cols)
        save_plugin_settings(stash, plugin_id, patch)
    active = [r for r in rows if r["action"] in ("added", "merged") and r["enabled"] and r["active"]]
    report = {"at": int(clock.now()), "dry_run": dry, "source": source, "map": map_text.strip(),
              "collections": rows, "added": added, "merged": merged,
              "docker_still_active": [r["id"] for r in active]}
    os.makedirs(assets_dir, exist_ok=True)
    write_json_atomic(os.path.join(assets_dir, IMPORT_FILE), report, indent=None)
    take = [r for r in rows if r["action"] in ("added", "merged")]
    bad = [r for r in rows if r["action"] == "error"]
    kept = [r for r in rows if r["action"] == "kept"]
    files = sum(r["archive"] for r in take)
    disk = sum(r["on_disk"] for r in take)
    msg = (f"{'Would take over' if dry else 'Took over'} {len(take)} collection{'s' * (len(take) != 1)} "
           f"({files} downloads from the archives, {disk} files recognised on disk)")
    if kept:
        msg += f"; {len(kept)} left to the Docker service"
    if bad:
        msg += f"; {len(bad)} with problems: " + "; ".join(f"{r['name']}: {r['note']}" for r in bad)
    if active:
        msg += ("; the Docker service is still syncing " + ", ".join(r["name"] for r in active)
                + ": turn those off there or stop the container before Sourcerer syncs")
    return msg


# ---------------------------------------------------------------- the view the UI reads

# ---------------------------------------------------------------- metadata look-up (task #567)

LOOKUP_FILE = "civitai_lookup.json"


def image_id_of(path):
    """The Civitai image id a media file's name starts with (`48213380.mp4`, `48213380_name.png`), or None.
    JSON sidecars, partial downloads and hidden files have none."""
    name = os.path.basename(str(path or ""))
    if not name or name.startswith(".") or name.endswith((".part", ".json", ".tmp")):
        return None
    m = ID_NAME.match(name)
    return m.group(1) if m else None


def _soft(fn, *args):
    """A metadata call whose 4xx (e.g. generation data hidden for this image) just means "none"."""
    try:
        return fn(*args)
    except RateLimited:
        raise
    except CivitaiError as exc:
        if exc.status and 400 <= exc.status < 500:
            return None
        raise


def lookup_sidecar(api, media_path, iid, workflows=True, now=None):
    """Ask Civitai about one image id and write the same sidecar the sync writes next to media_path.
    Up to four API calls (image.get, tag.getVotableTags, image.getGenerationData, post.get), paced by
    the client. Raises NotFound, RateLimited or CivitaiError; OSError if the folder isn't writable."""
    img = api.image(iid)
    tags = _soft(api.votable_tags, img["id"])
    gen = None
    if img.get("hasMeta") is not False and img.get("hideMeta") is not True:
        gen = _soft(api.generation_data, img["id"])
    post = _soft(api.post, img["postId"]) if img.get("postId") else None
    kw = {"file": img, "user": img.get("user")}
    try:
        kw["url"] = media_urls(dict(img))[0][0]
    except CivitaiError:
        pass
    info = NOT_CHECKED
    if workflows:
        try:
            info = save_workflows(media_path, gen)
        except OSError:
            info = None
    side = sidecar_path(media_path)
    write_json_atomic(side, build_sidecar(kw, os.path.basename(media_path), tags, gen, post, info, now=now))
    return side


def write_view(store, s, assets_dir, now, fresh=False):
    """assets/civitai_sync.json: every configured collection with its size, files on disk, files
    left, bytes on disk, backoff and last result, plus the loop and the round. No secrets.
    Folder counts come from folder_usage's cache unless a folder changed (or fresh)."""
    st = store.load()
    usage = folder_usage([c["folder"] for c in s.collections], os.path.join(store.dir, USAGE_FILE), fresh)
    rnd = st.get("round")
    docker, docker_error = docker_overlap_map(s.raw, now)
    out = []
    for c in s.collections:
        cs = st["collections"].get(c["id"]) or {}
        u = usage[c["folder"]]
        on_disk, with_metadata = u["files"], u["with_metadata"]
        total = cs.get("remote_total")
        prog = (rnd or {}).get("progress", {}).get(c["id"]) if rnd else None
        out.append({
            "id": c["id"], "name": c["name"], "type": c["type"], "folder": c["folder"], "enabled": c["enabled"],
            "max_files": c.get("max_files"),
            "url": f"{SITE}/collections/{c['id']}",
            "total": total, "on_disk": on_disk, "left": max(total - on_disk, 0) if isinstance(total, int) else None,
            "with_metadata": with_metadata, "bytes": u["bytes"],
            "total_downloaded": cs.get("total_downloaded") or 0,
            "running": bool(cs.get("running")) and bool(rnd),
            "backoff_level": cs.get("backoff_level") or 0, "backoff_until": cs.get("backoff_until"),
            "backing_off": bool((cs.get("backoff_until") or 0) > now),
            "last_start": cs.get("last_start"), "last_end": cs.get("last_end"),
            "last_result": cs.get("last_result"), "last_error": cs.get("last_error"),
            "last_downloaded": cs.get("last_downloaded"), "last_skipped": cs.get("last_skipped"),
            "last_metadata": cs.get("last_metadata"), "last_failed": cs.get("last_failed"),
            "round_progress": {k: prog.get(k) for k in ("position", "downloaded", "skipped")} if prog else None,
            "imported_from_docker": cs.get("imported_from_docker"),
            "docker_overlap": {"active": any(h["active"] for h in docker[c["id"]]), "collections": docker[c["id"]],
                               "message": overlap_message(docker[c["id"]])} if c["id"] in docker else None,
        })
    loop = st.get("loop") or {}
    hb = loop.get("heartbeat") or 0
    view = {
        "updated_at": int(now), "has_api_key": bool(s.key), "root": s.root,
        "loop": {"wanted": bool(loop.get("wanted")), "state": loop.get("state"), "message": loop.get("message"),
                 "heartbeat": hb, "alive": bool(hb and now - hb < STALE_SECONDS)},
        "next_round_at": st.get("next_round_at") or 0,
        "round": {k: rnd.get(k) for k in ("id", "started_at", "ids", "done", "only")} if rnd else None,
        "settings": {"interval_hours": s.interval_hours, "max_files": s.max_files, "file_sleep": list(s.file_sleep),
                     "api_sleep": list(s.api_sleep), "rate": s.rate, "sleep_429": s.sleep_429,
                     "pause_between": s.pause_between, "nsfw": s.nsfw == 31, "workflows": s.workflows,
                     "scan": s.scan},
        "collections": out,
        # each folder once, so two collections sharing a folder don't count its files twice
        "bytes": sum(u["bytes"] for u in usage.values()),
        "docker": {"source": str(s.raw.get(IMPORT_STATE_SETTING) or "").strip() or None, "error": docker_error,
                   "overlaps": len(docker)},
    }
    os.makedirs(assets_dir, exist_ok=True)
    write_json_atomic(os.path.join(assets_dir, VIEW_FILE), json.loads(redact(json.dumps(view), s.key)), indent=None)
    return view


# ---------------------------------------------------------------- the small tasks

def task_list(stash, raw_settings, assets_dir, clock=None, opener=None):
    """collections_list: the account's collections -> assets/civitai_collections.json."""
    s = SyncSettings(raw_settings)
    clock = clock or Clock()
    api = Civitai(s.key, s.site, opener, clock, None, s.api_sleep, s.sleep_429, None, s.nsfw)
    cols = api.my_collections()
    configured = {c["id"]: c for c in s.collections}
    for c in cols:
        if not c["syncable"]:
            c["reason"] = ("Model collections are left to Civitai Collection Sync" if c["type"] == "Model"
                           else f"{c['type']} collections can't be synced")
        cfg = configured.get(c["id"])
        c["configured"] = {"folder": cfg["folder"], "enabled": cfg["enabled"]} if cfg else None
        c["suggested_folder"] = f"{s.root}/{slug(c['name'])}" if s.root else None
        c["url"] = f"{SITE}/collections/{c['id']}"
    data = {"fetched_at": int(clock.now()), "collections": cols}
    os.makedirs(assets_dir, exist_ok=True)
    write_json_atomic(os.path.join(assets_dir, LIST_FILE), json.loads(redact(json.dumps(data), s.key)), indent=None)
    n_sync = sum(1 for c in cols if c["syncable"])
    return f"{len(cols)} collection{'s' * (len(cols) != 1)} on the account, {n_sync} that can be synced"


def task_add(stash, raw_settings, plugin_id, args, clock=None, opener=None):
    """collections_add: collection (id or link), folder (default <civitai_sync_root>/<name>),
    enabled. Adding one that's already there changes its folder / on-off."""
    s = SyncSettings(raw_settings)
    cid = collection_id(args.get("collection"))
    api = Civitai(s.key, s.site, opener, clock or Clock(), None, s.api_sleep, s.sleep_429, None, s.nsfw)
    info = api.collection(cid)
    if info["type"] not in SYNCABLE_TYPES:
        raise SyncError(f"'{info['name']}' is a {info['type']} collection; Sourcerer syncs Image and Post collections")
    folder = norm_folder(args.get("folder"))
    if not folder:
        existing = next((c for c in s.collections if c["id"] == cid), None)
        if existing:
            folder = existing["folder"]
        elif s.root:
            folder = f"{s.root}/{slug(info['name'])}"
        else:
            raise SyncError("choose a folder (or set civitai_sync_root for a default)")
    if ".." in folder.split("/") or not folder.startswith("/"):
        raise SyncError("the folder must be an absolute path without '..'")
    libs = library_paths(stash)
    if not any(path_is_under(folder, lib) for lib in libs):
        raise SyncError(f"{folder} isn't inside a Stash library folder ({', '.join(libs) or 'none set'})")
    enabled = args.get("enabled")
    limit = args.get("max_files")
    cols = [dict(c) for c in s.collections]
    now = (clock or Clock()).now()
    for c in cols:
        if c["id"] == cid:
            c.update(name=info["name"], type=info["type"], folder=folder,
                     enabled=c["enabled"] if enabled in (None, "") else _flag(enabled))
            if limit is not None:
                c["max_files"] = parse_limit(limit)
            break
    else:
        cols.append({"id": cid, "name": info["name"], "type": info["type"], "folder": folder,
                     "enabled": True if enabled in (None, "") else _flag(enabled), "added": now,
                     "max_files": parse_limit(limit)})
    save_plugin_settings(stash, plugin_id, {COLLECTIONS_SETTING: json.dumps(cols)})
    return f"'{info['name']}' syncs into {folder}"


def task_remove(stash, raw_settings, plugin_id, args):
    """collections_remove: stop syncing it. Its files (and its archive) stay."""
    s = SyncSettings(raw_settings)
    cid = collection_id(args.get("collection"))
    cols = [c for c in s.collections if c["id"] != cid]
    if len(cols) == len(s.collections):
        return f"collection {cid} wasn't set up"
    save_plugin_settings(stash, plugin_id, {COLLECTIONS_SETTING: json.dumps(cols)})
    return f"collection {cid} removed; its files stay where they are"


def task_recheck(raw_settings, state_dir, args):
    """collections_recheck: forget what was downloaded, so the next run looks at every item again.
    Files already in the folder are still skipped; files you deleted come back."""
    s = SyncSettings(raw_settings)
    cid = collection_id(args.get("collection"))
    n = Store(state_dir).archive_forget(cid)
    return f"collection {cid}: forgot {n} download archive{'s' * (n != 1)}; the next run re-checks every item"


def task_stop(state_dir):
    """collections_stop: the keeps-running task ends at its next step and isn't restarted."""
    store = Store(state_dir)

    def fn(d):
        d["loop"]["wanted"] = False
        d["round"] = None
    store.update(fn)
    return "Civitai sync stopped; the running task ends at its next step"


def maybe_resume(stash, state_dir, plugin_id, now=None):
    """From the hook: if the loop should be running but has gone quiet (Stash restarted, say),
    queue it again. Cheap when it's alive: one file read."""
    store = Store(state_dir)
    st = store.load()
    loop = st.get("loop") or {}
    now = now if now is not None else time.time()
    if not loop.get("wanted") or now - (loop.get("heartbeat") or 0) < STALE_SECONDS:
        return False
    if sync_jobs(job_queue(stash), ("READY", "RUNNING")):
        return False
    store.update(lambda d: d["loop"].update(heartbeat=now, state="restarting"))
    run_plugin_task(stash, plugin_id, LOOP_TASK, {"mode": "collections_sync", "relay": "1"})
    return True



# ---------------------------------------------------------------- generation recipes for LewdGen (task #692)

RECIPES_FILE = "civitai_recipes.json"
RECIPES_SCHEMA = "mrstash-sourcerer-recipes/1"
RECIPES_SETTING = "civitai_recipes_max"
RECIPES_MAX_DEFAULT = 2000
RECIPE_FILE_BYTES = 4_000_000        # a bigger .json next to media is not a sidecar
# The sidecar fields a recipe needs; not the raw answers, the author, the paths or the URLs of files.
RECIPE_KEYS = ("id", "type", "title", "base_model", "width", "height", "rating", "nsfw_level", "page_url",
               "prompt", "negative_prompt", "generation", "resources", "hashes", "civitai_resources", "stats",
               "synced_at")


def recipes_max(raw_settings):
    """civitai_recipes_max: how many recipes the export keeps (newest sidecars first); 0 turns it off."""
    v = (raw_settings or {}).get(RECIPES_SETTING)
    if v is None or str(v).strip() == "":
        return RECIPES_MAX_DEFAULT
    try:
        return max(int(float(v)), 0)
    except (TypeError, ValueError):
        return RECIPES_MAX_DEFAULT


def recipe_of(side):
    """How a sidecar's image was made, as a sidecar with only the fields LewdGen needs (so LewdGen reads each
    entry like a sidecar file), or None when it isn't a Civitai sidecar or has no prompt (Civitai hides the
    generation data of some posts). Sidecars written before 2.7.0, and Civitai Collection Sync's, carry the
    hashes and civitaiResources only in the raw answers; they are lifted out here."""
    if not isinstance(side, dict) or not str(side.get("schema") or "").startswith("civitai-collection-sync/"):
        return None
    civ = side.get("civitai") if isinstance(side.get("civitai"), dict) else {}
    gen = civ.get("generation") if isinstance(civ.get("generation"), dict) else {}
    image = civ.get("image") if isinstance(civ.get("image"), dict) else {}
    meta = gen.get("meta") if isinstance(gen.get("meta"), dict) else (
        image.get("meta") if isinstance(image.get("meta"), dict) else {})
    prompt = side.get("prompt") if isinstance(side.get("prompt"), str) else meta.get("prompt")
    if not isinstance(prompt, str) or not prompt.strip():
        return None
    out = {"schema": side.get("schema")}
    out.update({k: side.get(k) for k in RECIPE_KEYS if side.get(k) is not None})
    out["prompt"] = prompt
    if not isinstance(out.get("negative_prompt"), str) and isinstance(meta.get("negativePrompt"), str):
        out["negative_prompt"] = meta["negativePrompt"]
    fill = {"generation": _generation(meta), "hashes": _meta_hashes(meta),
            "civitai_resources": _meta_resources(meta),
            "resources": _plain(gen.get("resources")) if isinstance(gen.get("resources"), list) else None}
    for k, v in fill.items():
        if not out.get(k) and v:
            out[k] = v
    if not out.get("base_model") and (image.get("baseModel") or meta.get("baseModel")):
        out["base_model"] = image.get("baseModel") or meta.get("baseModel")
    return out


def recipe_files(folders):
    """[(mtime, path)] of the Civitai sidecars under folders, newest first: `.json` files whose name starts with
    a Civitai image id (`48213380.json`, `48213380_name.json`, `48213380.civitai.json`), not the ComfyUI
    `.workflow.json` / `.prompt.json`. Hidden folders are skipped, and media is never opened."""
    found, seen = [], set()
    for root in folders or ():
        for d, dirs, files in os.walk(root):
            dirs[:] = [x for x in dirs if not x.startswith(".")]
            for f in files:
                if (not f.endswith(".json") or f.startswith(".") or f.endswith((WORKFLOW_SUFFIX, PROMPT_SUFFIX))
                        or not ID_NAME.match(f)):
                    continue
                p = os.path.join(d, f)
                real = os.path.realpath(p)
                if real in seen:
                    continue
                seen.add(real)
                try:
                    st = os.stat(p)
                except OSError:
                    continue
                if st.st_size <= RECIPE_FILE_BYTES:
                    found.append((st.st_mtime, p))
    found.sort(key=lambda x: (-x[0], x[1]))
    return found


def export_recipes(folders, assets_dir, now, most=RECIPES_MAX_DEFAULT):
    """Write assets/civitai_recipes.json: the generation recipes of the newest sidecars under folders (at most
    `most`, one per Civitai image id), for LewdGen's known-good recipes. Stash serves it at
    /plugin/MRStashSourcerer/assets/civitai_recipes.json and the MRStashDeviceAuth sidecar passes it to paired
    devices. Returns the file's summary (without the recipes)."""
    files = recipe_files(folders)
    recipes, ids = [], set()
    counts = {"sidecars": len(files), "read": 0, "no_prompt": 0, "not_sidecar": 0, "unreadable": 0,
              "duplicates": 0}
    budget = max(most * 3, 500)          # sidecars read at most, when many have no prompt
    for _, path in files:
        if len(recipes) >= most or counts["read"] >= budget:
            break
        counts["read"] += 1
        try:
            with open(path, encoding="utf-8") as fh:
                side = json.load(fh)
        except (OSError, ValueError):
            counts["unreadable"] += 1
            continue
        if not isinstance(side, dict) or not str(side.get("schema") or "").startswith("civitai-collection-sync/"):
            counts["not_sidecar"] += 1
            continue
        rec = recipe_of(side)
        if rec is None:
            counts["no_prompt"] += 1
            continue
        key = str(rec.get("id") or "") or path
        if key in ids:
            counts["duplicates"] += 1
            continue
        ids.add(key)
        recipes.append(rec)
    data = {"schema": RECIPES_SCHEMA, "updated_at": int(now), "max": most, "count": len(recipes),
            "truncated": counts["read"] < len(files), "counts": counts, "recipes": recipes}
    os.makedirs(assets_dir, exist_ok=True)
    write_json_atomic(os.path.join(assets_dir, RECIPES_FILE), data, indent=None)
    return {k: v for k, v in data.items() if k != "recipes"}


def recipes_message(summary):
    n = summary["count"]
    c = summary["counts"]
    return (f"{RECIPES_FILE}: {n} generation recipe{'s' * (n != 1)} for LewdGen from {c['sidecars']} sidecar"
            f"{'s' * (c['sidecars'] != 1)}" + (f", {c['no_prompt']} without a prompt" if c["no_prompt"] else "")
            + (" (newest only)" if summary["truncated"] else ""))

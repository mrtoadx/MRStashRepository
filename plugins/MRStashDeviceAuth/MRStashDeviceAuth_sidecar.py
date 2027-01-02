#!/usr/bin/env python3
"""
MRStashDeviceAuth Sidecar — MRStashDeviceAuth_sidecar.py  v0.18.0

Flask HTTP server that runs inside the Stash Docker container on port 9997
(configurable). Stash executes this via the plugin task system.

Changelog v0.18.0
-----------------
- MRStashColdStorage in the plugin tools (task #1899, the phone apps): the operations
  folder_status, folder and folders list the cold storage folders with their sync
  status, change the list and browse for a folder. Not the storage's login or key, and
  no tasks. The client contract is docs/cold-storage.md.

Changelog v0.17.0
-----------------
- MRStashSanitize's Organize in the plugin tools (task #1882, the phone apps): its
  tasks and report files are allowlisted, and POST /plugins/<id>/operation runs an
  allowlisted plugin operation (runPluginOperation) and hands back its answer.
  GET /plugins lists each plugin's `operations`.

Changelog v0.16.0
-----------------
- POST /actions/request-batch (admin secret): a plugin in the Stash page (MRStashReaper)
  queues delete requests for many scenes. With auto-approve on it refuses until the page
  confirms the user was told, then carries them out in the background.
- GET /summary also says whether delete requests are auto-approved.

Changelog v0.15.0
-----------------
- Start with Stash (task #1777): `MRStashDeviceAuth_sidecar.py --autostart`,
  run by whatever starts Stash (the container's command, a service unit), starts
  the sidecar without anyone opening the Stash UI. Stash itself has no startup
  trigger for plugins. It finds Stash's address in config.yml / STASH_* instead
  of the task's stdin, does nothing if the plugin is turned off in Stash, and
  may run before Stash is up.
- Two starts at the same moment (autostart and the UI's) can't leave two
  sidecars or disturb each other's state: the port is claimed before anything
  is read or written, and the one that doesn't get it exits.

Changelog v0.14.0
-----------------
- Undo window for delete requests (task #813, the phone's Play delete mode):
  POST /actions/request with type delete_scene takes undo_seconds (1-60). The
  request is queued as usual but nothing may carry it out until that many
  seconds have passed: auto-approve waits for the window to end (a timer, also
  rescheduled after a restart) and an admin's approve skips it meanwhile, so
  POST /actions/cancel can still withdraw it. The device's view of an action
  gains undo_until (ISO time, "" when there is none).

Changelog v0.13.0
-----------------
- Stash's scrubber thumbnails for paired devices (task #726): GET /vtt/<scene_id>
  proxies Stash's /scene/<id>/vtt/thumbs with each cue's sprite reference
  rewritten to the sidecar's own /sprite/<scene_id> (carrying ?token= when the
  VTT was fetched with it), and GET /sprite/<scene_id> proxies the
  /scene/<id>/vtt/sprite image. Read-only and device-token gated like
  /screenshot; 404 with no body when Stash hasn't generated the sprites.

Changelog v0.12.1
-----------------
- MRStashSourcerer's civitai_recipes.json is readable through
  GET /plugins/MRStashSourcerer/assets/ (task #692): the generation recipes
  (prompt, checkpoint, LoRAs and weights, settings) Sourcerer exports from its
  Civitai sidecars, which LewdGen imports as known-good recipes with its paired
  device token.

Changelog v0.12.0
-----------------
- MRStashSourcerer in the plugin tools (task #567): its Civitai Info, Folder Tags
  rules, "Look up Civitai metadata" and Civitai collection sync tasks are
  allowlisted (PLUGIN_TOOLS), with its report files. POST
  /plugins/<id>/folder-rules saves MRStashSanitize's or MRStashSourcerer's rules
  (/plugins/sanitize/folder-rules still works).
- Sourcerer's Civitai API key can be set from the phone apps through GET/POST
  /plugins/MRStashSourcerer/civitai-key, which only ever answers {saved}. The
  /graphql proxy masks secret plugin settings (SECRET_PLUGIN_SETTINGS:
  civitai_api_key) in every answer, so `configuration { plugins }` no longer hands
  the key to paired devices.

Changelog v0.11.0
-----------------
- Approve pairing requests from a paired app (the iPhone app, task #438): an
  admin turns on "Can approve pairings" for a device in Stash (POST
  /devices/approver, can_approve in pairing.json, off by default). That device
  may then GET /approvals (long-poll with since/wait) and POST
  /approvals/approve or /approvals/deny. Devices it approves record
  approved_by. Pending requests now carry requested_at, ip and user_agent.

Changelog v0.9.0
----------------
- MR Stash plugin tools for headsets, behind the new plugin_tools setting (off by
  default): GET /plugins, POST /plugins/run (allowlisted MRStash plugin tasks),
  GET /plugins/<id>/assets/<file> (the reports those tasks write), POST
  /plugins/sanitize/folder-rules. While it is on, /graphql also lets devices run
  PLUGIN_TOOL_MUTATIONS (tagCreate, bulkSceneUpdate, bulkImageUpdate,
  bulkGalleryUpdate), which the plugins' own UIs use.

Changelog v0.8.0
----------------
- Settings (settings.json, edited in the Stash modal's Settings tab, all off
  by default): share_storage, auto_approve_delete, auto_delete_files,
  auto_approve_edits. GET/POST /settings (admin).
- GET /library/storage: used/free space per drive holding a library folder,
  only when share_storage is on.
- With auto-approve on, /actions/request runs the action at once and answers
  with the outcome (status approved/failed, auto_approved: true).

Changelog v0.5.0
----------------
- Pending-action queue. Headsets can *request* destructive operations
  (currently: delete_scene) via /actions/request; an admin approves or denies
  them from the Stash UI modal. Persisted to actions.json; resolved entries
  are kept for ACTION_HISTORY_DAYS so devices can see the outcome.
- /graphql proxy now rejects any mutation not in DEVICE_MUTATION_ALLOWLIST
  (403). Previously a device could call sceneDestroy etc. directly.
- GET /summary returns pending pairing + action counts for the navbar badge.

Changelog v0.4.0
----------------
- SECURITY: Admin endpoints (/pending, /devices, /pair/approve, /pair/deny,
  /revoke, /logs) now require an X-Admin-Secret header. The secret is
  generated on first boot, persisted to admin_secret.txt (0600), and exposed
  to the Stash UI via a plugin asset file that only authenticated Stash
  sessions can read.
- The public management HTML UI has been removed. The root page is now a
  static stub directing users to open Stash. All device management happens
  inside a modal in the Stash SPA (MRStashDeviceAuth.js).
- /pair/approve, /pair/deny, /revoke now return JSON instead of redirecting,
  and accept both JSON and form bodies for backward compatibility.
- Streaming, screenshot, graphql proxy, /pair, /pair/status, /auth/validate,
  and /health remain unauthenticated or device-token-gated as before — they
  are either the pairing bootstrap or gated by the per-device UUID token.

Endpoints
---------
  Open (intentionally):
    GET  /health                    Liveness check
    GET  /                          Static info stub
    POST /pair                      Request a pairing code
    GET  /pair/status?code=...      Headset polls for approval
    POST /auth/validate             Headset validates stored token
    POST /graphql                   Authenticated GraphQL proxy (device token)
    GET  /stream/<scene_id>         Authenticated stream proxy (device token)
    GET  /screenshot/<scene_id>     Authenticated screenshot proxy (device token)
    GET  /preview/<scene_id>        Authenticated preview proxy (device token)
    GET  /vtt/<scene_id>            Scrubber WebVTT (device token); cues point at /sprite/<id>
    GET  /sprite/<scene_id>         Scrubber sprite sheet (device token); both 404 if not generated
    POST /actions/request           Queue an action, e.g. {type:"delete_scene", scene_id}
                                    optional: delete_file (device's intent: true = delete
                                    the file too, false = remove from library only; omitted
                                    = admin decides), merge_into (keeper scene id: its
                                    tags/performers/rating absorb this scene's after delete),
                                    undo_seconds (1-60: nothing carries it out, not even
                                    auto-approve, until that long after the request, so the
                                    device can still cancel it; v0.14.0)
    GET  /actions/mine[?scene_id=]  This device's requests + their status
                                    or {type:"update_scene", scene_id, edit:{…}}: a metadata edit
                                    (title, details, date, code, studio, performers, groups,
                                    tags; new names are created on approval). See _parse_edit.
    POST /actions/cancel            Withdraw this device's pending request {id}
    GET  /approvals[?since=&wait=]  Pending pairing requests for a device with can_approve →
                                    {allowed, device_name, seq, pending:[{code, device_name,
                                    expires_in, requested_at, ip, user_agent}]}. allowed=false
                                    (empty list) without the flag. With since equal to the current
                                    seq it waits up to `wait` (≤25) seconds for a change.
    POST /approvals/approve         {code} approve a pairing request (403 without can_approve)
    POST /approvals/deny            {code} deny a pairing request (403 without can_approve)
    POST /duplicates/exclude-tag    Find or create the _DuplicateExclude tag → {id, name}
    POST /favorites/tag             Find or create the Favorite tag → {id, name}
    POST /display-mode/tag          Find or create one VR format tag {name} (VR180, VR180TB, …) → {id, name}
    POST /library/scan              Start a Stash library scan (saved Scan defaults) → {job_id, already_running}
    GET  /plugins                   MRStash plugins a headset can drive → {enabled, plugins:[{id, label,
                                    installed, enabled, version, tasks, operations}]}; enabled=false unless plugin_tools
    POST /plugins/run               {plugin, task, args:{…}} → {job_id}. Allowlisted tasks and argument
                                    keys only (PLUGIN_TOOLS); progress via findJob on /graphql
    POST /plugins/<id>/operation    {operation, args:{…}} → {result}. Allowlisted plugin operations with typed
                                    arguments only (PLUGIN_TOOLS); what the plugin refuses is in result.error
    GET  /plugins/<id>/assets/<f>   A plugin task's report file (allowlisted names), e.g. audit.json
    POST /plugins/<id>/folder-rules {rules:[…]} Folder Tags rules of MRStashSanitize (also at the v0.9 path
                                    /plugins/sanitize/folder-rules) or MRStashSourcerer (merged into its settings)
    GET  /plugins/MRStashSourcerer/civitai-key   {saved} whether Sourcerer has a Civitai API key
    POST /plugins/MRStashSourcerer/civitai-key   {key} save it / {clear:true} remove it → {saved}.
                                    Write-only: the key never goes back to a device
    GET  /library/storage           Used/free space per library drive → {enabled, drives:[{label,
                                    paths, total, used, free, error}], updated_at, error}.
                                    enabled=false (no drives) unless the share_storage setting is on.

  Admin-secret gated:
    GET  /summary                   {pending_pairings, pending_actions}
    GET  /settings                  {settings, defaults, storage, storage_error}
    POST /settings                  {share_storage?, auto_approve_delete?, auto_delete_files?,
                                     auto_approve_edits?, plugin_tools?} (booleans; settings.json). With an
                                    auto_approve_* setting on, matching /actions/request calls run
                                    at once and answer with the outcome (status approved/failed).
    GET  /actions?status=pending|all
    POST /actions/resolve           {ids:[…]|"all", decision:"approve"|"deny", delete_file}
                                    (delete_file only applies to requests that didn't set it)
    GET  /logs?n=<lines>            Tail sidecar.log
    GET  /pending                   List pending pairing codes
    GET  /devices                   List paired devices (with can_approve, approved_by)
    POST /devices/approver          {token_id, can_approve} let a device approve pairing requests
    POST /pair/approve              Approve a pairing code
    POST /pair/deny                 Deny a pairing code
    POST /revoke                    Revoke a device token

Auth model
----------
  Headset       → Authorization: Bearer <device-token-uuid>
                  or ?token=<uuid> (for VideoPlayer stream URLs)
  Stash UI      → X-Admin-Secret: <64-hex-secret>
                  Secret is read from a plugin asset file that only
                  authenticated Stash users can fetch.
"""

import json
import hmac
import os
import random
import re
import subprocess
import sys
import tempfile
import time
import threading
import uuid
import logging
import signal
import atexit
from collections import deque
from datetime import datetime, timezone
from functools import wraps
from pathlib import Path
from urllib.parse import urlencode

# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------
logging.basicConfig(
    level=logging.INFO,
    format="[MRStashDeviceAuth] %(asctime)s %(levelname)s %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
log = logging.getLogger("MRStashDeviceAuth")

def _pip_hint() -> str:
    if sys.platform == "win32":
        return "pip install flask requests pyyaml"
    return "pip3 install flask requests pyyaml --break-system-packages"

try:
    import yaml
    import requests
    from flask import Flask, Response, jsonify, request, stream_with_context, abort, redirect
    log.info("All dependencies imported successfully.")
except ImportError as exc:
    logging.basicConfig()
    logging.getLogger("MRStashDeviceAuth").error(
        "Missing dependency — run: %s\n%s", _pip_hint(), exc
    )
    sys.exit(1)

try:
    from PIL import Image
    import io
    HAS_PILLOW = True
except ImportError:
    HAS_PILLOW = False
    pillow_hint = "pip install Pillow" if sys.platform == "win32" else "pip3 install Pillow --break-system-packages"
    log.warning("Pillow not installed — screenshot resizing disabled. Run: %s", pillow_hint)

# ---------------------------------------------------------------------------
# Paths & constants
# ---------------------------------------------------------------------------
PLUGIN_ID         = "MRStashDeviceAuth"
PLUGIN_DIR        = Path(__file__).parent.resolve()
PAIRING_FILE      = PLUGIN_DIR / "pairing.json"
LOG_FILE          = PLUGIN_DIR / "sidecar.log"
PID_FILE = Path(tempfile.gettempdir()) / "stashvr_sidecar.pid"
ADMIN_SECRET_FILE = PLUGIN_DIR / "admin_secret.txt"
ASSETS_DIR        = PLUGIN_DIR / "assets"
ADMIN_SECRET_ASSET = ASSETS_DIR / "admin_secret.json"
ACTIONS_FILE      = PLUGIN_DIR / "actions.json"
SETTINGS_FILE     = PLUGIN_DIR / "settings.json"

def _default_stash_config_path() -> Path:
    if sys.platform == "win32":
        return Path.home() / ".stash" / "config.yml"
    return Path("/root/.stash/config.yml")

STASH_CONFIG_PATH = Path(os.environ.get("STASH_CONFIG", str(_default_stash_config_path())))
STASH_BASE        = "http://localhost:9999"
STASH_GRAPHQL_URL = f"{STASH_BASE}/graphql"

CODE_TTL_SECONDS     = 300
APPROVED_TTL_SECONDS = 60
DEFAULT_PORT         = 9997
STREAM_CHUNK_SIZE    = 1024 * 64
LOG_MAX_LINES        = 1000

# Code identity. A plugin update replaces this file on disk but not the code
# already running, so /health reports which code is live; the Start task and
# the update watcher compare it with the file on disk.
SELF_FILE            = Path(__file__).resolve()
UPDATE_CHECK_SECONDS = 15
UPDATE_MAX_WAIT      = 30 * 60      # restart anyway after this long, even if busy


def _file_hash(path: Path) -> str:
    import hashlib
    return hashlib.sha256(path.read_bytes()).hexdigest()[:12]


def _plugin_version() -> str:
    try:
        text = (SELF_FILE.parent / "MRStashDeviceAuth.yml").read_text()
        m = re.search(r"^version:\s*(\S+)", text, re.M)
        return m.group(1) if m else "?"
    except OSError:
        return "?"


CODE_HASH      = _file_hash(SELF_FILE)
PLUGIN_VERSION = _plugin_version()

# Pending-action queue
ACTION_TYPES          = {"delete_scene", "update_scene"}
ACTION_HISTORY_DAYS   = 30          # resolved actions older than this are pruned
ACTION_REASON_MAX_LEN = 280
ACTION_BATCH_MAX      = 200         # scenes per /actions/request-batch call
ACTION_UNDO_MAX       = 60          # longest undo window a delete request may ask for (seconds)

# Duplicate-manager support
DUPLICATE_EXCLUDE_TAG = "_DuplicateExclude"
FAVORITE_TAG          = "Favorite"   # scene favorites (heart) are this tag
# VR format tags the headset saves from the interstitial's display-mode dropdown.
# Only these names can be created through /display-mode/tag. Keep in step with
# SceneDisplayTags.cs in MRStash.
DISPLAY_MODE_TAGS     = ("VR180", "VR180TB", "VR180Fisheye", "VR360", "VR360TB", "VR360Mono", "Flat",
                         "3D-SBS-Half", "3D-SBS-Full")   # flat 3D side-by-side (not VR)
DELETE_SUFFIX         = ".delete"   # Stash soft-deletes by renaming to "<name>.delete"
MAX_NAME_BYTES        = 255         # ext4/xfs/apfs; SMB/eCryptfs can be lower

# Library scan requests from headsets (/library/scan)
LIBRARY_SCAN_COOLDOWN = 60          # seconds between scans a device may start

# Settings an admin changes in the Stash modal's Settings tab (settings.json).
# Everything is off by default: headsets get nothing extra and every request
# waits for approval until an admin turns it on.
SETTINGS_DEFAULTS = {
    "share_storage":        False,  # /library/storage: free space of the library drives
    "auto_approve_delete":  False,  # delete_scene requests run as soon as they arrive
    "auto_delete_files":    False,  # …and delete the file when the headset didn't choose
    "auto_approve_edits":   False,  # update_scene requests run as soon as they arrive
    "plugin_tools":         False,  # headsets drive the MRStash plugins (/plugins/*, PLUGIN_TOOL_MUTATIONS)
}
STORAGE_CONFIG_TTL   = 60           # seconds to cache Stash's library folder list
STORAGE_STAT_TIMEOUT = 3            # seconds per folder; a hung network mount is skipped

# GraphQL mutations a headset may run through /graphql. Everything else is
# rejected with 403 — destructive operations (sceneDestroy, deleteFiles,
# execSQL, configureGeneral, runPluginTask, …) must go through the
# /actions queue and be approved by an admin in the Stash UI.
# Add to this set if the client starts using a new (non-destructive) mutation;
# rejected names are logged so they're easy to spot.
DEVICE_MUTATION_ALLOWLIST = {
    "sceneSaveActivity",
    "sceneAddPlay",
    "sceneIncrementPlayCount",
    "sceneIncrementO",
    "sceneAddO",
    "sceneDecrementO",
    "sceneUpdate",          # ratings / organized flag / tag edits
}

# Extra mutations a headset may run while the plugin_tools setting is on: what the
# MRStash plugins' own UIs run from the browser (VR Tagger and Sanitize create
# tags; Folder Tags adds/removes tags on everything under a folder).
PLUGIN_TOOL_MUTATIONS = {
    "tagCreate",
    "bulkSceneUpdate",
    "bulkImageUpdate",
    "bulkGalleryUpdate",
}

# ---------------------------------------------------------------------------
# In-memory state
# ---------------------------------------------------------------------------
pending_codes:  dict = {}   # code  -> {device_name, expires_at, requested_at, ip, user_agent}
approved_codes: dict = {}   # code  -> {token, device_name, approved_at}
devices:        dict = {}   # token -> {device_name, paired_at, last_seen, can_approve?, approved_by?}
actions:        dict = {}   # action_id -> action record (see /actions/request)
settings:       dict = {}   # SETTINGS_DEFAULTS keys -> values (settings.json)
state_lock = threading.Lock()
# Bumped (under state_lock) whenever a pairing request appears or is resolved,
# so /approvals long-polls wake at once (task #438).
pairing_seq = 0
pairing_changed = threading.Condition(state_lock)
APPROVALS_MAX_WAIT = 25             # seconds a /approvals long-poll may hold

ADMIN_SECRET: str = ""  # set in main()


# ---------------------------------------------------------------------------
# Admin secret management
# ---------------------------------------------------------------------------

def _load_or_create_admin_secret() -> str:
    """
    Read admin_secret.txt, or generate a new 64-char hex secret if the file
    doesn't exist or is empty. Also writes the secret to a plugin asset file
    so the Stash UI (via authenticated /plugin/MRStashDeviceAuth/assets/ path)
    can read it.
    """
    secret = ""
    if ADMIN_SECRET_FILE.exists():
        try:
            secret = ADMIN_SECRET_FILE.read_text().strip()
        except Exception as exc:
            log.warning("Could not read admin secret file: %s — regenerating.", exc)

    if not secret:
        secret = uuid.uuid4().hex + uuid.uuid4().hex  # 64 hex chars
        try:
            ADMIN_SECRET_FILE.write_text(secret)
            os.chmod(ADMIN_SECRET_FILE, 0o600)
            log.info("Generated new admin secret at %s", ADMIN_SECRET_FILE)
        except Exception as exc:
            log.error("Could not write admin secret: %s", exc)

    # Mirror the secret into the plugin assets dir so the Stash UI can fetch it.
    # This path is served by Stash itself, gated by the normal Stash session.
    try:
        ASSETS_DIR.mkdir(exist_ok=True)
        ADMIN_SECRET_ASSET.write_text(json.dumps({"secret": secret}))
        try:
            os.chmod(ADMIN_SECRET_ASSET, 0o600)
        except Exception:
            pass
    except Exception as exc:
        log.warning("Could not write admin secret asset: %s", exc)

    return secret


def require_admin(fn):
    """Decorator: require a valid X-Admin-Secret header."""
    @wraps(fn)
    def wrapper(*args, **kwargs):
        provided = request.headers.get("X-Admin-Secret", "")
        if not ADMIN_SECRET or not provided:
            return jsonify({"error": "admin auth required"}), 401
        if not hmac.compare_digest(provided, ADMIN_SECRET):
            return jsonify({"error": "admin auth required"}), 401
        return fn(*args, **kwargs)
    return wrapper


# ---------------------------------------------------------------------------
# Persistence
# ---------------------------------------------------------------------------

def _load_devices() -> dict:
    if PAIRING_FILE.exists():
        try:
            return json.loads(PAIRING_FILE.read_text())
        except Exception as exc:
            log.warning("Could not read pairing.json: %s — starting fresh.", exc)
    return {}


def _save_devices() -> None:
    PAIRING_FILE.write_text(json.dumps(devices, indent=2))


def _load_actions() -> dict:
    if not ACTIONS_FILE.exists():
        return {}
    try:
        data = json.loads(ACTIONS_FILE.read_text())
    except Exception as exc:
        log.warning("Could not read actions.json: %s — starting fresh.", exc)
        return {}
    # An action left "processing" means we died mid-approval. Put it back in
    # the queue so an admin can retry it rather than leaving it stuck.
    for a in data.values():
        if a.get("status") == "processing":
            a["status"] = "pending"
    return data


def _save_actions() -> None:
    """Caller must hold state_lock."""
    tmp = ACTIONS_FILE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(actions, indent=2))
    os.replace(tmp, ACTIONS_FILE)


def _load_settings() -> dict:
    out = dict(SETTINGS_DEFAULTS)
    if SETTINGS_FILE.exists():
        try:
            data = json.loads(SETTINGS_FILE.read_text())
            out.update({k: bool(v) for k, v in data.items() if k in SETTINGS_DEFAULTS})
        except Exception as exc:
            log.warning("Could not read settings.json: %s — using defaults.", exc)
    return out


def _save_settings() -> None:
    """Caller must hold state_lock."""
    tmp = SETTINGS_FILE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(settings, indent=2))
    os.replace(tmp, SETTINGS_FILE)


def _setting(key: str) -> bool:
    with state_lock:
        return bool(settings.get(key, SETTINGS_DEFAULTS[key]))


def _prune_actions() -> None:
    """Drop resolved actions past the history window. Caller holds state_lock."""
    cutoff = time.time() - ACTION_HISTORY_DAYS * 86400
    stale = [k for k, a in actions.items()
             if a["status"] not in ("pending", "processing")
             and (a.get("resolved_ts") or 0) < cutoff]
    for k in stale:
        del actions[k]


# ---------------------------------------------------------------------------
# Stash API key
# ---------------------------------------------------------------------------

def _read_stash_api_key():
    try:
        cfg = yaml.safe_load(STASH_CONFIG_PATH.read_text())
        return cfg.get("api_key") or None
    except FileNotFoundError:
        log.warning("Stash config not found at %s", STASH_CONFIG_PATH)
    except Exception as exc:
        log.warning("Could not read Stash config: %s", exc)
    return None


def _stash_headers() -> dict:
    h = {"Content-Type": "application/json"}
    key = _read_stash_api_key()
    if key:
        h["ApiKey"] = key
    return h


# ---------------------------------------------------------------------------
# Scene stream URL helpers
# ---------------------------------------------------------------------------

def _get_scene_streams(scene_id: str):
    query = """
    query FindScene($id: ID!) {
      findScene(id: $id) {
        id
        paths { stream }
        sceneStreams { url label mime_type }
        files { width height video_codec }
      }
    }
    """
    try:
        resp = requests.post(
            STASH_GRAPHQL_URL,
            json={"query": query, "variables": {"id": scene_id}},
            headers=_stash_headers(),
            timeout=10,
        )
        payload = resp.json()
        if "errors" in payload:
            log.warning("GraphQL errors in _get_scene_streams for scene %s: %s", scene_id, payload["errors"])

        data = payload.get("data")
        if not data or not data.get("findScene"):
            log.warning("findScene returned null for scene %s", scene_id)
            return None

        scene = data["findScene"]
        raw_stream = scene["paths"]["stream"]
        clean_stream = re.sub(r"[?&]apikey=[^&]*", "", raw_stream).rstrip("?&")

        return {
            "direct":          clean_stream,
            "direct_with_key": raw_stream,
            "streams":         scene.get("sceneStreams") or [],
            "files":           scene.get("files") or [],
        }
    except Exception as exc:
        log.warning("Could not resolve streams for scene %s: %s", scene_id, exc, exc_info=True)
        return None


def _get_scene_stream_url(scene_id: str):
    info = _get_scene_streams(scene_id)
    if not info:
        return None
    return info["direct"]


def _get_scene_preview_url(scene_id: str):
    """Resolve the MP4 preview URL for a scene via GraphQL."""
    query = """
    query FindScene($id: ID!) {
      findScene(id: $id) {
        id
        paths { preview }
      }
    }
    """
    try:
        resp = requests.post(
            STASH_GRAPHQL_URL,
            json={"query": query, "variables": {"id": scene_id}},
            headers=_stash_headers(),
            timeout=10,
        )
        payload = resp.json()
        if "errors" in payload:
            log.warning("GraphQL errors in _get_scene_preview_url for scene %s: %s",
                        scene_id, payload["errors"])
        data = payload.get("data")
        if not data or not data.get("findScene"):
            return None
        preview = data["findScene"]["paths"].get("preview")
        if not preview:
            return None
        # Strip any leaked apikey query param the way _get_scene_streams does
        return re.sub(r"[?&]apikey=[^&]*", "", preview).rstrip("?&")
    except Exception as exc:
        log.warning("Could not resolve preview for scene %s: %s", scene_id, exc, exc_info=True)
        return None


def _stash_gql(query: str, variables: dict, timeout: int = 30) -> dict:
    """POST to Stash GraphQL with the server API key. Raises on transport errors."""
    resp = requests.post(
        STASH_GRAPHQL_URL,
        json={"query": query, "variables": variables},
        headers=_stash_headers(),
        timeout=timeout,
    )
    if resp.status_code == 401:
        raise RuntimeError("Stash rejected the sidecar's API key")
    return resp.json()


def _fetch_scene_summary(scene_id: str):
    """
    Snapshot what an admin needs to judge a delete request. Captured at
    request time so the queue still makes sense if the scene changes later.
    Returns None if the scene doesn't exist.
    """
    query = """
    query FindScene($id: ID!) {
      findScene(id: $id) {
        id
        title
        studio { name }
        files { path basename size }
      }
    }
    """
    payload = _stash_gql(query, {"id": scene_id}, timeout=10)
    scene = (payload.get("data") or {}).get("findScene")
    return _scene_summary(scene) if scene else None


def _fetch_scene_summaries(scene_ids: list) -> dict:
    """_fetch_scene_summary for many scenes in one query: {id: summary}, without missing ones."""
    fields = "scenes { id title studio { name } files { path basename size } }"
    payload = _stash_gql(
        "query($ids: [ID!]) { findScenes(ids: $ids, filter: {per_page: -1}) { %s } }" % fields,
        {"ids": scene_ids})
    if payload.get("errors"):       # older Stash only has scene_ids: [Int!]
        payload = _stash_gql(
            "query($ids: [Int!]) { findScenes(scene_ids: $ids, filter: {per_page: -1}) { %s } }" % fields,
            {"ids": [int(i) for i in scene_ids]})
    err = _gql_errors(payload)
    if err:
        raise RuntimeError(err)
    scenes = ((payload.get("data") or {}).get("findScenes") or {}).get("scenes") or []
    return {str(s["id"]): _scene_summary(s) for s in scenes}


def _scene_summary(scene: dict) -> dict:
    files = scene.get("files") or []
    primary = files[0] if files else {}
    return {
        "scene_title": scene.get("title") or primary.get("basename") or f"Scene {scene['id']}",
        "studio":      (scene.get("studio") or {}).get("name"),
        "path":        primary.get("path"),
        "size":        sum(int(f.get("size") or 0) for f in files),
        "file_count":  len(files),
    }


def _destroy_scene(scene_id: str, delete_file: bool):
    """Returns (ok, error_message)."""
    mutation = """
    mutation Destroy($input: SceneDestroyInput!) {
      sceneDestroy(input: $input)
    }
    """
    try:
        payload = _stash_gql(mutation, {"input": {
            "id":               scene_id,
            "delete_file":      bool(delete_file),
            "delete_generated": True,
        }})
    except Exception as exc:
        return False, str(exc)
    if payload.get("errors"):
        return False, "; ".join(e.get("message", "?") for e in payload["errors"])
    if not (payload.get("data") or {}).get("sceneDestroy"):
        return False, "Stash returned false for sceneDestroy"
    return True, None


def _gql_errors(payload: dict):
    errs = payload.get("errors")
    return "; ".join(e.get("message", "?") for e in errs) if errs else None


def _fetch_scene_for_action(scene_id: str):
    """Files and mergeable metadata, read at approval time (fresh, not the queued snapshot)."""
    query = """
    query FindScene($id: ID!) {
      findScene(id: $id) {
        id
        title
        rating100
        tags { id }
        performers { id }
        files { id path basename }
      }
    }
    """
    payload = _stash_gql(query, {"id": scene_id}, timeout=15)
    err = _gql_errors(payload)
    if err:
        raise RuntimeError(err)
    return (payload.get("data") or {}).get("findScene")


def _delete_would_overflow(basename: str) -> bool:
    return len(basename.encode("utf-8")) + len(DELETE_SUFFIX.encode("utf-8")) > MAX_NAME_BYTES


def _shorten_basename(name: str) -> str:
    """
    Shorten a basename so "<name>.delete" fits in MAX_NAME_BYTES, keeping the
    extension and adding a short random tag to avoid collisions. Port of
    DuplicateRules.ShortenBasename in the headset app.
    """
    budget = MAX_NAME_BYTES - len(DELETE_SUFFIX.encode("utf-8"))
    dot = name.rfind(".")
    ext, stem = (name[dot:], name[:dot]) if dot > 0 else ("", name)
    room = budget - len(ext.encode("utf-8")) - 5          # "_xxxx"
    if len(stem.encode("utf-8")) <= room:
        return name
    out, used = [], 0
    for ch in stem:                                       # whole code points only
        n = len(ch.encode("utf-8"))
        if used + n > room:
            break
        out.append(ch)
        used += n
    return f"{''.join(out)}_{uuid.uuid4().hex[:4]}{ext}"


def _shorten_long_filenames(scene: dict):
    """
    Rename any file whose name would overflow when Stash appends ".delete".
    Returns an error message or None.
    """
    mutation = """
    mutation Move($input: MoveFilesInput!) { moveFiles(input: $input) }
    """
    for f in scene.get("files") or []:
        basename, path = f.get("basename") or "", f.get("path") or ""
        if not _delete_would_overflow(basename):
            continue
        short  = _shorten_basename(basename)
        folder = path[: len(path) - len(basename)].rstrip("/\\") if path.endswith(basename) \
                 else os.path.dirname(path)
        log.info("Name too long for soft-delete; renaming '%s' → '%s'", basename, short)
        try:
            payload = _stash_gql(mutation, {"input": {
                "ids": [f["id"]], "destination_folder": folder, "destination_basename": short,
            }})
        except Exception as exc:
            return f"Renaming long filename failed: {exc}"
        err = _gql_errors(payload)
        if err:
            return f"Renaming long filename failed: {err}"
    return None


def _merge_metadata(keeper_id: str, loser: dict):
    """Union the loser's tags/performers into the keeper; take its rating if the keeper has none."""
    keeper = _fetch_scene_for_action(keeper_id)
    if not keeper:
        return f"Keeper scene {keeper_id} no longer exists"

    def union(a, b):
        ids = [x["id"] for x in (a or [])]
        return ids + [x["id"] for x in (b or []) if x["id"] not in ids]

    update = {
        "id":            keeper_id,
        "tag_ids":       union(keeper.get("tags"), loser.get("tags")),
        "performer_ids": union(keeper.get("performers"), loser.get("performers")),
    }
    if keeper.get("rating100") is None and loser.get("rating100") is not None:
        update["rating100"] = loser["rating100"]

    mutation = """
    mutation Update($input: SceneUpdateInput!) { sceneUpdate(input: $input) { id } }
    """
    try:
        return _gql_errors(_stash_gql(mutation, {"input": update}))
    except Exception as exc:
        return str(exc)


def _execute_delete_action(scene_id: str, delete_file: bool, merge_into):
    """
    Run an approved delete_scene action. Order matches the headset's direct mode:
    shorten long filenames → destroy → merge into keeper, so a failed delete never
    leaves the keeper half-merged. Returns (status, error, warning).
    """
    try:
        scene = _fetch_scene_for_action(scene_id)
    except Exception as exc:
        return "failed", f"Could not read scene: {exc}", None
    if not scene:
        return "failed", f"Scene {scene_id} no longer exists", None

    if delete_file:
        err = _shorten_long_filenames(scene)
        if err:
            return "failed", err, None

    ok, err = _destroy_scene(scene_id, delete_file)
    if not ok:
        if err and "too long" in err.lower():
            err += (" (the folder path may be over the limit, or the share has a "
                    "stricter name cap than 255 bytes)")
        return "failed", err, None

    if merge_into:
        merr = _merge_metadata(merge_into, scene)
        if merr:
            return "approved", None, f"Deleted, but merging into scene {merge_into} failed: {merr}"
    return "approved", None, None


class TagAliasConflict(RuntimeError):
    """The tag name is already an alias of another Stash tag, so Stash won't create it."""
    def __init__(self, name: str, other: str):
        self.name, self.other = name, other
        super().__init__(f'"{name}" is an alias of the Stash tag "{other}". Remove that alias in Stash '
                         f'(Tags > {other} > Edit) and try again.')


def _squash(s):
    return re.sub(r"[\s_-]", "", s or "").lower()


def _display_mode_of_aliases(tag: dict):
    """
    The VR format a tag stands for through its aliases ("180" with alias "VR180"),
    as the headset reads it (SceneDisplayTags.AliasMode): exactly one format among
    the aliases, the tag's own name not a format, and never a generic "VR" /
    "Virtual Reality" tag. Returns the DISPLAY_MODE_TAGS name, or None.
    """
    formats = {_squash(n): n for n in DISPLAY_MODE_TAGS}
    name = _squash(tag.get("name"))
    if name in formats or name in ("vr", "virtualreality"):
        return None
    found = {formats[_squash(a)] for a in tag.get("aliases") or [] if _squash(a) in formats}
    return next(iter(found)) if len(found) == 1 else None


def _ensure_tag(name: str):
    """Find a tag by exact name (case-insensitive) or create it. Returns its id."""
    return _ensure_tag_entry(name)["id"]


def _ensure_tag_entry(name: str, reuse_alias_owner=None):
    """
    Find a tag by exact name (case-insensitive) or create it. Returns {"id", "name"},
    the name being the tag's own. reuse_alias_owner(tag) -> bool lets a caller accept
    the tag that has `name` as an alias even though its name is different.
    """
    find = """
    query FindTags($filter: FindFilterType, $tf: TagFilterType) {
      findTags(filter: $filter, tag_filter: $tf) { tags { id name aliases } }
    }
    """
    payload = _stash_gql(find, {
        "filter": {"per_page": -1},
        "tf": {"name": {"value": name, "modifier": "EQUALS"}},
    }, timeout=10)
    err = _gql_errors(payload)
    if err:
        raise RuntimeError(err)
    for t in ((payload.get("data") or {}).get("findTags") or {}).get("tags") or []:
        if (t.get("name") or "").lower() == name.lower():
            return {"id": t["id"], "name": t.get("name") or name}

    # Stash refuses a new tag whose name is another tag's alias ("name 'X' is used as
    # alias for 'Y'"). If that tag is the same name spelled differently ("VR 180" for
    # "VR180"), use it. Otherwise say which tag, so the admin knows what to change: a
    # broader tag (e.g. "Virtual Reality") isn't reused, as it would mean something else.
    payload = _stash_gql(find, {
        "filter": {"per_page": -1},
        "tf": {"aliases": {"value": name, "modifier": "EQUALS"}},
    }, timeout=10)
    if not _gql_errors(payload):
        owners = ((payload.get("data") or {}).get("findTags") or {}).get("tags") or []
        for t in owners:
            if _squash(t.get("name")) == _squash(name) or (reuse_alias_owner and reuse_alias_owner(t)):
                return {"id": t["id"], "name": t.get("name") or name}
        for t in owners:
            raise TagAliasConflict(name, t.get("name") or t.get("id"))

    create = """
    mutation TagCreate($input: TagCreateInput!) { tagCreate(input: $input) { id } }
    """
    payload = _stash_gql(create, {"input": {"name": name}}, timeout=10)
    err = _gql_errors(payload)
    if err:
        raise RuntimeError(err)
    return {"id": payload["data"]["tagCreate"]["id"], "name": name}


# ---------------------------------------------------------------------------
# Scene metadata edits (update_scene actions)
# ---------------------------------------------------------------------------
#
# The device sends one whole edit; only the fields it includes change.
#   title, details, code: string ("" clears)      date: "YYYY-MM-DD" or ""
#   studio:     {"id": "12", "name": "…"} | {"name": "New Studio"} | null (clear)
#   performers, groups, tags: the full new list, each {"id", "name"} or {"name"} (new)
# Names without an id are found by exact name (case-insensitive) or created when
# the admin approves; nothing is created before that.

EDIT_TEXT_FIELDS = {"title": 500, "details": 20000, "code": 200, "date": 10}
EDIT_LIST_FIELDS = {"performers": "performer", "groups": "group", "tags": "tag"}
EDIT_NAME_MAX    = 200
EDIT_LIST_MAX    = 200
_DATE_RE         = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _parse_ref(v, what: str):
    """{"id","name"} | {"name"} → normalized dict, or raises ValueError."""
    if not isinstance(v, dict):
        raise ValueError(f"{what} entries must be objects")
    ref_id = str(v.get("id") or "").strip()
    name   = str(v.get("name") or "").strip()[:EDIT_NAME_MAX]
    if ref_id and not ref_id.isdigit():
        raise ValueError(f"{what} id must be numeric")
    if not ref_id and not name:
        raise ValueError(f"{what} entries need an id or a name")
    return {"id": ref_id, "name": name} if ref_id else {"name": name}


def _parse_edit(raw):
    """Validate a device edit. Returns (edit, error)."""
    if not isinstance(raw, dict):
        return None, "edit must be an object"
    edit = {}
    try:
        for f, max_len in EDIT_TEXT_FIELDS.items():
            if f not in raw:
                continue
            v = raw[f]
            if v is None:
                v = ""
            if not isinstance(v, str):
                raise ValueError(f"{f} must be a string")
            v = v.strip()
            if len(v) > max_len:
                raise ValueError(f"{f} is too long")
            if f == "date" and v and not _DATE_RE.match(v):
                raise ValueError("date must be YYYY-MM-DD")
            edit[f] = v
        if "studio" in raw:
            edit["studio"] = None if raw["studio"] is None else _parse_ref(raw["studio"], "studio")
        for f in EDIT_LIST_FIELDS:
            if f not in raw:
                continue
            items = raw[f]
            if not isinstance(items, list) or len(items) > EDIT_LIST_MAX:
                raise ValueError(f"{f} must be a list (at most {EDIT_LIST_MAX})")
            refs, seen = [], set()
            for item in items:
                r = _parse_ref(item, f)
                key = r.get("id") or "n:" + r["name"].lower()
                if key not in seen:
                    seen.add(key)
                    refs.append(r)
            edit[f] = refs
    except ValueError as exc:
        return None, str(exc)
    if not edit:
        return None, "edit has no fields"
    return edit, None


def _fetch_scene_metadata(scene_id: str):
    query = """
    query FindScene($id: ID!) {
      findScene(id: $id) {
        id title details date code
        studio { id name }
        performers { id name }
        groups { group { id name } }
        tags { id name }
        files { basename }
      }
    }
    """
    payload = _stash_gql(query, {"id": scene_id}, timeout=15)
    err = _gql_errors(payload)
    if err:
        raise RuntimeError(err)
    return (payload.get("data") or {}).get("findScene")


def _ref_label(r) -> str:
    if r is None:
        return "(none)"
    return r["name"] + ("" if r.get("id") else " (new)") if r.get("name") else f"#{r.get('id')}"


def _describe_edit(edit: dict, current: dict) -> list:
    """Human-readable "field: before → after" lines for the admin and the device."""
    lines = []
    for f in EDIT_TEXT_FIELDS:
        if f not in edit:
            continue
        before, after = (current.get(f) or ""), edit[f]
        if before == after:
            continue
        short = lambda t: (t[:80] + "…") if len(t) > 80 else (t or "(empty)")
        lines.append(f"{f.capitalize()}: {short(before)} → {short(after)}")
    if "studio" in edit:
        before, after = (current.get("studio") or {}), edit["studio"]
        same = (after is None and not before) or \
               (after is not None and after.get("id") and after["id"] == before.get("id"))
        if not same:
            lines.append(f"Studio: {before.get('name') or '(none)'} → {_ref_label(after)}")
    for f in EDIT_LIST_FIELDS:
        if f not in edit:
            continue
        cur = current.get(f) or []
        if f == "groups":
            cur = [g.get("group") or {} for g in cur]
        cur_ids = {c.get("id") for c in cur}
        new_ids = {r.get("id") for r in edit[f] if r.get("id")}
        added   = [_ref_label(r) for r in edit[f] if not r.get("id") or r["id"] not in cur_ids]
        removed = [c.get("name") or f"#{c.get('id')}" for c in cur if c.get("id") not in new_ids]
        if added:
            lines.append(f"{f.capitalize()} +: {', '.join(added)}")
        if removed:
            lines.append(f"{f.capitalize()} −: {', '.join(removed)}")
    return lines


_ENTITY_GQL = {
    # kind: (find query field, filter arg type, filter arg name, result list key, create mutation)
    "studio":    ("findStudios",    "StudioFilterType",    "studio_filter",    "studios",    "studioCreate",    "StudioCreateInput"),
    "performer": ("findPerformers", "PerformerFilterType", "performer_filter", "performers", "performerCreate", "PerformerCreateInput"),
    "group":     ("findGroups",     "GroupFilterType",     "group_filter",     "groups",     "groupCreate",     "GroupCreateInput"),
    "tag":       ("findTags",       "TagFilterType",       "tag_filter",       "tags",       "tagCreate",       "TagCreateInput"),
}


def _ensure_entity(kind: str, name: str):
    """Find a studio/performer/group/tag by exact name (case-insensitive) or create it. Returns (id, created)."""
    find_f, ftype, farg, key, create_f, ctype = _ENTITY_GQL[kind]
    find = f"""
    query Find($filter: FindFilterType, $ef: {ftype}) {{
      {find_f}(filter: $filter, {farg}: $ef) {{ {key} {{ id name }} }}
    }}
    """
    payload = _stash_gql(find, {"filter": {"per_page": -1},
                                "ef": {"name": {"value": name, "modifier": "EQUALS"}}}, timeout=15)
    err = _gql_errors(payload)
    if err:
        raise RuntimeError(err)
    for e in ((payload.get("data") or {}).get(find_f) or {}).get(key) or []:
        if (e.get("name") or "").lower() == name.lower():
            return e["id"], False
    create = f"""
    mutation Create($input: {ctype}!) {{ {create_f}(input: $input) {{ id }} }}
    """
    payload = _stash_gql(create, {"input": {"name": name}}, timeout=15)
    err = _gql_errors(payload)
    if err:
        raise RuntimeError(f"Creating {kind} '{name}' failed: {err}")
    return payload["data"][create_f]["id"], True


def _execute_update_action(scene_id: str, edit: dict):
    """Run an approved update_scene action. Returns (status, error, warning)."""
    try:
        if not _fetch_scene_for_action(scene_id):
            return "failed", f"Scene {scene_id} no longer exists", None
    except Exception as exc:
        return "failed", f"Could not read scene: {exc}", None

    created = []

    def resolve(kind, ref):
        if ref.get("id"):
            return ref["id"]
        eid, was_created = _ensure_entity(kind, ref["name"])
        if was_created:
            created.append(f"{kind} '{ref['name']}'")
        return eid

    update = {"id": scene_id}
    try:
        for f in EDIT_TEXT_FIELDS:
            if f in edit:
                update[f] = edit[f] if (edit[f] or f != "date") else None
        if "studio" in edit:
            update["studio_id"] = None if edit["studio"] is None else resolve("studio", edit["studio"])
        if "performers" in edit:
            update["performer_ids"] = [resolve("performer", r) for r in edit["performers"]]
        if "tags" in edit:
            update["tag_ids"] = [resolve("tag", r) for r in edit["tags"]]
        if "groups" in edit:
            update["groups"] = [{"group_id": resolve("group", r)} for r in edit["groups"]]
    except Exception as exc:
        warn = f"Created before the failure: {', '.join(created)}" if created else None
        return "failed", str(exc), warn

    mutation = """
    mutation Update($input: SceneUpdateInput!) { sceneUpdate(input: $input) { id } }
    """
    try:
        err = _gql_errors(_stash_gql(mutation, {"input": update}))
    except Exception as exc:
        err = str(exc)
    if err:
        return "failed", err, (f"Created: {', '.join(created)}" if created else None)
    return "approved", None, (f"Created {', '.join(created)}" if created else None)


# ---------------------------------------------------------------------------
# GraphQL mutation filter (device proxy)
# ---------------------------------------------------------------------------

_GQL_STRIP_RE = re.compile(r'"""[\s\S]*?"""|"(?:\\.|[^"\\\n])*"|#[^\n]*')
_GQL_TOKEN_RE = re.compile(r'\.\.\.|[A-Za-z_]\w*|[{}():@$]')


def _mutation_root_fields(query: str):
    """
    Return the top-level field names of every `mutation` operation in a
    GraphQL document. Deliberately fails closed: a fragment spread or inline
    fragment at the mutation root yields the sentinel "..." so the caller
    rejects it (we don't resolve fragments here).

    This is a lightweight scanner, not a full parser — it only needs to
    answer "which root mutation fields would run", which in GraphQL are
    always literal names (no string escapes, no computed names).
    """
    q = _GQL_STRIP_RE.sub('""', query or "")
    tokens = [m.group(0) for m in _GQL_TOKEN_RE.finditer(q)]
    fields = []
    depth = paren = 0
    in_mutation = False
    root_depth = None
    i = 0
    while i < len(tokens):
        t = tokens[i]
        if t == "(":
            paren += 1
        elif t == ")":
            paren -= 1
        elif paren == 0 and t == "{":
            depth += 1
            if in_mutation and root_depth is None:
                root_depth = depth
        elif paren == 0 and t == "}":
            if in_mutation and depth == root_depth:
                in_mutation, root_depth = False, None
            depth -= 1
        elif depth == 0 and paren == 0 and t == "mutation":
            in_mutation = True
        elif in_mutation and depth == root_depth and paren == 0:
            if t == "...":
                fields.append("...")
            elif t in ("@", "$", ":"):
                pass
            elif tokens[i - 1] in ("@", "..."):
                pass                                  # directive / fragment name
            elif i + 1 < len(tokens) and tokens[i + 1] == ":":
                pass                                  # alias — real name follows
            else:
                fields.append(t)
        i += 1
    return fields


# Fields that make Stash run a scraper or query a stash-box, i.e. contact
# outside sites on the device's behalf (scrapeSingleScene, scrapeSceneURL, …).
# listScrapers only reads Stash's own list and isn't matched.
_SCRAPE_FIELD_RE = re.compile(r'^scrape[A-Z]')
_PLUGIN_ID = "MRStashDeviceAuth"
_settings_cache = {"at": 0.0, "value": {}}


def _plugin_settings() -> dict:
    """This plugin's settings from Stash, cached 30 s so a change applies without a restart."""
    now = time.monotonic()
    if now - _settings_cache["at"] < 30:
        return _settings_cache["value"]
    value = _settings_cache["value"]
    try:
        data = _stash_gql("query { configuration { plugins } }", {}, timeout=10)
        value = (((data.get("data") or {}).get("configuration") or {}).get("plugins") or {}).get(_PLUGIN_ID) or {}
    except Exception as exc:
        log.warning("Could not read plugin settings: %s", exc)
    _settings_cache.update(at=now, value=value)
    return value


def _scrape_fields(raw_body: bytes):
    """Names of scraper/stash-box fields anywhere in the request (fragments included)."""
    try:
        body = json.loads(raw_body or b"{}")
    except Exception:
        return []
    ops = body if isinstance(body, list) else [body]
    found = []
    for op in ops:
        if isinstance(op, dict):
            q = _GQL_STRIP_RE.sub('""', str(op.get("query", "")))
            found += [t for t in _GQL_TOKEN_RE.findall(q) if _SCRAPE_FIELD_RE.match(t)]
    return found


def _disallowed_mutations(raw_body: bytes):
    """Names of root mutation fields in the request that aren't allowlisted."""
    try:
        body = json.loads(raw_body or b"{}")
    except Exception:
        return ["<unparseable body>"]
    ops = body if isinstance(body, list) else [body]   # batched requests
    allowed = DEVICE_MUTATION_ALLOWLIST | (PLUGIN_TOOL_MUTATIONS if _setting("plugin_tools") else set())
    bad = []
    for op in ops:
        if not isinstance(op, dict):
            bad.append("<invalid op>")
            continue
        for f in _mutation_root_fields(str(op.get("query", ""))):
            if f not in allowed:
                bad.append(f)
    return bad

# ---------------------------------------------------------------------------
# Token validation
# ---------------------------------------------------------------------------

def _validate_token(token_id: str) -> bool:
    with state_lock:
        if token_id not in devices:
            return False
        devices[token_id]["last_seen"] = datetime.now(timezone.utc).isoformat()
        _save_devices()
    return True


def _extract_token() -> str:
    auth = request.headers.get("Authorization", "")
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    xdt = request.headers.get("X-Device-Token", "").strip()
    if xdt:
        return xdt
    return request.args.get("token", "").strip()


# ---------------------------------------------------------------------------
# Log tail helper
# ---------------------------------------------------------------------------

def _tail_log(n: int):
    n = min(max(1, n), LOG_MAX_LINES)
    if not LOG_FILE.exists():
        return ["(log file not found)"]
    try:
        buf: deque = deque(maxlen=n)
        with LOG_FILE.open("r", errors="replace") as fh:
            for line in fh:
                buf.append(line.rstrip("\n"))
        return list(buf)
    except Exception as exc:
        log.warning("Could not read log file: %s", exc)
        return [f"(error reading log: {exc})"]


# ---------------------------------------------------------------------------
# State helpers
# ---------------------------------------------------------------------------

def _purge_expired_codes() -> None:
    now = time.time()
    for c in [c for c, info in pending_codes.items() if info["expires_at"] < now]:
        del pending_codes[c]


def _purge_approved_codes() -> None:
    now = time.time()
    for c in [c for c, info in approved_codes.items()
              if now - info["approved_at"] > APPROVED_TTL_SECONDS]:
        del approved_codes[c]


def _get_code_from_request() -> str:
    """Accept code from either JSON body or form body."""
    if request.is_json:
        body = request.get_json(silent=True) or {}
        return str(body.get("code", "")).strip()
    return (request.form.get("code") or "").strip()


# ---------------------------------------------------------------------------
# Flask app
# ---------------------------------------------------------------------------
app = Flask(__name__)

# Requests in progress, so an update restart can wait for a quiet moment
# instead of cutting off a video stream. teardown_request runs when a
# streamed response has finished, not when it starts.
_inflight = 0
_inflight_lock = threading.Lock()


@app.before_request
def _count_request_start():
    global _inflight
    with _inflight_lock:
        _inflight += 1


@app.teardown_request
def _count_request_end(_exc):
    global _inflight
    with _inflight_lock:
        _inflight = max(0, _inflight - 1)


@app.after_request
def add_cors(response):
    response.headers["Access-Control-Allow-Origin"] = "*"
    response.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
    response.headers["Access-Control-Allow-Headers"] = (
        "Content-Type, Authorization, X-Device-Token, X-Admin-Secret"
    )
    return response


@app.route("/", methods=["OPTIONS"])
@app.route("/<path:path>", methods=["OPTIONS"])
def options_handler(path=""):
    return "", 204


# ── Public / info ─────────────────────────────────────────────────────────────

@app.get("/health")
def health():
    key = _read_stash_api_key()
    return jsonify({"status": "ok", "pid": os.getpid(), "stash_key_set": bool(key),
                    "version": PLUGIN_VERSION, "code": CODE_HASH})


_STUB_HTML = """<!doctype html>
<html lang="en"><head>
<meta charset="utf-8">
<title>MRStashDeviceAuth</title>
<style>
body{font-family:system-ui,-apple-system,sans-serif;background:#0e0e12;color:#d4d4d8;
     padding:2rem;max-width:40rem;margin:auto;line-height:1.6}
h1{color:#fff;font-size:1.4rem;margin-bottom:.5rem}
p{color:#a1a1aa}
code{background:#18181f;padding:.15rem .4rem;border-radius:4px;font-size:.85em}
</style></head><body>
<h1>MRStashDeviceAuth Sidecar</h1>
<p>This service is managed from inside Stash. Open Stash in your browser,
sign in, and click the <strong>device auth</strong> icon in the top navigation bar
to manage pairing requests and paired devices.</p>
<p>Device streaming endpoints (<code>/stream</code>, <code>/graphql</code>) remain
available to headsets with a valid device token.</p>
</body></html>"""


@app.get("/")
def root():
    return _STUB_HTML, 200, {"Content-Type": "text/html; charset=utf-8"}


# ── Admin: logs ───────────────────────────────────────────────────────────────

@app.get("/logs")
@require_admin
def get_logs():
    try:
        n = int(request.args.get("n", 150))
    except (TypeError, ValueError):
        n = 150
    lines = _tail_log(n)
    return jsonify({"lines": lines, "total": len(lines)})


# ── Pairing (open: /pair and /pair/status) ───────────────────────────────────

@app.post("/pair")
def pair():
    body = request.get_json(silent=True) or {}
    device_name = str(body.get("device_name", "Unknown Device")).strip()[:64]
    code = f"{random.randint(0, 999999):06d}"
    expires_at = time.time() + CODE_TTL_SECONDS

    with state_lock:
        _purge_expired_codes()
        pending_codes[code] = {
            "device_name":  device_name,
            "expires_at":   expires_at,
            "requested_at": _now_iso(),
            "ip":           request.remote_addr or "",
            "user_agent":   (request.headers.get("User-Agent") or "")[:200],
        }
        _pairing_changed()

    log.info("Pairing code %s issued for device '%s'", code, device_name)
    return jsonify({"code": code, "expires_in": CODE_TTL_SECONDS})


@app.get("/pair/status")
def pair_status():
    code = request.args.get("code", "").strip()
    if not code:
        return jsonify({"error": "code query param required"}), 400

    with state_lock:
        _purge_expired_codes()
        _purge_approved_codes()

        if code in approved_codes:
            entry = approved_codes[code]
            if entry.get("denied"):
                return jsonify({"status": "denied"})
            return jsonify({"status": "approved", "token": entry["token"]})

        if code in pending_codes:
            return jsonify({"status": "pending"})

    return jsonify({"status": "expired"})


# ── Admin: pairing approval ──────────────────────────────────────────────────

def _pairing_changed() -> None:
    """Wake /approvals long-polls. Caller holds state_lock."""
    global pairing_seq
    pairing_seq += 1
    pairing_changed.notify_all()


def _approve_code(code: str, approved_by=None):
    """Approve a pending code: issue the device token. Returns the device name,
    or None for an unknown/expired code. approved_by names the paired device that
    approved it (None = an admin in Stash)."""
    token = str(uuid.uuid4())
    with state_lock:
        _purge_expired_codes()
        entry = pending_codes.pop(code, None)
        if entry is None:
            return None
        record = {
            "device_name": entry["device_name"],
            "paired_at":   datetime.now(timezone.utc).isoformat(),
            "last_seen":   None,
        }
        if approved_by:
            record["approved_by"] = approved_by
        approved_codes[code] = {
            "token":       token,
            "device_name": entry["device_name"],
            "approved_at": time.time(),
        }
        devices[token] = record
        _save_devices()
        _pairing_changed()
    log.info("Device '%s' approved%s — token %s…", entry["device_name"],
             f" by '{approved_by}'" if approved_by else "", token[:8])
    return entry["device_name"], token


def _deny_code(code: str) -> bool:
    """Deny a code (the headset's /pair/status answers denied). Returns whether it was pending."""
    with state_lock:
        was_pending = pending_codes.pop(code, None) is not None
        approved_codes[code] = {
            "token":       None,
            "device_name": "",
            "approved_at": time.time(),
            "denied":      True,
        }
        _pairing_changed()
    return was_pending


def _pending_list() -> list:
    """Pending pairing requests, soonest to expire last. Caller holds state_lock."""
    _purge_expired_codes()
    now = time.time()
    return [
        {
            "code":         code,
            "device_name":  info["device_name"],
            "expires_in":   max(0, int(info["expires_at"] - now)),
            "requested_at": info.get("requested_at"),
            "ip":           info.get("ip", ""),
            "user_agent":   info.get("user_agent", ""),
        }
        for code, info in sorted(pending_codes.items(), key=lambda kv: -kv[1]["expires_at"])
    ]


@app.post("/pair/approve")
@require_admin
def approve():
    code = _get_code_from_request()
    result = _approve_code(code)
    if result is None:
        return jsonify({"error": "Invalid or expired code"}), 400
    name, token = result
    return jsonify({
        "status":      "approved",
        "device_name": name,
        "token_hint":  token[:8],
    })


@app.post("/pair/deny")
@require_admin
def deny():
    code = _get_code_from_request()
    _deny_code(code)
    log.info("Pairing code %s denied", code)
    return jsonify({"status": "denied"})


# ── Pairing approval from a paired app (device-token gated, task #438) ───────
#
# A paired device whose "Can approve pairings" switch is on in Stash (the
# can_approve flag, off by default and only an admin can set it) may list
# pending pairing requests and approve or deny them, as the iPhone app does
# from its notification. Without the flag it only learns that it isn't allowed.

def _approver():
    """(token, name, allowed, None) for a valid device token, else (None, None, False, 401 response)."""
    token_id, name = _device_or_401()
    if token_id is None:
        return None, None, False, name
    with state_lock:
        allowed = bool(devices.get(token_id, {}).get("can_approve"))
    return token_id, name, allowed, None


def _approvals_off():
    return jsonify({"error": "This device may not approve pairing requests. Turn on \"Can approve pairings\" "
                             "for it in Stash: Device Auth → Devices.", "allowed": False}), 403


@app.get("/approvals")
def approvals_list():
    """?since=<seq>&wait=<s>: with since equal to the current seq, wait up to
    APPROVALS_MAX_WAIT seconds for a request to appear or be resolved first."""
    token_id, name, allowed, err = _approver()
    if err:
        return err
    if not allowed:
        with state_lock:
            return jsonify({"allowed": False, "device_name": name, "seq": pairing_seq, "pending": []})
    try:
        wait = min(max(0.0, float(request.args.get("wait", 0))), APPROVALS_MAX_WAIT)
    except (TypeError, ValueError):
        wait = 0.0
    since = request.args.get("since")
    with state_lock:
        if since is not None and wait > 0:
            deadline = time.time() + wait
            while str(pairing_seq) == since:
                left = deadline - time.time()
                if left <= 0:
                    break
                pairing_changed.wait(timeout=left)
            # The flag may have been switched off, or the device revoked, while waiting.
            dev = devices.get(token_id)
            if dev is None:
                return jsonify({"error": "Invalid or missing device token."}), 401
            if not dev.get("can_approve"):
                return jsonify({"allowed": False, "device_name": name, "seq": pairing_seq, "pending": []})
        return jsonify({"allowed": True, "device_name": name, "seq": pairing_seq, "pending": _pending_list()})


@app.post("/approvals/approve")
def approvals_approve():
    token_id, name, allowed, err = _approver()
    if err:
        return err
    if not allowed:
        return _approvals_off()
    code = _get_code_from_request()
    result = _approve_code(code, approved_by=name)
    if result is None:
        return jsonify({"error": "That pairing request has expired or was already handled."}), 404
    return jsonify({"status": "approved", "device_name": result[0]})


@app.post("/approvals/deny")
def approvals_deny():
    token_id, name, allowed, err = _approver()
    if err:
        return err
    if not allowed:
        return _approvals_off()
    code = _get_code_from_request()
    if not _deny_code(code):
        return jsonify({"error": "That pairing request has expired or was already handled."}), 404
    log.info("Pairing code %s denied by '%s'", code, name)
    return jsonify({"status": "denied"})


# ── Auth validate (device-token gated) ───────────────────────────────────────

@app.route("/auth/validate", methods=["GET", "POST"])
def auth_validate():
    token_id = _extract_token()
    if not _validate_token(token_id):
        return jsonify({"status": "invalid"}), 401

    api_key = _read_stash_api_key()
    external_host = request.host.split(":")[0]
    stash_url = f"http://{external_host}:9999"

    return jsonify({
        "status":    "valid",
        "stash_url": stash_url,
        "api_key":   api_key or "",
    })


# ── Admin: device management ─────────────────────────────────────────────────

@app.get("/devices")
@require_admin
def list_devices():
    with state_lock:
        result = [
            {
                "device_name": v["device_name"],
                "paired_at":   v["paired_at"],
                "last_seen":   v["last_seen"],
                "token_hint":  k[:8] + "…",
                "token_id":    k,
                "can_approve": bool(v.get("can_approve")),
                "approved_by": v.get("approved_by"),
            }
            for k, v in devices.items()
        ]
    return jsonify(result)


@app.post("/devices/approver")
@require_admin
def set_device_approver():
    """{token_id, can_approve}: let a paired device approve pairing requests (task #438)."""
    body = request.get_json(silent=True) or {}
    token_id = body.get("token_id", "")
    allowed = body.get("can_approve")
    if not isinstance(allowed, bool):
        return jsonify({"error": "can_approve must be true or false"}), 400
    with state_lock:
        if token_id not in devices:
            return jsonify({"error": "Unknown device"}), 404
        if allowed:
            devices[token_id]["can_approve"] = True
        else:
            devices[token_id].pop("can_approve", None)
        _save_devices()
        name = devices[token_id]["device_name"]
        _pairing_changed()   # a waiting /approvals poll answers with the new state
    log.info("Device '%s' %s approve pairing requests", name, "may" if allowed else "may no longer")
    return jsonify({"status": "ok", "can_approve": allowed})


@app.get("/pending")
@require_admin
def list_pending():
    with state_lock:
        return jsonify(_pending_list())


@app.post("/revoke")
@require_admin
def revoke():
    body = request.get_json(silent=True) or {}
    token_id = body.get("token_id", "")
    with state_lock:
        if token_id not in devices:
            return jsonify({"error": "Unknown device"}), 404
        name = devices.pop(token_id)["device_name"]
        _save_devices()
        _pairing_changed()   # a revoked device's waiting /approvals poll answers 401
    log.info("Device '%s' revoked.", name)
    return jsonify({"status": "revoked", "device_name": name})


# ── Pending actions: device side (device-token gated) ────────────────────────
#
# Action record:
#   id, type ("delete_scene"), scene_id, scene_title, studio, path, size,
#   file_count, status ("pending"|"processing"|"approved"|"denied"|
#   "cancelled"|"failed"), requested_at, requested_ts, resolved_at,
#   resolved_ts, delete_file, error, warning,
#   requested_delete_file (device intent: True/False, or None = admin decides),
#   merge_into, merge_into_title (keeper that absorbs tags/performers on approval),
#   requesters: [{token_id, device_name, reason, requested_at}]
#
# Several devices can request the same scene; that folds into one action
# with multiple requesters rather than duplicating queue entries.

def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _action_for_device(a: dict, token_id: str) -> dict:
    """Device-facing view: no other devices' tokens, no server paths."""
    mine = next((r for r in a["requesters"] if r["token_id"] == token_id), None)
    return {
        "id":           a["id"],
        "type":         a["type"],
        "scene_id":     a["scene_id"],
        "scene_title":  a["scene_title"],
        "status":       a["status"],
        "requested_at": (mine or {}).get("requested_at") or a["requested_at"],
        "resolved_at":  a.get("resolved_at") or "",
        "error":        a.get("error") or "",
        "warning":      a.get("warning") or "",
        # Plain bool/str, never null: Unity's JsonUtility can't read nulls into these.
        "delete_file":  bool(a.get("delete_file") if a.get("delete_file") is not None
                             else a.get("requested_delete_file")),
        "merge_into":   a.get("merge_into") or "",
        # update_scene: the change lines (one per line) and the edit itself, as JSON text
        # so the headset can re-show what it asked for.
        "changes":      "\n".join(a.get("changes") or []),
        "edit_json":    json.dumps(a["edit"]) if a.get("edit") else "",
        "auto_approved": bool(a.get("auto_approved")),
        # Delete requests with an undo window: when it ends ("" = none). Until then the
        # request stays pending, even with auto-approve on.
        "undo_until":   a.get("undo_until") or "",
    }


def _in_undo_window(a: dict, now=None) -> bool:
    """A pending request still inside the undo window its device asked for."""
    until = a.get("undo_until_ts")
    return bool(until) and (now if now is not None else time.time()) < until


def _run_after_undo_window(action_id: str) -> None:
    """
    Timer target: the undo window of a delete request has ended. If it is still
    pending and auto-approve is on, carry it out now (as /actions/request would
    have done at once without the window). Otherwise it waits for an admin.
    """
    with state_lock:
        a = actions.get(action_id)
        if not a or a["status"] != "pending":
            return
        remaining = (a.get("undo_until_ts") or 0) - time.time()
        if remaining > 0:   # fired early (clock); try again when it really ends
            _schedule_after_undo_window(action_id, remaining)
            return
        if not settings.get(_auto_approve_key(a["type"])):
            return
        a["status"] = "processing"   # claimed: an admin can't resolve it in parallel
        default_del = bool(settings.get("auto_delete_files"))
        _save_actions()
    _run_claimed_action(action_id, "approve", default_del, auto=True)


def _schedule_after_undo_window(action_id: str, delay: float) -> None:
    t = threading.Timer(max(0.0, delay) + 0.05, _run_after_undo_window, args=(action_id,))
    t.daemon = True
    t.name = f"undo-window-{action_id}"
    t.start()


def _action_for_admin(a: dict) -> dict:
    out = {k: v for k, v in a.items() if k != "requesters"}
    out["requesters"] = [
        {
            "device_name":  r["device_name"],
            "token_hint":   r["token_id"][:8] + "…",
            "reason":       r.get("reason") or "",
            "requested_at": r["requested_at"],
        }
        for r in a["requesters"]
    ]
    return out


def _run_claimed_action(action_id: str, decision: str, default_delete_file: bool,
                        auto: bool = False) -> dict:
    """
    Carry out (or deny) one action the caller has already set to "processing",
    and record the outcome. default_delete_file applies to delete requests that
    didn't state an intent. auto = approved by a Settings toggle, not an admin.
    """
    with state_lock:
        a = actions[action_id]
        scene_id, title = a["scene_id"], a["scene_title"]
        wanted   = a.get("requested_delete_file")
        this_del = default_delete_file if wanted is None else bool(wanted)
        merge_to = a.get("merge_into")
        a_type   = a["type"]
        edit     = a.get("edit")

    warning = None
    if decision == "deny":
        status, err = "denied", None
    elif a_type == "update_scene":
        status, err, warning = _execute_update_action(scene_id, edit or {})
        this_del = None
    else:
        status, err, warning = _execute_delete_action(scene_id, this_del, merge_to)

    with state_lock:
        a = actions[action_id]
        a["status"]        = status
        a["error"]         = err
        a["warning"]       = warning
        a["delete_file"]   = this_del if decision == "approve" and a_type == "delete_scene" else None
        a["resolved_at"]   = _now_iso()
        a["resolved_ts"]   = time.time()
        a["auto_approved"] = auto
        _save_actions()

    log.info("Action %s (%s scene %s '%s') → %s%s%s%s", action_id, a_type, scene_id, title,
             status, " [auto-approved]" if auto else "", f" ({err})" if err else "",
             f" [warning: {warning}]" if warning else "")
    return {"id": action_id, "status": status, "error": err, "warning": warning}


def _auto_approve_key(a_type: str) -> str:
    return "auto_approve_edits" if a_type == "update_scene" else "auto_approve_delete"


@app.post("/actions/request")
def action_request():
    token_id = _extract_token()
    if not _validate_token(token_id):
        return jsonify({"error": "Invalid or missing device token."}), 401

    body     = request.get_json(silent=True) or {}
    a_type   = str(body.get("type", "delete_scene")).strip()
    scene_id = str(body.get("scene_id", "")).strip()
    reason   = str(body.get("reason") or "").strip()[:ACTION_REASON_MAX_LEN]
    want_del = body.get("delete_file")
    merge_to = str(body.get("merge_into") or "").strip()
    undo_raw = body.get("undo_seconds")

    if a_type not in ACTION_TYPES:
        return jsonify({"error": f"Unsupported action type '{a_type}'"}), 400
    if not scene_id.isdigit():
        return jsonify({"error": "scene_id must be a numeric Stash scene id"}), 400
    if a_type == "update_scene":
        return _request_update(token_id, scene_id, reason, body.get("edit"))
    if want_del is not None and not isinstance(want_del, bool):
        return jsonify({"error": "delete_file must be true, false or omitted"}), 400
    if merge_to and (not merge_to.isdigit() or merge_to == scene_id):
        return jsonify({"error": "merge_into must be a different numeric scene id"}), 400
    undo_secs = 0
    if undo_raw is not None:
        if isinstance(undo_raw, bool) or not isinstance(undo_raw, (int, float)) \
                or not 0 <= undo_raw <= ACTION_UNDO_MAX:
            return jsonify({"error": f"undo_seconds must be a number from 0 to {ACTION_UNDO_MAX}"}), 400
        undo_secs = float(undo_raw)

    with state_lock:
        device_name = devices.get(token_id, {}).get("device_name", "Unknown device")
        existing = next((a for a in actions.values()
                         if a["status"] in ("pending", "processing")
                         and a["type"] == a_type and a["scene_id"] == scene_id), None)
        if existing:
            same_intent = (existing.get("requested_delete_file") == want_del
                           and (existing.get("merge_into") or "") == merge_to)
            if not same_intent:
                return jsonify({
                    "error": "This scene already has a pending request with different "
                             "options. Cancel it first.",
                    **_action_for_device(existing, token_id),
                }), 409
            if not any(r["token_id"] == token_id for r in existing["requesters"]):
                existing["requesters"].append({
                    "token_id": token_id, "device_name": device_name,
                    "reason": reason, "requested_at": _now_iso(),
                })
                _save_actions()
            return jsonify({**_action_for_device(existing, token_id), "duplicate": True})

    # Look the scene up outside the lock — it's a network call.
    try:
        summary = _fetch_scene_summary(scene_id)
    except Exception as exc:
        log.warning("Scene lookup failed for delete request %s: %s", scene_id, exc)
        return jsonify({"error": "Could not reach Stash to verify the scene"}), 502
    if summary is None:
        return jsonify({"error": f"Scene {scene_id} not found"}), 404
    merge_title = None
    if merge_to:
        try:
            keeper = _fetch_scene_summary(merge_to)
        except Exception as exc:
            log.warning("Keeper lookup failed for merge request %s: %s", merge_to, exc)
            return jsonify({"error": "Could not reach Stash to verify the keeper scene"}), 502
        if keeper is None:
            return jsonify({"error": f"Keeper scene {merge_to} not found"}), 404
        merge_title = keeper["scene_title"]

    now = _now_iso()
    now_ts = time.time()
    record = {
        "id":           uuid.uuid4().hex[:12],
        "type":         a_type,
        "scene_id":     scene_id,
        **summary,
        "status":       "pending",
        "requested_at": now,
        "requested_ts": now_ts,
        "resolved_at":  None,
        "resolved_ts":  None,
        "delete_file":  None,
        "error":        None,
        "warning":      None,
        "undo_until":    datetime.fromtimestamp(now_ts + undo_secs, timezone.utc).isoformat()
                         if undo_secs else None,
        "undo_until_ts": now_ts + undo_secs if undo_secs else None,
        "requested_delete_file": want_del,
        "merge_into":       merge_to or None,
        "merge_into_title": merge_title,
        "requesters":   [{
            "token_id": token_id, "device_name": device_name,
            "reason": reason, "requested_at": now,
        }],
    }
    with state_lock:
        # With an undo window, auto-approve waits for it to end (timer below).
        auto = bool(settings.get("auto_approve_delete")) and not undo_secs
        default_del = bool(settings.get("auto_delete_files"))
        if auto:
            record["status"] = "processing"   # claimed: an admin can't resolve it in parallel
        _prune_actions()
        actions[record["id"]] = record
        _save_actions()

    log.info("Delete requested for scene %s ('%s') by '%s'%s%s%s",
             scene_id, summary["scene_title"], device_name,
             "" if want_del is None else f" [delete_file={want_del}]",
             f" [merge_into={merge_to}]" if merge_to else "",
             f" [undo window {undo_secs:g}s]" if undo_secs else "")
    if auto:
        _run_claimed_action(record["id"], "approve", default_del, auto=True)
    elif undo_secs:
        _schedule_after_undo_window(record["id"], undo_secs)
    with state_lock:
        result = _action_for_device(actions[record["id"]], token_id)
    return jsonify({**result, "duplicate": False})


def _request_update(token_id: str, scene_id: str, reason: str, raw_edit):
    """
    Queue a metadata edit. One pending edit per scene per device: sending another
    replaces it (the headset always sends the whole edit it wants).
    """
    edit, err = _parse_edit(raw_edit)
    if err:
        return jsonify({"error": err}), 400
    try:
        current = _fetch_scene_metadata(scene_id)
    except Exception as exc:
        log.warning("Scene lookup failed for edit request %s: %s", scene_id, exc)
        return jsonify({"error": "Could not reach Stash to verify the scene"}), 502
    if not current:
        return jsonify({"error": f"Scene {scene_id} not found"}), 404
    changes = _describe_edit(edit, current)
    if not changes:
        return jsonify({"error": "Nothing would change"}), 400

    basename = ((current.get("files") or [{}])[0] or {}).get("basename")
    title = current.get("title") or basename or f"Scene {scene_id}"
    now = _now_iso()
    with state_lock:
        device_name = devices.get(token_id, {}).get("device_name", "Unknown device")
        existing = next((a for a in actions.values()
                         if a["status"] == "pending" and a["type"] == "update_scene"
                         and a["scene_id"] == scene_id
                         and any(r["token_id"] == token_id for r in a["requesters"])), None)
        if existing:
            existing.update({"edit": edit, "changes": changes, "scene_title": title,
                             "requested_at": now, "requested_ts": time.time()})
            for r in existing["requesters"]:
                if r["token_id"] == token_id:
                    r["requested_at"], r["reason"] = now, reason
            record, replaced = existing, True
        else:
            record = {
                "id":           uuid.uuid4().hex[:12],
                "type":         "update_scene",
                "scene_id":     scene_id,
                "scene_title":  title,
                "studio":       (current.get("studio") or {}).get("name"),
                "path":         None,
                "size":         0,
                "file_count":   len(current.get("files") or []),
                "status":       "pending",
                "requested_at": now,
                "requested_ts": time.time(),
                "resolved_at":  None,
                "resolved_ts":  None,
                "delete_file":  None,
                "error":        None,
                "warning":      None,
                "requested_delete_file": None,
                "merge_into":       None,
                "merge_into_title": None,
                "edit":         edit,
                "changes":      changes,
                "requesters":   [{"token_id": token_id, "device_name": device_name,
                                  "reason": reason, "requested_at": now}],
            }
            _prune_actions()
            actions[record["id"]] = record
            replaced = False
        auto = bool(settings.get("auto_approve_edits"))
        if auto:
            record["status"] = "processing"   # claimed: an admin can't resolve it in parallel
        _save_actions()
        result = _action_for_device(record, token_id)

    log.info("Edit %s for scene %s ('%s') by '%s': %s", "updated" if replaced else "requested",
             scene_id, title, device_name, "; ".join(changes))
    if auto:
        _run_claimed_action(record["id"], "approve", False, auto=True)
        with state_lock:
            result = _action_for_device(actions[record["id"]], token_id)
    return jsonify({**result, "duplicate": replaced})


@app.get("/actions/mine")
def actions_mine():
    """This device's requests, newest first. Optional ?scene_id= filter."""
    token_id = _extract_token()
    if not _validate_token(token_id):
        return jsonify({"error": "Invalid or missing device token."}), 401

    scene_id = request.args.get("scene_id", "").strip()
    with state_lock:
        mine = [a for a in actions.values()
                if any(r["token_id"] == token_id for r in a["requesters"])
                and (not scene_id or a["scene_id"] == scene_id)]
        mine.sort(key=lambda a: a["requested_ts"], reverse=True)
        result = [_action_for_device(a, token_id) for a in mine]
    # Wrapped in an object: Unity's JsonUtility can't parse top-level arrays.
    return jsonify({"actions": result})


@app.post("/actions/cancel")
def action_cancel():
    """Withdraw this device's request. The action is cancelled once no requesters remain."""
    token_id = _extract_token()
    if not _validate_token(token_id):
        return jsonify({"error": "Invalid or missing device token."}), 401

    action_id = str((request.get_json(silent=True) or {}).get("id", "")).strip()
    with state_lock:
        a = actions.get(action_id)
        if not a or not any(r["token_id"] == token_id for r in a["requesters"]):
            return jsonify({"error": "Unknown action"}), 404
        if a["status"] != "pending":
            return jsonify({"error": f"Action is already {a['status']}"}), 409
        a["requesters"] = [r for r in a["requesters"] if r["token_id"] != token_id]
        if not a["requesters"]:
            a["status"]      = "cancelled"
            a["resolved_at"] = _now_iso()
            a["resolved_ts"] = time.time()
        _save_actions()
        result = _action_for_device(a, token_id)
    return jsonify(result)


# ── Duplicate manager helpers (device-token gated) ──────────────────────────

@app.post("/duplicates/exclude-tag")
def duplicates_exclude_tag():
    """
    Find or create the _DuplicateExclude tag. tagCreate isn't in the device
    allowlist, so the sidecar creates this one fixed tag on the device's behalf;
    tagging scenes with it then goes through sceneUpdate as usual.
    """
    token_id = _extract_token()
    if not _validate_token(token_id):
        return jsonify({"error": "Invalid or missing device token."}), 401
    try:
        tag_id = _ensure_tag(DUPLICATE_EXCLUDE_TAG)
    except TagAliasConflict as exc:
        log.warning("Could not create %s tag: %s", DUPLICATE_EXCLUDE_TAG, exc)
        return jsonify({"error": str(exc), "alias_of": exc.other}), 409
    except Exception as exc:
        log.warning("Could not ensure %s tag: %s", DUPLICATE_EXCLUDE_TAG, exc)
        return jsonify({"error": f"Could not create {DUPLICATE_EXCLUDE_TAG}: {exc}"}), 502
    return jsonify({"id": tag_id, "name": DUPLICATE_EXCLUDE_TAG})


@app.post("/favorites/tag")
def favorites_tag():
    """
    Find or create the Favorite tag. A headset favorites a scene by adding this
    tag through sceneUpdate; tagCreate isn't in the device allowlist, so the
    sidecar creates this one fixed tag on the device's behalf. An existing tag
    of the same name (any case) is reused.
    """
    token_id = _extract_token()
    if not _validate_token(token_id):
        return jsonify({"error": "Invalid or missing device token."}), 401
    try:
        tag_id = _ensure_tag(FAVORITE_TAG)
    except TagAliasConflict as exc:
        log.warning("Could not create %s tag: %s", FAVORITE_TAG, exc)
        return jsonify({"error": str(exc), "alias_of": exc.other}), 409
    except Exception as exc:
        log.warning("Could not ensure %s tag: %s", FAVORITE_TAG, exc)
        return jsonify({"error": f"Could not create {FAVORITE_TAG}: {exc}"}), 502
    return jsonify({"id": tag_id, "name": FAVORITE_TAG})


@app.post("/display-mode/tag")
def display_mode_tag():
    """
    Find or create one of the VR format tags (DISPLAY_MODE_TAGS). The headset
    saves a scene's VR type by tagging it through sceneUpdate; tagCreate isn't
    in the device allowlist, so the sidecar creates these fixed names on the
    device's behalf. Any other name is refused. An existing tag of the same
    name (any case) is reused.
    """
    token_id = _extract_token()
    if not _validate_token(token_id):
        return jsonify({"error": "Invalid or missing device token."}), 401
    body = request.get_json(silent=True) or {}
    wanted = str(body.get("name") or "").strip()
    name = next((n for n in DISPLAY_MODE_TAGS if n.lower() == wanted.lower()), None)
    if name is None:
        return jsonify({"error": f"Not a VR format tag: {wanted!r}",
                        "allowed": list(DISPLAY_MODE_TAGS)}), 400
    try:
        # A tag like "180" that has this name as an alias is used as is; the headset
        # reads it back through the alias. "name" in the reply is the tag's own name.
        tag = _ensure_tag_entry(name, reuse_alias_owner=lambda t: _display_mode_of_aliases(t) == name)
    except TagAliasConflict as exc:
        log.warning("Could not create %s tag: %s", name, exc)
        return jsonify({"error": str(exc), "alias_of": exc.other}), 409
    except Exception as exc:
        log.warning("Could not ensure %s tag: %s", name, exc)
        return jsonify({"error": f"Could not create {name}: {exc}"}), 502
    return jsonify(tag)


# ── Library scan (device-token gated) ────────────────────────────────────────

# Options of Stash's "Scan" task (Settings → Tasks → Scan). Older Stash builds
# lack some of them; _scan_defaults drops whichever ones the server rejects.
_SCAN_OPTION_FIELDS = (
    "scanGenerateCovers", "scanGeneratePreviews", "scanGenerateImagePreviews",
    "scanGenerateSprites", "scanGeneratePhashes", "scanGenerateThumbnails",
    "scanGenerateClipPreviews",
)
_last_scan_request = 0.0


def _scan_defaults() -> dict:
    """
    The scan options saved in Stash's UI, so a headset-requested scan does what
    pressing Scan in Stash does (including phash generation, which the
    duplicate finder needs). Falls back to {} (plain scan) if none are saved.
    """
    fields = list(_SCAN_OPTION_FIELDS)
    while fields:
        payload = _stash_gql(
            "query { configuration { defaults { scan { %s } } } }" % " ".join(fields), {}, timeout=10)
        errors = payload.get("errors") or []
        if not errors:
            data = payload.get("data") or {}
            scan = ((data.get("configuration") or {}).get("defaults") or {}).get("scan") or {}
            return {k: v for k, v in scan.items() if v is not None}
        unknown = [f for f in fields if any(f in (e.get("message") or "") for e in errors)]
        if not unknown:
            log.warning("Could not read Stash scan defaults: %s", errors[0].get("message"))
            return {}
        fields = [f for f in fields if f not in unknown]
    return {}


def _running_scan_job():
    """Id of a queued or running scan job, else None."""
    payload = _stash_gql("query { jobQueue { id status description } }", {}, timeout=10)
    for job in (payload.get("data") or {}).get("jobQueue") or []:
        if (job.get("status") in ("READY", "RUNNING")
                and "scan" in (job.get("description") or "").lower()):
            return job.get("id")
    return None


@app.post("/library/scan")
def library_scan():
    """
    Ask Stash to scan its library for new and changed files. metadataScan isn't
    in the device allowlist (it takes arbitrary paths and generation options),
    so the sidecar runs it with Stash's own saved defaults. Rate-limited, and a
    no-op when a scan is already queued or running.
    Returns {"job_id": "...", "already_running": bool}.
    """
    global _last_scan_request
    token_id = _extract_token()
    if not _validate_token(token_id):
        return jsonify({"error": "Invalid or missing device token."}), 401
    with state_lock:
        name = devices.get(token_id, {}).get("device_name", "?")

    try:
        running = _running_scan_job()
        if running:
            return jsonify({"job_id": running, "already_running": True})

        with state_lock:
            wait = LIBRARY_SCAN_COOLDOWN - (time.time() - _last_scan_request)
            if wait > 0:
                return jsonify({"error": f"A scan was just requested. Try again in {int(wait) + 1} s."}), 429
            _last_scan_request = time.time()

        payload = _stash_gql(
            "mutation Scan($input: ScanMetadataInput!) { metadataScan(input: $input) }",
            {"input": _scan_defaults()})
    except Exception as exc:
        log.warning("Library scan request from '%s' failed: %s", name, exc)
        return jsonify({"error": f"Could not reach Stash: {exc}"}), 502

    errors = payload.get("errors") or []
    if errors:
        msg = errors[0].get("message") or "Unknown GraphQL error"
        log.warning("Library scan request from '%s' rejected by Stash: %s", name, msg)
        return jsonify({"error": msg}), 502

    job_id = (payload.get("data") or {}).get("metadataScan")
    log.info("Library scan requested by device '%s' (job %s)", name, job_id)
    return jsonify({"job_id": job_id, "already_running": False})


# ── Library storage (device-token gated, off unless share_storage) ───────────

_storage_cache = {"at": 0.0, "paths": []}


def _library_paths() -> list:
    """Stash's library folders (Settings → Library), cached STORAGE_CONFIG_TTL seconds."""
    now = time.monotonic()
    with state_lock:
        if now - _storage_cache["at"] < STORAGE_CONFIG_TTL:
            return list(_storage_cache["paths"])
    payload = _stash_gql("query { configuration { general { stashes { path } } } }", {}, timeout=10)
    err = _gql_errors(payload)
    if err:
        raise RuntimeError(err)
    stashes = ((((payload.get("data") or {}).get("configuration") or {})
                .get("general") or {}).get("stashes") or [])
    paths = [s["path"] for s in stashes if s.get("path")]
    with state_lock:
        _storage_cache.update(at=now, paths=paths)
    return paths


def _mount_point(path: str) -> str:
    p = os.path.realpath(path)
    while not os.path.ismount(p):
        parent = os.path.dirname(p)
        if parent == p:
            break
        p = parent
    return p


def _stat_folder(path: str):
    """(device id, mount point, shutil usage) for one folder. Can block on a dead network mount."""
    import shutil
    return os.stat(path).st_dev, _mount_point(path), shutil.disk_usage(path)


def _library_storage() -> list:
    """
    One entry per drive holding a library folder. Folders on the same
    filesystem (same st_dev) are listed together so its space isn't counted
    twice. Each folder is stat'ed in a worker with a timeout, so a hung
    network mount shows as an error instead of stalling the request.
    """
    from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
    paths = _library_paths()
    drives, order = {}, []
    pool = ThreadPoolExecutor(max_workers=max(1, min(8, len(paths))))
    try:
        futures = [(p, pool.submit(_stat_folder, p)) for p in paths]
        for path, fut in futures:
            try:
                dev, mount, usage = fut.result(timeout=STORAGE_STAT_TIMEOUT)
            except FutureTimeout:
                key = "err:" + path
                drives[key] = {"label": path, "paths": [path], "total": 0, "used": 0, "free": 0,
                               "error": "Timed out reading this folder"}
                order.append(key)
                continue
            except Exception as exc:
                key = "err:" + path
                drives[key] = {"label": path, "paths": [path], "total": 0, "used": 0, "free": 0,
                               "error": str(exc) or exc.__class__.__name__}
                order.append(key)
                continue
            if dev in drives:
                drives[dev]["paths"].append(path)
                continue
            drives[dev] = {"label": mount, "paths": [path], "total": int(usage.total),
                           "used": int(usage.used), "free": int(usage.free), "error": ""}
            order.append(dev)
    finally:
        pool.shutdown(wait=False)
    return [drives[k] for k in order]


@app.get("/library/storage")
def library_storage():
    """
    Used and free space of the drives holding Stash's library folders, for the
    headset's browser. Off unless an admin turned on "Share library storage" in
    the Stash modal; then {"enabled": false, "drives": []} so the headset can
    say why. Always 200 for a valid token so the headset can tell "off" apart
    from an older sidecar (404).
    """
    token_id = _extract_token()
    if not _validate_token(token_id):
        return jsonify({"error": "Invalid or missing device token."}), 401
    if not _setting("share_storage"):
        return jsonify({"enabled": False, "drives": [], "updated_at": _now_iso(), "error": ""})
    try:
        drives = _library_storage()
    except Exception as exc:
        log.warning("Could not read library storage: %s", exc)
        return jsonify({"enabled": True, "drives": [], "updated_at": _now_iso(),
                        "error": f"Could not read Stash's library folders: {exc}"})
    return jsonify({"enabled": True, "drives": drives, "updated_at": _now_iso(), "error": ""})


# ── MRStash plugin tools (device-token gated, off unless plugin_tools) ───────
#
# The headset's MR Stash tools window drives the other MRStash plugins
# (MRStashRepository) through these. Each plugin keeps doing the work: the
# sidecar starts an allowlisted task with runPluginTask and hands back the
# report files the task writes to the plugin's assets/ folder, the same files
# the plugin's own Stash UI polls. Nothing here runs unless an admin turns on
# "plugin_tools" in the Device Auth Settings tab.

# plugin id -> label, task name -> argument keys a device may pass, asset file pattern, and for some
# operations: name (the plugin's `mode`) -> {argument key: type}.
PLUGIN_TOOLS = {
    "MRStashSanitize": {
        "label":  "Filename Sanitizer",
        # Organize (MRStashSanitize 1.6.0+, task #1882). Apply and Undo only carry out a job the plugin itself
        # made and saved in organize_prepare / organize_prepare_undo; a device never names a path to move.
        "tasks":  {"Scan for Dirty Filenames": (), "Apply Sanitization": ("scene_ids",),
                   "Organize: Plan": ("options", "run_id"),
                   "Organize: Apply": ("run", "rules"),
                   "Organize: Undo Last Run": ("run",),
                   "Organize: Remove Empty Folders": ("folders", "run_id"),
                   "Organize: Suggest With Local Model": ("run_id",),
                   "Organize: Find Similar Folders": ("run_id",)},
        # Not organize_suggest: that is for other tools on the server, not for a device.
        "operations": {"organize_info": {},
                       "organize_prepare": {"plan_id": str, "selected": str, "decisions": str},
                       "organize_prepare_undo": {"run": str},
                       "organize_results": {"run": str},
                       "organize_cancel": {},
                       "organize_empty_folders": {},
                       "organize_backup": {},
                       "organize_model_info": {},
                       "organize_model_save": {"enabled": bool, "model": str, "address": str, "key": str, "ca": str,
                                               "confirm": str, "forget": bool},
                       "organize_model_groups": {},
                       "organize_model_forget": {}},
        "assets": re.compile(r"^(sanitize_(status|report)|organize_(status|plan))\.json$"),
    },
    "MRStashVRTagger": {
        "label":  "VR Tagger",
        "tasks":  {"Audit VR Tags": ()},
        "assets": re.compile(r"^audit\.json$"),
    },
    "MRStashDupManager": {
        "label":  "Duplicate Manager",
        "tasks":  {"Scan for Duplicates": ("accuracy", "duration"), "Tag Duplicates": ()},
        "assets": re.compile(r"^dup_(status|report)\.json$"),
    },
    "MRStashTranscode": {
        "label":  "Transcode",
        "tasks":  {"Batch Transcode Tag to H265": (),
                   "Probe": ("scene_id",),
                   "Dry Run": ("scene_id", "crf"),
                   # copy_to_new is forced on: a headset never overwrites the original file.
                   # container=mp4 (MRStashTranscode 1.5.0+): an iOS-compatible .mp4 for the iPhone app.
                   "Transcode Scene": ("scene_id", "crf", "target_codec", "source_codec", "container")},
        "assets": re.compile(r"^(probe|dryrun|transcode|progress)_\d+\.json$"),
    },
    # MRStashSourcerer 2.4.0+ (task #567): Civitai Info, its Folder Tags rules, the metadata look-up and the
    # Civitai collection sync. Not "Import from Civitai Collection Sync" (it reads arbitrary server paths;
    # that stays in Stash's own UI). The Civitai API key has its own write-only endpoint below.
    "MRStashSourcerer": {
        "label":  "Sourcerer",
        "tasks":  {"Preview Civitai Info": ("run_id",),
                   "Apply Civitai Info": ("scene_ids", "run_id"),
                   "Apply Folder Tag Rules": ("run_id",),
                   "Look up Civitai metadata": ("scene_ids", "max", "dry_run", "run_id"),
                   "List my Civitai collections": ("run_id",),
                   "Civitai sync status": ("run_id",),
                   "Add Civitai collection": ("collection", "folder", "enabled", "max_files", "run_id"),
                   "Remove Civitai collection": ("collection", "run_id"),
                   "Re-check Civitai collection": ("collection", "run_id"),
                   "Sync Civitai collections once": ("collection", "run_id"),
                   "Sync Civitai collections (keeps running)": ("run_id",),
                   "Stop Civitai sync": ("run_id",)},
        # The files Sourcerer's own modal reads; none holds the key (its state files aren't listed).
        # civitai_recipes.json (Sourcerer 2.7.0+, task #692): the generation recipes LewdGen reads as known-good.
        "assets": re.compile(r"^civitai_(status|report|lookup|collections|sync|sync_status|recipes)\.json$"),
    },
    # MRStashColdStorage 1.5.0+ (task #1899, docs/cold-storage.md): its list of folders and their sync status.
    # Not `settings`, `save`, `test` or `restore_key` (the NAS login, the key, where the storage is), and no tasks.
    "MRStashColdStorage": {
        "label":  "Cold Storage",
        "tasks":  {},
        "operations": {"folder_status": {},
                       "folder": {"do": str, "name": str, "path": str, "on": bool},
                       "folders": {"path": str}},
        "assets": re.compile(r"(?!)"),      # none: folder_status has what an app needs
    },
}
PLUGIN_TOOL_FORCED_ARGS = {("MRStashTranscode", "Transcode Scene"): {"copy_to_new": "true"}}
PLUGIN_ARG_MAX_LEN      = 1_000_000     # scene_ids of a large Apply, a long list of empty folders
PLUGIN_OP_ARG_MAX_LEN   = 50_000_000    # organize_prepare: every selected scene and decision of a large library
PLUGIN_OP_TIMEOUT       = 600           # seconds; checking a big plan looks at every file's folder on disk
FOLDER_RULES_SETTING    = "folder_tag_rules"   # MRStashSanitize's and MRStashSourcerer's Folder Tags rules
# Plugins whose folder_tag_rules a device may save (same rule format); "sanitize" is the v0.9 path.
FOLDER_RULES_PLUGINS    = {"sanitize": "MRStashSanitize", "MRStashSanitize": "MRStashSanitize",
                           "MRStashSourcerer": "MRStashSourcerer"}
# Plugin settings that are secrets: devices may set them through their own endpoint, but never read them.
# /graphql answers have them replaced by SECRET_MASK (or "" when unset), so `configuration { plugins }`
# only tells a device whether one is saved.
SECRET_PLUGIN_SETTINGS  = {"MRStashSourcerer": ("civitai_api_key",)}
SECRET_MASK             = "********"
CIVITAI_KEY_SETTING     = "civitai_api_key"
CIVITAI_KEY_RE          = re.compile(r"^[\x21-\x7e]{8,256}$")   # printable ASCII, no spaces
FOLDER_RULE_KINDS       = ("scenes", "images", "galleries")
FOLDER_RULES_MAX        = 500


def _device_or_401():
    """(token, device name) for a valid device token, else (None, error response)."""
    token_id = _extract_token()
    if not _validate_token(token_id):
        return None, (jsonify({"error": "Invalid or missing device token."}), 401)
    with state_lock:
        return token_id, devices.get(token_id, {}).get("device_name", "?")


def _plugin_tools_off():
    return jsonify({"error": "MR Stash plugin tools are turned off. Turn on \"Plugin tools for headsets\" "
                             "in Stash: Device Auth → Settings.", "disabled": True}), 403


def _installed_plugins() -> dict:
    """Stash's installed plugins by id: {id: {name, version, enabled, tasks}}."""
    payload = _stash_gql("query { plugins { id name version enabled tasks { name } } }", {}, timeout=10)
    err = _gql_errors(payload)
    if err:
        # Stash before v0.25 has no `enabled` field.
        payload = _stash_gql("query { plugins { id name version tasks { name } } }", {}, timeout=10)
        err = _gql_errors(payload)
        if err:
            raise RuntimeError(err)
    out = {}
    for p in (payload.get("data") or {}).get("plugins") or []:
        out[p.get("id")] = {"name": p.get("name"), "version": p.get("version"),
                            "enabled": p.get("enabled", True) is not False,
                            "tasks": [t.get("name") for t in p.get("tasks") or []]}
    return out


@app.get("/plugins")
def plugin_tools_list():
    """
    The MRStash plugins a headset can drive: {enabled, plugins: [{id, label, installed,
    enabled, version, tasks, operations}]}. enabled=false (and no plugins) while plugin_tools is off,
    so the headset can say where to turn it on.
    """
    token_id, name = _device_or_401()
    if token_id is None:
        return name
    if not _setting("plugin_tools"):
        return jsonify({"enabled": False, "plugins": []})
    try:
        installed = _installed_plugins()
    except Exception as exc:
        log.warning("Could not list plugins for '%s': %s", name, exc)
        return jsonify({"error": f"Could not reach Stash: {exc}"}), 502
    plugins = []
    for pid, spec in PLUGIN_TOOLS.items():
        p = installed.get(pid)
        plugins.append({
            "id": pid, "label": spec["label"], "installed": p is not None,
            "enabled": bool(p and p["enabled"]), "version": (p or {}).get("version"),
            "tasks": [t for t in spec["tasks"] if p and t in p["tasks"]],
            "operations": list(spec.get("operations") or ()),
        })
    return jsonify({"enabled": True, "plugins": plugins})


@app.post("/plugins/run")
def plugin_tools_run():
    """
    Start an allowlisted plugin task. Body: {plugin, task, args: {key: value}} → {job_id}.
    Only the argument keys listed in PLUGIN_TOOLS pass through; values are strings.
    """
    token_id, name = _device_or_401()
    if token_id is None:
        return name
    if not _setting("plugin_tools"):
        return _plugin_tools_off()
    body = request.get_json(silent=True) or {}
    pid, task = str(body.get("plugin") or ""), str(body.get("task") or "")
    spec = PLUGIN_TOOLS.get(pid)
    if spec is None or task not in spec["tasks"]:
        return jsonify({"error": f"Not an allowed plugin task: {pid} / {task}"}), 400
    raw_args = body.get("args") or {}
    if not isinstance(raw_args, dict):
        return jsonify({"error": "args must be an object"}), 400
    unknown = [k for k in raw_args if k not in spec["tasks"][task]]
    if unknown:
        return jsonify({"error": f"Argument(s) not allowed for {task}: {', '.join(unknown)}"}), 400
    args = {k: str(v) for k, v in raw_args.items() if v is not None}
    if any(len(v) > PLUGIN_ARG_MAX_LEN for v in args.values()):
        return jsonify({"error": "Argument too long"}), 400
    args.update(PLUGIN_TOOL_FORCED_ARGS.get((pid, task), {}))
    try:
        payload = _stash_gql(
            "mutation Run($id: ID!, $task: String!, $args: [PluginArgInput!]) "
            "{ runPluginTask(plugin_id: $id, task_name: $task, args: $args) }",
            {"id": pid, "task": task,
             "args": [{"key": k, "value": {"str": v}} for k, v in args.items()]})
    except Exception as exc:
        log.warning("Plugin task %s / %s from '%s' failed: %s", pid, task, name, exc)
        return jsonify({"error": f"Could not reach Stash: {exc}"}), 502
    err = _gql_errors(payload)
    if err:
        log.warning("Plugin task %s / %s from '%s' rejected by Stash: %s", pid, task, name, err)
        return jsonify({"error": err}), 502
    job_id = (payload.get("data") or {}).get("runPluginTask")
    log.info("Device '%s' started %s / %s (job %s)", name, pid, task, job_id)
    return jsonify({"job_id": job_id})


@app.post("/plugins/<plugin_id>/operation")
def plugin_tools_operation(plugin_id: str):
    """
    Run an allowlisted plugin operation (runPluginOperation) and wait for its answer.
    Body: {operation, args: {key: value}} → {result}. Only the operations and arguments in
    PLUGIN_TOOLS pass, each of its type. What the plugin itself refuses comes back as
    result.error, as its own page gets it. Argument values are never logged: one can be a key.
    """
    token_id, name = _device_or_401()
    if token_id is None:
        return name
    if not _setting("plugin_tools"):
        return _plugin_tools_off()
    body = request.get_json(silent=True)
    body = body if isinstance(body, dict) else {}
    op = str(body.get("operation") or "")
    spec = (PLUGIN_TOOLS.get(plugin_id) or {}).get("operations") or {}
    if op not in spec:
        return jsonify({"error": f"Not an allowed plugin operation: {plugin_id} / {op}"}), 400
    raw_args = body.get("args") or {}
    if not isinstance(raw_args, dict):
        return jsonify({"error": "args must be an object"}), 400
    args = {k: v for k, v in raw_args.items() if v is not None}
    bad = [k for k, v in args.items() if k not in spec[op] or type(v) is not spec[op][k]]
    if bad:
        return jsonify({"error": f"Argument(s) not allowed for {op}: {', '.join(bad)}"}), 400
    if any(isinstance(v, str) and len(v) > PLUGIN_OP_ARG_MAX_LEN for v in args.values()):
        return jsonify({"error": "Argument too long"}), 400
    try:
        payload = _stash_gql("mutation Op($id: ID!, $args: Map) { runPluginOperation(plugin_id: $id, args: $args) }",
                             {"id": plugin_id, "args": {**args, "mode": op}}, timeout=PLUGIN_OP_TIMEOUT)
    except requests.exceptions.Timeout:
        return jsonify({"error": "The plugin didn't answer in time."}), 504
    except Exception as exc:
        log.warning("Plugin operation %s / %s from '%s' failed: %s", plugin_id, op, name, exc.__class__.__name__)
        return jsonify({"error": "Could not reach Stash."}), 502
    err = _gql_errors(payload)
    if err:
        log.warning("Plugin operation %s / %s from '%s' rejected by Stash", plugin_id, op, name)
        return jsonify({"error": err}), 502
    result = (payload.get("data") or {}).get("runPluginOperation")
    if not isinstance(result, dict):
        return jsonify({"error": "The plugin gave no answer. See Stash's log."}), 502
    log.info("Device '%s' ran %s / %s", name, plugin_id, op)
    return jsonify({"result": result})


@app.get("/plugins/<plugin_id>/assets/<filename>")
def plugin_tools_asset(plugin_id: str, filename: str):
    """A plugin's report file (allowlisted names), fetched from Stash's /plugin/<id>/assets/."""
    token_id, name = _device_or_401()
    if token_id is None:
        return name
    if not _setting("plugin_tools"):
        return _plugin_tools_off()
    spec = PLUGIN_TOOLS.get(plugin_id)
    if spec is None or not spec["assets"].match(filename):
        return jsonify({"error": f"Not an allowed plugin file: {plugin_id}/{filename}"}), 400
    try:
        resp = requests.get(f"{STASH_BASE}/plugin/{plugin_id}/assets/{filename}",
                            headers=_stash_headers(), params={"t": int(time.time() * 1000)}, timeout=30)
    except Exception as exc:
        return jsonify({"error": f"Could not reach Stash: {exc}"}), 502
    if resp.status_code == 404:
        return jsonify({"error": "not found", "missing": True}), 404
    if resp.status_code != 200:
        return jsonify({"error": f"Stash answered {resp.status_code}"}), 502
    return (resp.content, 200, {"Content-Type": "application/json", "Cache-Control": "no-store"})


def _parse_folder_rules(raw):
    """Validate MRStashSanitize Folder Tags rules; returns the cleaned list or raises ValueError."""
    if not isinstance(raw, list) or len(raw) > FOLDER_RULES_MAX:
        raise ValueError("rules must be a list")
    out = []
    for r in raw:
        if not isinstance(r, dict):
            raise ValueError("each rule must be an object")
        path = str(r.get("folder_path") or "").strip()
        if not path or len(path) > 4096:
            raise ValueError("each rule needs a folder_path")
        tags = []
        for t in r.get("tags") or []:
            if not isinstance(t, dict) or not str(t.get("id") or "").strip():
                raise ValueError("tags must be {id, name}")
            tags.append({"id": str(t["id"]), "name": str(t.get("name") or "")[:EDIT_NAME_MAX]})
        if not tags:
            raise ValueError(f"rule for {path} has no tags")
        kinds = [k for k in (r.get("kinds") or FOLDER_RULE_KINDS) if k in FOLDER_RULE_KINDS]
        rule = {"folder_path": path, "tags": tags, "kinds": kinds or list(FOLDER_RULE_KINDS)}
        if r.get("folder_id") is not None:
            rule["folder_id"] = str(r["folder_id"])
        out.append(rule)
    return out


def _merge_plugin_settings(pid: str, patch: dict) -> None:
    """Merge `patch` into a plugin's settings (None deletes a key). configurePlugin replaces the whole
    map, so the current one is read and kept. Raises RuntimeError on a GraphQL error."""
    cfg = _stash_gql("query { configuration { plugins } }", {}, timeout=10)
    err = _gql_errors(cfg)
    if err:
        raise RuntimeError(err)
    current = dict((((cfg.get("data") or {}).get("configuration") or {}).get("plugins") or {}).get(pid) or {})
    for k, v in patch.items():
        if v is None:
            current.pop(k, None)
        else:
            current[k] = v
    payload = _stash_gql("mutation C($id: ID!, $input: Map!) { configurePlugin(plugin_id: $id, input: $input) }",
                         {"id": pid, "input": current}, timeout=10)
    err = _gql_errors(payload)
    if err:
        raise RuntimeError(err)


@app.post("/plugins/<plugin_id>/folder-rules")
def plugin_tools_folder_rules(plugin_id: str):
    """
    Save a plugin's Folder Tags rules (its folder_tag_rules setting), which its hook uses to
    tag new files under a folder: MRStashSanitize (also at the v0.9 path /plugins/sanitize/folder-rules)
    or MRStashSourcerer. Body: {rules: [...]} (the whole list). The plugin's other settings are
    kept. Devices can't call configurePlugin themselves.
    """
    token_id, name = _device_or_401()
    if token_id is None:
        return name
    if not _setting("plugin_tools"):
        return _plugin_tools_off()
    pid = FOLDER_RULES_PLUGINS.get(plugin_id)
    if pid is None:
        return jsonify({"error": f"Not a plugin with folder tag rules: {plugin_id}"}), 400
    body = request.get_json(silent=True) or {}
    try:
        rules = _parse_folder_rules(body.get("rules"))
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    try:
        _merge_plugin_settings(pid, {FOLDER_RULES_SETTING: json.dumps(rules)})
    except Exception as exc:
        log.warning("Saving %s folder tag rules from '%s' failed: %s", pid, name, exc)
        return jsonify({"error": f"Could not save the rules: {exc}"}), 502
    log.info("Device '%s' saved %d %s folder tag rule(s)", name, len(rules), pid)
    return jsonify({"rules": rules})


def _civitai_key_saved() -> bool:
    cfg = _stash_gql("query { configuration { plugins } }", {}, timeout=10)
    err = _gql_errors(cfg)
    if err:
        raise RuntimeError(err)
    plugin = (((cfg.get("data") or {}).get("configuration") or {}).get("plugins") or {}).get("MRStashSourcerer") or {}
    return bool(str(plugin.get(CIVITAI_KEY_SETTING) or "").strip())


@app.route("/plugins/MRStashSourcerer/civitai-key", methods=["GET", "POST"])
def plugin_tools_civitai_key():
    """
    MRStashSourcerer's Civitai API key, write-only for devices (task #567).
    GET → {saved: bool}. POST {key: "..."} saves it, POST {clear: true} (or an empty key) removes it;
    both answer {saved: bool}. The key is never sent back to a device, never logged, and the
    plugin's other settings are kept.
    """
    token_id, name = _device_or_401()
    if token_id is None:
        return name
    if not _setting("plugin_tools"):
        return _plugin_tools_off()
    if request.method == "GET":
        try:
            return jsonify({"saved": _civitai_key_saved()})
        except Exception as exc:
            return jsonify({"error": f"Could not reach Stash: {exc}"}), 502
    body = request.get_json(silent=True) or {}
    key = body.get("key")
    clear = body.get("clear") is True or (isinstance(key, str) and not key.strip())
    if not clear:
        key = key.strip() if isinstance(key, str) else ""
        if not CIVITAI_KEY_RE.match(key):
            return jsonify({"error": "That doesn't look like a Civitai API key (8-256 characters, no spaces)."}), 400
    try:
        _merge_plugin_settings("MRStashSourcerer", {CIVITAI_KEY_SETTING: "" if clear else key})
    except Exception as exc:
        log.warning("Saving the Civitai API key from '%s' failed: %s", name, exc.__class__.__name__)
        return jsonify({"error": "Could not save the key in Stash."}), 502
    log.info("Device '%s' %s the Sourcerer Civitai API key", name, "cleared" if clear else "saved")
    return jsonify({"saved": not clear})


def _mask_secrets(node):
    """Replace SECRET_PLUGIN_SETTINGS values anywhere in a GraphQL answer (whatever aliases were used)."""
    if isinstance(node, dict):
        for k, v in node.items():
            keys = SECRET_PLUGIN_SETTINGS.get(k)
            if keys and isinstance(v, dict):
                for sk in keys:
                    if sk in v:
                        v[sk] = SECRET_MASK if str(v[sk] or "").strip() else ""
            _mask_secrets(v)
    elif isinstance(node, list):
        for v in node:
            _mask_secrets(v)
    return node


def _redact_plugin_secrets(content: bytes) -> bytes:
    """A /graphql answer with plugin secrets masked. Only answers that mention a secret setting's
    name are parsed; anything that mentions one and can't be parsed is withheld."""
    names = {sk.encode() for keys in SECRET_PLUGIN_SETTINGS.values() for sk in keys}
    if not any(n in content for n in names):
        return content
    try:
        data = json.loads(content)
    except ValueError:
        return json.dumps({"errors": [{"message": "Answer withheld: it held a plugin secret."}]}).encode()
    return json.dumps(_mask_secrets(data)).encode()


# ── Settings (admin-secret gated) ────────────────────────────────────────────

@app.get("/settings")
@require_admin
def get_settings():
    """The Settings tab: current values, plus what headsets would see for storage."""
    with state_lock:
        current = dict(settings)
    try:
        storage, storage_err = _library_storage(), ""
    except Exception as exc:
        storage, storage_err = [], str(exc)
    return jsonify({"settings": current, "defaults": SETTINGS_DEFAULTS,
                    "storage": storage, "storage_error": storage_err})


@app.post("/settings")
@require_admin
def update_settings():
    """Body: any subset of SETTINGS_DEFAULTS keys with true/false values."""
    body = request.get_json(silent=True) or {}
    unknown = [k for k in body if k not in SETTINGS_DEFAULTS]
    if unknown:
        return jsonify({"error": f"Unknown setting(s): {', '.join(unknown)}"}), 400
    bad = [k for k, v in body.items() if not isinstance(v, bool)]
    if bad:
        return jsonify({"error": f"Settings must be true or false: {', '.join(bad)}"}), 400
    with state_lock:
        changed = {k: v for k, v in body.items() if settings.get(k) != v}
        settings.update(body)
        _save_settings()
        current = dict(settings)
    for k, v in changed.items():
        log.info("Setting %s → %s", k, "on" if v else "off")
    return jsonify({"settings": current})


# ── Pending actions: admin side ──────────────────────────────────────────────

@app.get("/summary")
@require_admin
def admin_summary():
    """Cheap counts for the navbar badge."""
    with state_lock:
        _purge_expired_codes()
        return jsonify({
            "pending_pairings": len(pending_codes),
            "pending_actions":  sum(1 for a in actions.values() if a["status"] == "pending"),
            # For plugins that queue deletes from the Stash page (/actions/request-batch).
            "auto_approve_delete": bool(settings.get("auto_approve_delete")),
            "auto_delete_files":   bool(settings.get("auto_delete_files")),
        })


@app.get("/actions")
@require_admin
def list_actions():
    """?status=pending (default) | all"""
    want = request.args.get("status", "pending")
    with state_lock:
        _prune_actions()
        items = [a for a in actions.values() if want == "all" or a["status"] == want]
        items.sort(key=lambda a: a["requested_ts"], reverse=True)
        result = [_action_for_admin(a) for a in items]
    return jsonify({"actions": result})


@app.post("/actions/request-batch")
@require_admin
def action_request_batch():
    """
    Queue delete requests from a plugin running in the Stash page (MRStashReaper).
    Body: { "scene_ids": ["…", …], "source": "Stash Reaper", "reason": "…",
            "confirm_auto": {"delete_files": bool} }

    Returns {"results": [{scene_id, status: queued|already_queued|not_found}], "auto": bool}.
    A scene that already has a pending request keeps it unchanged.

    With auto-approve on, a batch would delete many scenes at once, so it is refused
    (409, code "auto_approve_on", nothing queued) until the page sends confirm_auto:
    the user saw that the scenes are deleted right away, and whether their files are too.
    """
    body   = request.get_json(silent=True) or {}
    ids    = body.get("scene_ids")
    source = str(body.get("source") or "").strip()[:60]
    reason = str(body.get("reason") or "").strip()[:ACTION_REASON_MAX_LEN]
    told   = body.get("confirm_auto")

    if not isinstance(ids, list) or not ids or len(ids) > ACTION_BATCH_MAX:
        return jsonify({"error": f"scene_ids must be a list of 1 to {ACTION_BATCH_MAX} scene ids"}), 400
    ids = list(dict.fromkeys(str(i).strip() for i in ids))
    if not all(i.isascii() and i.isdigit() for i in ids):
        return jsonify({"error": "scene_ids must be numeric Stash scene ids"}), 400
    if not source:
        return jsonify({"error": "source is required"}), 400
    if told is not None and not (isinstance(told, dict) and isinstance(told.get("delete_files"), bool)):
        return jsonify({"error": "confirm_auto must be {\"delete_files\": true|false}"}), 400

    def unconfirmed():
        """Caller holds state_lock. The 409 body if auto-approve is on and the user wasn't told so."""
        del_files = bool(settings.get("auto_delete_files"))
        if not settings.get("auto_approve_delete") or (told and told["delete_files"] == del_files):
            return None
        return {"error": "Auto-approve is on: these scenes would be deleted right away. Confirm first.",
                "code": "auto_approve_on", "auto_delete_files": del_files}

    with state_lock:
        refusal = unconfirmed()
    if refusal:
        return jsonify(refusal), 409
    try:
        found = _fetch_scene_summaries(ids)      # network call, outside the lock
    except Exception as exc:
        log.warning("Scene lookup failed for a batch of %d: %s", len(ids), exc)
        return jsonify({"error": "Could not reach Stash to verify the scenes"}), 502

    now, now_ts = _now_iso(), time.time()
    results, new_ids = [], []
    with state_lock:
        refusal = unconfirmed()                  # the setting may have changed meanwhile
        if refusal:
            return jsonify(refusal), 409
        auto = bool(settings.get("auto_approve_delete"))
        open_ids = {a["scene_id"] for a in actions.values()
                    if a["type"] == "delete_scene" and a["status"] in ("pending", "processing")}
        _prune_actions()
        for sid in ids:
            if sid in open_ids:
                results.append({"scene_id": sid, "status": "already_queued"})
                continue
            if sid not in found:
                results.append({"scene_id": sid, "status": "not_found"})
                continue
            rec = {
                "id":           uuid.uuid4().hex[:12],
                "type":         "delete_scene",
                "scene_id":     sid,
                **found[sid],
                "status":       "pending",
                "requested_at": now,
                "requested_ts": now_ts,
                "resolved_at":  None,
                "resolved_ts":  None,
                "delete_file":  None,
                "error":        None,
                "warning":      None,
                "undo_until":    None,
                "undo_until_ts": None,
                "requested_delete_file": None,     # whoever approves decides
                "merge_into":       None,
                "merge_into_title": None,
                # Not a paired device: "plugin:…" is never a valid token.
                "requesters":   [{"token_id": f"plugin:{source}", "device_name": source,
                                  "reason": reason, "requested_at": now}],
            }
            actions[rec["id"]] = rec
            new_ids.append(rec["id"])
            results.append({"scene_id": sid, "status": "queued"})
        _save_actions()

    log.info("%s queued %d scene(s) for deletion%s", source, len(new_ids),
             " [auto-approve on, confirmed]" if auto else "")
    if auto and new_ids:
        _start_batch(new_ids, told["delete_files"])
    return jsonify({"results": results, "auto": auto})


_batch_lock = threading.Lock()   # one batch at a time, so Stash isn't flooded


def _start_batch(action_ids: list, delete_files: bool) -> None:
    threading.Thread(target=_run_batch, args=(action_ids, delete_files),
                     daemon=True, name="batch-delete").start()


def _run_batch(action_ids: list, delete_files: bool) -> None:
    """
    Carry out a confirmed batch one scene at a time. Requests stay pending until their
    turn, so they can still be denied, and turning auto-approve off stops the rest.
    Files are deleted only if that was confirmed and is still switched on.
    """
    global _inflight
    with _inflight_lock:
        _inflight += 1           # an update restart waits for the batch
    try:
        with _batch_lock:
            for action_id in action_ids:
                with state_lock:
                    if not settings.get("auto_approve_delete"):
                        log.info("Auto-approve was turned off; the rest of the batch waits for approval")
                        return
                    a = actions.get(action_id)
                    if not a or a["status"] != "pending":
                        continue
                    a["status"] = "processing"
                    del_files = delete_files and bool(settings.get("auto_delete_files"))
                    _save_actions()
                _run_claimed_action(action_id, "approve", del_files, auto=True)
    finally:
        with _inflight_lock:
            _inflight -= 1


@app.post("/actions/resolve")
@require_admin
def resolve_actions():
    """
    Body: { "ids": ["…", …] | "all", "decision": "approve"|"deny",
            "delete_file": bool }
    Approving a delete_scene calls Stash's sceneDestroy (after shortening
    over-long filenames), then merges into merge_into if the request named one.
    delete_file here is only the default for requests that didn't state an
    intent. Each action is resolved independently; one failure doesn't block
    the rest.
    """
    body        = request.get_json(silent=True) or {}
    ids         = body.get("ids", [])
    decision    = body.get("decision")
    delete_file = bool(body.get("delete_file", False))

    if decision not in ("approve", "deny"):
        return jsonify({"error": "decision must be 'approve' or 'deny'"}), 400

    held = []
    with state_lock:
        if ids == "all":
            targets = [a for a in actions.values() if a["status"] == "pending"]
        elif isinstance(ids, list):
            targets = [actions[i] for i in ids
                       if i in actions and actions[i]["status"] == "pending"]
        else:
            return jsonify({"error": "ids must be a list or 'all'"}), 400
        if decision == "approve":
            # The requesting device can still undo these for a few seconds (task #813).
            now = time.time()
            held = [a["id"] for a in targets if _in_undo_window(a, now)]
            targets = [a for a in targets if a["id"] not in held]
        for a in targets:
            a["status"] = "processing"      # claim so a parallel resolve can't double-run
        _save_actions()
        target_ids = [a["id"] for a in targets]

    results = [_run_claimed_action(i, decision, delete_file) for i in target_ids]
    results += [{"id": i, "status": "pending", "warning": None,
                 "error": "The device can still undo this request; try again in a few seconds."}
                for i in held]
    return jsonify({"results": results})


# ── GraphQL proxy (device-token gated) ───────────────────────────────────────

@app.post("/graphql")
def graphql_proxy():
    token_id = _extract_token()
    if not _validate_token(token_id):
        abort(401, description="Invalid or missing device token.")

    blocked = _disallowed_mutations(request.get_data())
    if blocked:
        with state_lock:
            name = devices.get(token_id, {}).get("device_name", "?")
        log.warning("Blocked mutation(s) %s from device '%s'", blocked, name)
        return jsonify({
            "error": f"Mutation not permitted from devices: {', '.join(blocked)}. "
                     "Destructive actions must be requested via /actions/request.",
        }), 403

    scrapes = _scrape_fields(request.get_data())
    if scrapes and _plugin_settings().get("block_device_lookups"):
        with state_lock:
            name = devices.get(token_id, {}).get("device_name", "?")
        log.info("Refused online look-up %s from device '%s' (block_device_lookups is on)", scrapes, name)
        return jsonify({"error": "Online look-ups from headsets are turned off in the MRStashDeviceAuth "
                                 "plugin settings."}), 403

    headers = {
        "Content-Type": "application/json",
        **({} if not _read_stash_api_key() else {"ApiKey": _read_stash_api_key()}),
    }

    try:
        resp = requests.post(
            STASH_GRAPHQL_URL,
            data=request.get_data(),
            headers=headers,
            timeout=30,
        )
        # Stash answers a bad/missing key with an empty 401, which looks just
        # like a rejected device token to the headset — say which it was.
        if resp.status_code == 401:
            log.warning("Stash rejected the sidecar's API key (key read from %s, set=%s)",
                        STASH_CONFIG_PATH, bool(_read_stash_api_key()))
            return jsonify({"error": "Stash rejected the sidecar's API key. "
                                     "Check the API key in Stash Settings > Security."}), 502
        return (_redact_plugin_secrets(resp.content), resp.status_code, {"Content-Type": "application/json"})
    except requests.exceptions.ConnectionError:
        return jsonify({"error": "Could not reach Stash GraphQL endpoint"}), 502
    except requests.exceptions.Timeout:
        return jsonify({"error": "Stash GraphQL request timed out"}), 504


# ── Stream proxy (device-token gated) ────────────────────────────────────────

_FORWARD_RESPONSE_HEADERS = {
    "Content-Type", "Content-Length", "Content-Range",
    "Accept-Ranges", "Cache-Control", "Last-Modified", "ETag",
}


@app.get("/stream/<scene_id>")
def stream_proxy(scene_id: str):
    token_id = _extract_token()
    if not _validate_token(token_id):
        abort(401, description="Invalid or missing device token.")

    stream_url = _get_scene_stream_url(scene_id)
    if stream_url is None:
        return jsonify({"error": f"Scene {scene_id} not found or not streamable"}), 404

    upstream_headers = {}
    if "Range" in request.headers:
        upstream_headers["Range"] = request.headers["Range"]
    api_key = _read_stash_api_key()
    if api_key:
        upstream_headers["ApiKey"] = api_key

    try:
        upstream = requests.get(
            stream_url,
            headers=upstream_headers,
            stream=True,
            timeout=(5, None),
        )
    except requests.exceptions.ConnectionError:
        return jsonify({"error": "Could not reach Stash stream endpoint"}), 502

    response_headers = {
        k: v for k, v in upstream.headers.items()
        if k in _FORWARD_RESPONSE_HEADERS
    }
    response_headers.setdefault("Accept-Ranges", "bytes")

    def generate():
        try:
            for chunk in upstream.iter_content(chunk_size=STREAM_CHUNK_SIZE):
                if chunk:
                    yield chunk
        finally:
            upstream.close()

    return Response(
        stream_with_context(generate()),
        status=upstream.status_code,
        headers=response_headers,
    )


@app.get("/screenshot/<scene_id>")
def screenshot_proxy(scene_id: str):
    token_id = _extract_token()
    if not _validate_token(token_id):
        abort(401, description="Invalid or missing device token.")

    screenshot_url = f"{STASH_BASE}/scene/{scene_id}/screenshot"
    upstream_headers = {}
    api_key = _read_stash_api_key()
    if api_key:
        upstream_headers["ApiKey"] = api_key

    t = request.args.get("t")
    if t:
        screenshot_url += f"?t={t}"

    max_w = request.args.get("width", type=int)

    try:
        upstream = requests.get(
            screenshot_url,
            headers=upstream_headers,
            stream=not max_w,
            timeout=(5, 30),
        )
    except requests.exceptions.ConnectionError:
        return jsonify({"error": "Could not reach Stash screenshot endpoint"}), 502

    if max_w and upstream.status_code == 200 and HAS_PILLOW:
        try:
            import io as _io
            img = Image.open(_io.BytesIO(upstream.content))
            if img.width > max_w:
                ratio  = max_w / img.width
                new_h  = int(img.height * ratio)
                img    = img.resize((max_w, new_h), Image.LANCZOS)
            buf = _io.BytesIO()
            img.save(buf, format="JPEG", quality=85)
            buf.seek(0)
            data = buf.read()
            return Response(
                data,
                status=200,
                headers={
                    "Content-Type":   "image/jpeg",
                    "Content-Length": str(len(data)),
                    "Cache-Control":  upstream.headers.get("Cache-Control", "max-age=3600"),
                },
            )
        except Exception as exc:
            log.warning("Resize failed for scene %s: %s — sending original", scene_id, exc)

    _SCREENSHOT_FORWARD_HEADERS = {
        "Content-Type", "Content-Length", "Cache-Control",
        "Last-Modified", "ETag",
    }
    response_headers = {
        k: v for k, v in upstream.headers.items()
        if k in _SCREENSHOT_FORWARD_HEADERS
    }

    def generate():
        try:
            for chunk in upstream.iter_content(chunk_size=STREAM_CHUNK_SIZE):
                if chunk:
                    yield chunk
        finally:
            upstream.close()

    return Response(
        stream_with_context(generate()),
        status=upstream.status_code,
        headers=response_headers,
    )

@app.get("/preview/<scene_id>")
def preview_proxy(scene_id: str):
    token_id = _extract_token()
    if not _validate_token(token_id):
        abort(401, description="Invalid or missing device token.")

    preview_url = _get_scene_preview_url(scene_id)
    if preview_url is None:
        # 404 without a body so the client can quietly fall back to the still
        return ("", 404)

    upstream_headers = {}
    if "Range" in request.headers:
        upstream_headers["Range"] = request.headers["Range"]
    api_key = _read_stash_api_key()
    if api_key:
        upstream_headers["ApiKey"] = api_key

    try:
        upstream = requests.get(
            preview_url,
            headers=upstream_headers,
            stream=True,
            timeout=(5, None),
        )
    except requests.exceptions.ConnectionError:
        return jsonify({"error": "Could not reach Stash preview endpoint"}), 502

    response_headers = {
        k: v for k, v in upstream.headers.items()
        if k in _FORWARD_RESPONSE_HEADERS
    }
    response_headers.setdefault("Accept-Ranges", "bytes")
    # Previews are immutable per scene/regen — let the client cache aggressively
    response_headers.setdefault("Cache-Control", "max-age=86400")

    def generate():
        try:
            for chunk in upstream.iter_content(chunk_size=STREAM_CHUNK_SIZE):
                if chunk:
                    yield chunk
        finally:
            upstream.close()

    return Response(
        stream_with_context(generate()),
        status=upstream.status_code,
        headers=response_headers,
    )


# ── Scrubber thumbnails (Stash's sprite sheet + WebVTT) ───────────────────────
# Read-only, device-token gated like /screenshot. Both answer 404 with no body
# when Stash hasn't generated the scene's sprites, so a client can just skip
# hover thumbnails.

_SCENE_ID_RE = re.compile(r"^\d+$")
# A cue payload: "<sprite url>#xywh=x,y,w,h". Stash writes the sprite's file
# name (relative to the VTT) or a full URL; either way it points at Stash.
_VTT_SPRITE_RE = re.compile(r"^[^\s#]*(#xywh=\d+,\d+,\d+,\d+)(?=[ \t]*\r?$)", re.M)


def _stash_scrubber_get(scene_id: str, kind: str):
    """GET Stash's /scene/<id>/vtt/<kind>. Returns (response, None) when Stash
    has it, else (None, flask response) for 401/404/502."""
    if not _validate_token(_extract_token()):
        abort(401, description="Invalid or missing device token.")
    if not _SCENE_ID_RE.match(scene_id):
        return None, ("", 404)
    upstream_headers = {}
    api_key = _read_stash_api_key()
    if api_key:
        upstream_headers["ApiKey"] = api_key
    try:
        upstream = requests.get(
            f"{STASH_BASE}/scene/{scene_id}/vtt/{kind}",
            headers=upstream_headers,
            stream=(kind == "sprite"),
            timeout=(5, 30),
        )
    except requests.exceptions.RequestException:
        return None, (jsonify({"error": f"Could not reach Stash {kind} endpoint"}), 502)
    if upstream.status_code != 200:
        upstream.close()
        # Missing sprites are a plain 404 from Stash; anything else (Stash down,
        # auth trouble) is reported as such rather than as "not generated".
        if upstream.status_code == 404:
            return None, ("", 404)
        return None, (jsonify({"error": f"Stash {kind} endpoint answered {upstream.status_code}"}), 502)
    return upstream, None


def _rewrite_vtt(text: str, scene_id: str, token_qs: str = "") -> str:
    """Point every cue's sprite reference at this sidecar's /sprite/<id>."""
    target = f"/sprite/{scene_id}{token_qs}"
    return _VTT_SPRITE_RE.sub(lambda m: target + m.group(1), text)


@app.get("/vtt/<scene_id>")
def vtt_proxy(scene_id: str):
    upstream, err = _stash_scrubber_get(scene_id, "thumbs")
    if err is not None:
        return err
    try:
        text = upstream.content.decode("utf-8", errors="replace")
    finally:
        upstream.close()
    if not text.lstrip("﻿").startswith("WEBVTT"):
        return ("", 404)
    # A client that authenticates with ?token= (an <img>/CSS background can't
    # send headers) gets the same token on the sprite URL; header clients don't.
    token_qs = ""
    if request.args.get("token", "").strip():
        token_qs = "?" + urlencode({"token": request.args["token"].strip()})
    data = _rewrite_vtt(text, scene_id, token_qs).encode("utf-8")
    headers = {"Content-Type": "text/vtt; charset=utf-8", "Cache-Control": "max-age=3600"}
    return Response(data, status=200, headers=headers)


@app.get("/sprite/<scene_id>")
def sprite_proxy(scene_id: str):
    upstream, err = _stash_scrubber_get(scene_id, "sprite")
    if err is not None:
        return err
    response_headers = {
        k: v for k, v in upstream.headers.items()
        if k in {"Content-Type", "Content-Length", "Cache-Control", "Last-Modified", "ETag"}
    }
    response_headers.setdefault("Content-Type", "image/jpeg")
    response_headers.setdefault("Cache-Control", "max-age=3600")

    def generate():
        try:
            for chunk in upstream.iter_content(chunk_size=STREAM_CHUNK_SIZE):
                if chunk:
                    yield chunk
        finally:
            upstream.close()

    return Response(stream_with_context(generate()), status=200, headers=response_headers)

# ---------------------------------------------------------------------------
# PID management
# ---------------------------------------------------------------------------

def _write_pid() -> None:
    PID_FILE.write_text(str(os.getpid()))


def _remove_pid() -> None:
    # Only our own: during an update handoff the replacement may already
    # have written its PID by the time this process exits.
    try:
        if int(PID_FILE.read_text().strip()) != os.getpid():
            return
    except (OSError, ValueError):
        pass
    PID_FILE.unlink(missing_ok=True)


def _pid_is_running(pid: int) -> bool:
    if sys.platform == "win32":
        import ctypes
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        handle = ctypes.windll.kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if handle:
            ctypes.windll.kernel32.CloseHandle(handle)
            return True
        return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True

def _pid_is_sidecar(pid: int):
    """True/False if we can tell whether `pid` is this script, None if we can't.

    PIDs get reused: in Docker they are small, and /tmp (where the PID file
    lives) survives a container restart, so after a restart the stale PID
    often belongs to some unrelated process. Only Linux (/proc) can tell.
    """
    try:
        cmdline = Path(f"/proc/{pid}/cmdline").read_bytes().decode(errors="replace")
        return "MRStashDeviceAuth_sidecar" in cmdline
    except FileNotFoundError:
        return False if Path("/proc/self").exists() else None
    except OSError:
        return None


def _health(port: int):
    """/health body of a sidecar answering on this port, else None."""
    try:
        resp = requests.get(f"http://127.0.0.1:{port}/health", timeout=2)
        body = resp.json() if resp.ok else {}
        if body.get("status") == "ok":
            return body
    except Exception:
        pass
    return None


def _health_pid(port: int):
    """PID reported by a sidecar answering /health on this port, else None."""
    body = _health(port)
    return body.get("pid", "?") if body is not None else None


def _terminate(pid: int) -> None:
    """SIGTERM, then SIGKILL if it hasn't exited after 5 s."""
    try:
        os.kill(pid, signal.SIGTERM)
        for _ in range(10):
            time.sleep(0.5)
            if not _pid_is_running(pid):
                return
        os.kill(pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError, OSError) as exc:
        log.warning("Could not terminate PID %d: %s", pid, exc)


def _replace_outdated(port: int, body: dict) -> bool:
    """Stop a healthy sidecar that runs different code from this file.

    Returns True if it was stopped and the port is free for a new one.
    Sidecars from before this check report no "code" and count as outdated.
    """
    pid = body.get("pid")
    log.info("Sidecar on :%d (PID %s) runs code %s (version %s); this file is %s (version %s). "
             "Replacing it.", port, pid, body.get("code", "unknown"), body.get("version", "?"),
             CODE_HASH, PLUGIN_VERSION)
    if not isinstance(pid, int) or pid == os.getpid():
        log.warning("It did not report a usable PID; leaving it running.")
        return False
    if _pid_is_sidecar(pid) is False:
        # Answering on our port with our /health, so it is a sidecar, but the
        # PID is from another PID namespace (e.g. outside this container).
        log.warning("PID %d is not visible as the sidecar from here; leaving it running.", pid)
        return False
    _terminate(pid)
    for _ in range(20):
        if _health(port) is None:
            return True
        time.sleep(0.5)
    log.warning("Old sidecar still answering on :%d after termination.", port)
    return False


def _check_already_running(port: int) -> bool:
    """True only if a sidecar running this same code is answering on `port`.

    A live PID in the PID file is not proof: it may be a reused PID, or a
    sidecar that is hung. A healthy sidecar running older code (the plugin
    was updated under it) is replaced. Clears whatever is in the way and
    returns False when a new sidecar should be started.
    """
    body = _health(port)
    if body is not None:
        if body.get("code") == CODE_HASH:
            log.info("Sidecar already running and up to date on :%d (PID %s). Exiting.",
                     port, body.get("pid", "?"))
            return True
        if not _replace_outdated(port, body):
            return True          # couldn't replace it; don't fight over the port
        PID_FILE.unlink(missing_ok=True)
        return False

    try:
        pid = int(PID_FILE.read_text().strip())
    except (FileNotFoundError, ValueError):
        PID_FILE.unlink(missing_ok=True)
        return False
    if pid == os.getpid() or not _pid_is_running(pid):
        PID_FILE.unlink(missing_ok=True)
        return False

    ours = _pid_is_sidecar(pid)
    if ours is False:
        log.warning("Stale PID file: PID %d is not the sidecar (PID reused). Ignoring it.", pid)
        PID_FILE.unlink(missing_ok=True)
        return False

    # Ours (or can't tell): it may still be starting up, so give it a moment.
    for _ in range(5):
        time.sleep(1)
        if _health_pid(port) is not None:
            log.info("Sidecar PID %d came up on :%d. Exiting.", pid, port)
            return True

    if ours:
        log.warning("Sidecar PID %d is not answering on :%d. Terminating it.", pid, port)
        _terminate(pid)
    else:
        log.warning("PID %d is alive but not answering on :%d, and this OS can't tell "
                    "whether it is the sidecar. Starting a new one anyway.", pid, port)
    PID_FILE.unlink(missing_ok=True)
    return False

# ---------------------------------------------------------------------------
# Plugin-update watcher
# ---------------------------------------------------------------------------

_restart_for_update = threading.Event()


def _watch_for_update(server) -> None:
    """Restart into the new code when the plugin is updated under us.

    Polls this file. A change must be stable across two polls (the update
    may still be writing it) and must compile (a broken update keeps the old
    code serving). Then waits until no request is in flight, up to
    UPDATE_MAX_WAIT, and stops the server; main() starts the replacement.
    """
    import py_compile

    def stat():
        try:
            st = SELF_FILE.stat()
            return st.st_mtime_ns, st.st_size
        except OSError:
            return None            # mid-replace: file briefly missing

    seen = stat()
    candidate = None               # hash seen once, waiting to be confirmed
    while True:
        time.sleep(UPDATE_CHECK_SECONDS)
        now = stat()
        if now is None or (now == seen and candidate is None):
            continue
        seen = now
        try:
            new_hash = _file_hash(SELF_FILE)
        except OSError:
            continue
        if new_hash == CODE_HASH:
            candidate = None
            continue
        if new_hash != candidate:
            candidate = new_hash   # confirm on the next poll
            continue
        try:
            py_compile.compile(str(SELF_FILE), doraise=True,
                               cfile=os.path.join(tempfile.gettempdir(), "stashvr_sidecar_check.pyc"))
        except py_compile.PyCompileError as exc:
            log.error("Plugin file changed to %s but does not compile; staying on %s. %s",
                      new_hash, CODE_HASH, exc)
            candidate = None
            continue

        log.info("Plugin updated on disk (%s -> %s). Restarting when idle.", CODE_HASH, new_hash)
        deadline = time.monotonic() + UPDATE_MAX_WAIT
        while _inflight > 0 and time.monotonic() < deadline:
            time.sleep(1)
        if _inflight > 0:
            log.warning("Still %d request(s) in flight after %d s; restarting anyway.",
                        _inflight, UPDATE_MAX_WAIT)
        _restart_for_update.set()
        server.shutdown()          # makes serve_forever() return in main()
        return

# ---------------------------------------------------------------------------
# Config from Stash's stdin JSON
# ---------------------------------------------------------------------------

def _get_port(stash_input: dict) -> int:
    try:
        return int(
            stash_input.get("args", {})
            .get("settings", {})
            .get("sidecar_port", DEFAULT_PORT)
        )
    except (TypeError, ValueError):
        return DEFAULT_PORT


def _get_stash_base(stash_input: dict) -> str:
    conn = stash_input.get("server_connection", {})
    scheme = conn.get("Scheme", "http")
    host   = conn.get("Host", "0.0.0.0")
    port   = conn.get("Port", 9999)
    if host in ("0.0.0.0", ""):
        host = "localhost"
    return f"{scheme}://{host}:{port}"


def _find_stash_config() -> Path:
    """Stash's config.yml when Stash didn't tell us (--autostart)."""
    for var in ("STASH_CONFIG", "STASH_CONFIG_FILE"):   # ours, Stash's own (set in its image)
        if os.environ.get(var):
            return Path(os.environ[var])
    # Normally <config dir>/plugins/[<source>/]MRStashDeviceAuth
    for folder in list(PLUGIN_DIR.parents)[:4]:
        if (folder / "config.yml").is_file():
            return folder / "config.yml"
    return _default_stash_config_path()


def _autostart_input():
    """
    What Stash would send a task on stdin, worked out from its config file, for
    a start from outside Stash. None if the plugin is turned off in Stash.
    """
    path = _find_stash_config()
    cfg = {}
    try:
        loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
        cfg = loaded if isinstance(loaded, dict) else {}
    except Exception as exc:
        log.warning("Could not read Stash config %s: %s. Using the defaults.", path, exc)

    plugins = cfg.get("plugins")
    disabled = (plugins.get("disabled") if isinstance(plugins, dict) else None) or []
    if PLUGIN_ID in disabled:
        return None

    # Same order as Stash: environment, then config file, then default.
    try:
        port = int(os.environ.get("STASH_PORT") or cfg.get("port") or 9999)
    except (TypeError, ValueError):
        port = 9999
    cert = cfg.get("ssl_cert_path") or (path.parent / "stash.crt").is_file()
    key  = cfg.get("ssl_key_path") or (path.parent / "stash.key").is_file()
    return {"server_connection": {
        "Scheme": "https" if cert and key else "http",
        "Host":   os.environ.get("STASH_HOST") or cfg.get("host") or "0.0.0.0",
        "Port":   port,
        "Dir":    str(path.parent.absolute()),
    }}


def _wait_for_stash(timeout: float = 600) -> bool:
    """Wait until Stash answers and its database is ready (we may start before it)."""
    deadline = time.monotonic() + timeout
    while True:
        try:
            data = _stash_gql("{ systemStatus { status } }", {}, timeout=5).get("data") or {}
            if (data.get("systemStatus") or {}).get("status") == "OK":
                return True
        except Exception:
            pass
        if time.monotonic() >= deadline:
            return False
        time.sleep(2)


def _resume_undo_windows() -> None:
    """
    Delete requests whose undo window was running when we stopped: auto-approve
    them once it ends (at once if it already has), but not before Stash is up.
    """
    waiting = [a["id"] for a in list(actions.values())
               if a["status"] == "pending" and a.get("undo_until_ts")]
    if not waiting:
        return
    if not _wait_for_stash():
        log.warning("Stash did not answer; delete requests waiting for auto-approve may fail.")
    for action_id in waiting:
        a = actions.get(action_id)
        if a and a["status"] == "pending":
            _schedule_after_undo_window(action_id, a["undo_until_ts"] - time.time())


def _claim_port(port: int):
    """
    The listening server, or None if another process has the port. Done before
    any state is touched, so of two sidecars started together one just exits.
    """
    from werkzeug.serving import ThreadedWSGIServer
    # On Windows SO_REUSEADDR would let two processes listen on one port.
    ThreadedWSGIServer.allow_reuse_address = sys.platform != "win32"
    try:
        return ThreadedWSGIServer("0.0.0.0", port, app)
    except (OSError, SystemExit) as exc:   # werkzeug exits when the address is in use
        body = _health(port)
        if body is not None:
            log.info("Another sidecar (PID %s) already has :%d. Exiting.", body.get("pid", "?"), port)
        else:
            log.error("FAILED to bind port %d: %s", port, exc)
        return None


def _spawn_detached_child(stash_input: dict) -> None:
    """
    Re-launch this script as a fully detached background process that will
    outlive the current (Stash-invoked) process, on both Windows and Unix.
    The original stdin JSON from Stash is handed off via a temp file, since
    a freshly spawned subprocess can't read the parent's already-consumed stdin.
    """
    config_file = Path(tempfile.gettempdir()) / f"mrstash_sidecar_input_{os.getpid()}_{uuid.uuid4().hex[:8]}.json"
    config_file.write_text(json.dumps(stash_input))

    cmd = [sys.executable, str(Path(__file__).resolve()), "--child", "--config-file", str(config_file)]
    kwargs = {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "close_fds": True,
    }
    if sys.platform == "win32":
        DETACHED_PROCESS = 0x00000008
        CREATE_NEW_PROCESS_GROUP = 0x00000200
        kwargs["creationflags"] = DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
    else:
        kwargs["start_new_session"] = True  # equivalent of setsid — detaches from controlling terminal

    subprocess.Popen(cmd, **kwargs)

# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def main():
    global STASH_BASE, STASH_GRAPHQL_URL, STASH_CONFIG_PATH, ADMIN_SECRET, devices

    is_child = "--child" in sys.argv

    if is_child:
        # This is the detached background process — read the config that
        # the parent invocation cached for us, since our own stdin is empty.
        stash_input = {}
        try:
            idx = sys.argv.index("--config-file")
            config_path = Path(sys.argv[idx + 1])
            stash_input = json.loads(config_path.read_text())
        except Exception as exc:
            log.warning("Could not read cached config: %s", exc)
        finally:
            try:
                config_path.unlink(missing_ok=True)
            except Exception:
                pass

        # We have no console once detached — log to file instead.
        file_handler = logging.FileHandler(LOG_FILE)
        file_handler.setFormatter(logging.Formatter(
            "[MRStashDeviceAuth] %(asctime)s %(levelname)s %(message)s",
            "%Y-%m-%d %H:%M:%S",
        ))
        log.addHandler(file_handler)
    else:
        # Initial invocation. From Stash: read the one-shot JSON config off stdin.
        autostart = "--autostart" in sys.argv
        try:
            stash_input_fd = sys.stdin.fileno()
            raw = b"" if autostart else os.read(stash_input_fd, 65536)
            stash_input = json.loads(raw) if raw.strip() else {}
        except Exception:
            stash_input = {}
        finally:
            devnull = open(os.devnull, 'r')
            os.dup2(devnull.fileno(), 0)
            sys.stdin = devnull

        if autostart:            # started next to Stash, not by it
            stash_input = _autostart_input()
            if stash_input is None:
                log.info("The plugin is turned off in Stash. Not starting the sidecar.")
                sys.exit(0)

        if _check_already_running(_get_port(stash_input)):
            sys.exit(0)

        log.info("Spawning detached sidecar process…")
        _spawn_detached_child(stash_input)
        log.info("Detached process launched — this task invocation is done.")
        sys.exit(0)

    # --- Everything below this point runs only inside the detached child ---

    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: sys.exit(0))

    port = _get_port(stash_input)
    server = _claim_port(port)
    if server is None:
        sys.exit(1)
    _write_pid()
    atexit.register(_remove_pid)
    log.info("Starting MRStashDeviceAuth sidecar on :%d (PID %d)", port, os.getpid())

    STASH_BASE = _get_stash_base(stash_input)
    STASH_GRAPHQL_URL = f"{STASH_BASE}/graphql"
    log.info("Stash internal URL: %s", STASH_BASE)

    # Stash passes its config directory; prefer it over the /root/.stash guess
    stash_dir = stash_input.get("server_connection", {}).get("Dir")
    if stash_dir and "STASH_CONFIG" not in os.environ:
        STASH_CONFIG_PATH = Path(stash_dir) / "config.yml"
    log.info("Stash config: %s", STASH_CONFIG_PATH)

    ADMIN_SECRET = _load_or_create_admin_secret()
    log.info("Admin secret loaded (len=%d)", len(ADMIN_SECRET))

    devices = _load_devices()
    actions.update(_load_actions())
    settings.update(_load_settings())
    log.info("Loaded %d device(s), %d action(s) (%d pending)", len(devices), len(actions),
             sum(1 for a in actions.values() if a["status"] == "pending"))
    log.info("Settings: %s", ", ".join(f"{k}={'on' if v else 'off'}" for k, v in settings.items()))
    threading.Thread(target=_resume_undo_windows, daemon=True, name="resume-undo").start()

    try:
        log.info("Sidecar listening on %s:%d (version %s, code %s)",
                 *server.server_address, PLUGIN_VERSION, CODE_HASH)
        threading.Thread(target=_watch_for_update, args=(server,), daemon=True,
                         name="update-watcher").start()
        server.serve_forever()
        if _restart_for_update.is_set():
            server.server_close()  # free the port before the new process binds it
            log.info("Sidecar PID %d handing over to the updated code.", os.getpid())
            _spawn_detached_child(stash_input)
            return
    except SystemExit:
        log.info("Sidecar PID %d shutting down.", os.getpid())
        raise
    except BaseException as exc:
        log.error("Unexpected error starting Flask: %s", exc, exc_info=True)
        raise

if __name__ == "__main__":
    main()
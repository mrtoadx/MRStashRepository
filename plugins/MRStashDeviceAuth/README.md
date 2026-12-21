# MRStashDeviceAuth

A Stash plugin that lets VR headsets (Meta Quest, etc.) authenticate against
your Stash library without ever receiving your raw API key. It pairs devices
with a short-lived numeric code and then issues UUID device tokens used to
proxy both GraphQL metadata and video streams.

---

## Architecture

```
VR Headset (Quest)             Raspberry Pi (Docker / OMV)
──────────────────             ───────────────────────────
Unity VideoPlayer.url  ──────▶  :9997/stream/<id>?token=<t>  ┐
Unity HttpClient       ──────▶  :9997/graphql                 ├─ Sidecar (Flask)
Pairing UI             ──────▶  :9997/pair                    ┘
                                        │ injects real ApiKey
                                        ▼
                                :9999/graphql  (Stash)
                                :9999/scene/<id>/stream
```

- Port **9999** — Stash itself (never exposed to headset directly)
- Port **9997** — MRStashDeviceAuth sidecar (headset talks to this)

---

## Install

### 1. SSH into your Pi and clone the repo into Stash's plugins folder

```bash
# Find your plugins folder (look for the volume mapped to /root/.stash)
docker inspect stash | grep -A2 Mounts

# Clone — adjust the path to match your volume mount
cd /your/appdata/stash/plugins
git clone https://github.com/mrtoadx/MRStashDeviceAuth
```

The folder must be named `MRStashDeviceAuth` and contain all three plugin files.

### 2. Install Python dependencies inside the container

```bash
docker exec stash pip3 install flask requests pyyaml --break-system-packages
```

> **Tip:** Add this to a startup script or a Docker entrypoint if you want it
> to survive container rebuilds. Alternatively pin the packages in a custom
> `Dockerfile` that extends `stashapp/stash`.

### 3. Expose port 9997 in your compose file

Add `- "9997:9997"` to the `ports:` section of your Stash service.
See `docker-compose.example.yml` for a complete example.

Restart the container:
```bash
docker compose up -d stash
```

### 4. Reload plugins in Stash

Settings → Plugins → **Reload plugins**

The **Device Auth** page will appear in the sidebar. Navigate to it — the
sidecar starts automatically.

---

## Update

```bash
cd /your/appdata/stash/plugins/MRStashDeviceAuth
git pull
```

Then in Stash: Settings → Plugins → **Reload plugins**.

If the sidecar is running it will keep serving until the next Stash restart or
until you trigger **Start Sidecar** manually, which replaces the old process.

---

## Pairing a device (Meta Quest)

1. From Unity, call `POST http://<pi-ip>:9997/pair`
   ```json
   { "device_name": "Quest 3" }
   ```
   Response: `{ "code": "483921", "expires_in": 300 }`

2. Open `http://<pi-ip>:9997` in a browser **or** navigate to Device Auth in
   Stash — click **Approve** next to the 6-digit code.

3. The API returns a UUID device token:
   ```json
   { "token": "f47ac10b-58cc-...", "device_name": "Quest 3" }
   ```
   Store this token on the headset (PlayerPrefs, etc.).

### Approving from your phone (MR Stash for iPhone)

A paired device can approve pairing requests too, once you allow it: in
Stash, **Device Auth → Devices**, tick **Can approve pairings** on that
device's card (off by default; only the Stash UI can turn it on). The MR Stash
iPhone app then notifies you when a headset asks to pair. Tapping the
notification only opens the app on the request (device name, code, when and
from which address it asked); you approve or deny it there. Devices approved
this way show **Approved by <device>** in the list.

The app reads `GET /approvals` (a long-poll: pass the `seq` from the last
answer as `since` and `wait=25`, and the sidecar answers as soon as a request
appears or is resolved) and sends `POST /approvals/approve` or
`/approvals/deny` with `{"code": "483921"}`, all with its device token.
Without the switch `/approvals` answers `{"allowed": false}` and the other two
answer 403.

You can also approve a code in Stash itself from the phone's browser (the
pairing screen's **Open Stash in browser** link). On a phone held upright Stash
puts its navbar at the bottom of the screen: with MRStashHub, tap the MRStash
logo there and the menu opens upwards (MRStashHub 1.0.1 or later; 1.0.0 opened
it below the screen, so no entries showed). The Device Auth window fits phone
screens from 0.11.1: the code and its Approve / Deny buttons wrap onto their own
line.

---

## Unity 6 Integration

### GraphQL metadata
```csharp
var request = new HttpRequestMessage(HttpMethod.Post,
    $"http://{piHost}:9997/graphql");
request.Headers.Authorization =
    new AuthenticationHeaderValue("Bearer", deviceToken);
request.Content = new StringContent(
    JsonConvert.SerializeObject(new { query = "{ findScenes { scenes { id title } } }" }),
    Encoding.UTF8, "application/json");
var response = await httpClient.SendAsync(request);
```

### Video stream (VideoPlayer)
```csharp
// Token goes in the query string — VideoPlayer cannot set custom headers
// on the underlying native stream request.
videoPlayer.url = $"http://{piHost}:9997/stream/{sceneId}?token={deviceToken}";
videoPlayer.Play();
```

**Why query string for the stream?**
Unity 6's `VideoPlayer` hands the URL directly to Android's ExoPlayer for
hardware-accelerated decoding. There is no API surface to inject headers
before ExoPlayer opens the connection. The sidecar accepts the token as
`?token=` on `/stream/*` (and as `Authorization: Bearer` on `/graphql`).

**Seek / scrub support:**
ExoPlayer automatically issues HTTP `Range` requests when the user seeks.
The sidecar forwards `Range` headers and mirrors `206 Partial Content`
responses from Stash, so scrubbing works out of the box.

**Supported formats:**
Unity 6 VideoPlayer on Android (Quest) supports H.264/H.265 MP4, MKV, and
WebM. Stash streams the original file — if Stash's transcoder is enabled,
it will also transcode on the fly. HLS/m3u8 is **not** supported by Unity's
built-in VideoPlayer without a third-party plugin (AVPro Video, HISPlayer).

---

## Sidecar endpoints quick reference

| Method | Path | Auth | Description |
|--------|------|------|-------------|
| GET | `/health` | none | Liveness check |
| POST | `/pair` | none | Request pairing code |
| POST | `/pair/approve` | none (localhost UI) | Approve a code |
| POST | `/pair/deny` | none (localhost UI) | Deny a code |
| GET | `/pending` | none | List pending codes |
| GET | `/devices` | none | List paired devices |
| POST | `/devices/approver` | admin | Let a device approve pairings `{token_id, can_approve}` |
| GET | `/approvals` | Bearer token | Pending pairing requests, for a device with **Can approve pairings** (long-poll with `since`/`wait`) |
| POST | `/approvals/approve` | Bearer token | Approve a pairing code from that device |
| POST | `/approvals/deny` | Bearer token | Deny a pairing code from that device |
| POST | `/revoke` | none | Revoke a device token |
| POST | `/graphql` | Bearer token | Authenticated GraphQL proxy |
| GET | `/stream/<id>` | ?token= | Authenticated stream proxy |
| GET | `/vtt/<id>` | Bearer token or ?token= | Stash's scrubber WebVTT (`/scene/<id>/vtt/thumbs`) with each cue's sprite pointed at the sidecar's `/sprite/<id>` (plus `?token=` if the VTT was fetched with one); 404 when Stash hasn't generated sprites |
| GET | `/sprite/<id>` | Bearer token or ?token= | Stash's scrubber sprite sheet (`/scene/<id>/vtt/sprite`); 404 when not generated |
| POST | `/actions/request` | Bearer token | Queue a request for the admin: `{type: "delete_scene", scene_id, delete_file?, merge_into?, reason?, undo_seconds?}` or `{type: "update_scene", scene_id, edit}` |
| GET | `/actions/mine` | Bearer token | This device's requests and their status (`?scene_id=` to filter) |
| POST | `/actions/cancel` | Bearer token | Withdraw this device's pending request `{id}` |
| GET | `/` | none | Approval / management UI |
| GET | `/plugins` | Bearer token | MRStash plugins the headset can drive (`enabled: false` unless **Plugin tools for headsets** is on) |
| POST | `/plugins/run` | Bearer token | Start an allowlisted MRStash plugin task `{plugin, task, args}` → `{job_id}` |
| GET | `/plugins/<id>/assets/<file>` | Bearer token | A plugin task's report file (e.g. `audit.json`, `sanitize_report.json`) |
| POST | `/plugins/<id>/folder-rules` | Bearer token | Save the Folder Tags rules of `MRStashSanitize` or `MRStashSourcerer` (`/plugins/sanitize/folder-rules` still works) |
| GET | `/plugins/MRStashSourcerer/civitai-key` | Bearer token | `{saved}`: whether Sourcerer has a Civitai API key (never the key) |
| POST | `/plugins/MRStashSourcerer/civitai-key` | Bearer token | Save Sourcerer's Civitai API key `{key}`, or remove it `{clear: true}` → `{saved}` |

---

## MR Stash plugin tools (headset)

The MR Stash button in the headset's Stash Browser opens tools for the other
MRStash plugins: Filename Sanitizer (MRStashSanitize, with its Folder Tags),
VR Tagger (MRStashVRTagger), Duplicate Manager, Transcode and Sourcerer
(MRStashSourcerer; the phone apps use it). The headset
doesn't do the work itself. It asks the sidecar to start the plugin's own task
(`runPluginTask`) and reads the report the task writes to the plugin's
`assets/` folder, as the plugin's page in Stash does. Install the plugins in
Stash as usual.

This is **off by default**. Turn on **Device Auth → Settings → Plugin tools
for headsets** in Stash. While it is on:

- `/plugins/run` starts only the tasks listed in `PLUGIN_TOOLS` in
  `MRStashDeviceAuth_sidecar.py`, with only the listed arguments. The headset
  always transcodes to a new file (`copy_to_new` is forced on); it never
  overwrites an original. Transcode Scene also takes `container=mp4`
  (MRStashTranscode 1.5.0+), which the iPhone app sends to turn a file iOS
  can't play into an iOS-compatible `.mp4`.
- `/graphql` also accepts `tagCreate`, `bulkSceneUpdate`, `bulkImageUpdate` and
  `bulkGalleryUpdate` from paired devices (`PLUGIN_TOOL_MUTATIONS`). The
  plugins' own UIs use these to create tags and tag everything under a folder.
- Applying the Filename Sanitizer renames and moves files on disk.
- **Sourcerer (MRStashSourcerer 2.4.0+, sidecar 0.12.0):** Civitai Info
  (preview/apply), its Folder Tags rules, *Look up Civitai metadata* and the
  Civitai collection sync (list the account's collections, add/remove/re-check
  one with its folder and limit, sync once, start/stop the keeps-running sync,
  status) are allowlisted with their report files. *Import from Civitai
  Collection Sync* is not: it reads arbitrary server paths, so it stays in
  Sourcerer's window in Stash. A collection's folder must be inside a Stash
  library folder; Sourcerer refuses any other.
- **LewdGen reads Sourcerer's recipes (MRStashSourcerer 2.7.0+, sidecar
  0.12.1, task #692):** `GET /plugins/MRStashSourcerer/assets/civitai_recipes.json`
  passes on the generation recipes (prompt, checkpoint, LoRAs and weights,
  settings) Sourcerer exports from its Civitai sidecars. LewdGen, paired like a
  headset, imports them as known-good recipes. It needs **Plugin tools for
  headsets** on, like every `/plugins/` path, and only reads: it runs no task.
- **The Civitai API key is write-only for devices.** The phone apps save it with
  `POST /plugins/MRStashSourcerer/civitai-key` (merged into Sourcerer's
  settings) and only ever get `{saved: true|false}` back. The sidecar doesn't log
  it. Every `/graphql` answer has secret plugin settings (`SECRET_PLUGIN_SETTINGS`,
  for now Sourcerer's `civitai_api_key`) replaced by `********`, so a paired
  device reading `configuration { plugins }` sees only that a key is set. Anyone
  logged in to Stash's own web UI can still read it there (Sourcerer's README
  says so).

---

## Delete requests and their undo window

Paired devices never delete anything themselves: a delete is a `delete_scene`
request in the sidecar's queue (`actions.json`), which an admin approves or
denies in **Device Auth → Actions**, or which runs at once when **Auto-approve
delete requests** is on.

Since 0.14.0 a request can carry `undo_seconds` (up to 60). The MR Stash iPhone
app's Play **delete mode** (a downvote asks to delete the scene, with an Undo
button for a few seconds) sends it. Until that window ends the request stays
**pending** whatever the settings: auto-approve waits for the end of the window
(also after a sidecar restart), and **Approve** in Stash skips it with "The
device can still undo this request", so the device's `POST /actions/cancel`
always works within the window. Deny works at any time. The device's view of the
request has `undo_until` (ISO time, empty when there is no window). An older
sidecar ignores `undo_seconds` and, with auto-approve on, deletes at once; the
app checks for 0.14.0 before it sends one.

## Tests

```
pip install flask requests pyyaml     # or run them in python:3.12-slim
python3 -m unittest discover -s tests
```

`tests/test_undo_window.py` covers delete requests with an undo window (pending
and cancellable with auto-approve on, run after the window, skipped by an admin's
approve, bad values refused).

`tests/test_sourcerer_tools.py` fakes Stash and covers the Sourcerer allowlist
(sync tasks run, the import and unknown arguments are refused, which report files
can be read), Sourcerer's folder rules, the Civitai key endpoint (saved/cleared and
merged with the other settings, never echoed, junk refused, needs a token and
plugin tools) and the masking of the key in `/graphql` answers (aliases, an empty
key, other answers passed through byte for byte).

---

## Troubleshooting

**Sidecar won't start**
```bash
docker exec -it stash python3 /root/.stash/plugins/MRStashDeviceAuth/MRStashDeviceAuth_sidecar.py
```
Watch for import errors — usually a missing pip package.

**Port 9997 refused from headset**
- Confirm `- "9997:9997"` is in your compose `ports:`.
- Confirm the Pi's firewall allows TCP 9997 (`ufw allow 9997` if using ufw).
- Check the sidecar is actually running: `curl http://localhost:9997/health` from the Pi.

**"Scene not found" on /stream**
The sidecar queries Stash's GraphQL to resolve the stream URL. Make sure the
`server_connection` port in Stash's stdin JSON matches actual Stash port (9999).
Run the "Start Sidecar" task manually and check Docker logs:
```bash
docker logs stash --tail 50
```

**pairing.json location**
Written next to `MRStashDeviceAuth_sidecar.py` inside the container, which is
`/root/.stash/plugins/MRStashDeviceAuth/pairing.json` on the host volume — it
survives container restarts automatically.

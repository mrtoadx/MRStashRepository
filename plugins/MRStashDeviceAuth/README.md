# MRStashDeviceAuth

A Stash plugin that lets VR headsets (Meta Quest, etc.) authenticate against
your Stash library without ever receiving your raw API key. It pairs devices
with a short-lived numeric code and then issues UUID device tokens used to
proxy both GraphQL metadata and video streams.

Key points:

- Devices never see the Stash API key; the sidecar on port **9997** injects it.
- Pairing uses a 6-digit code you approve in Stash (or from a phone that is
  allowed to approve pairings).
- Video streams take the token as `?token=` because Unity's `VideoPlayer`
  cannot set headers; seeking works through HTTP `Range` requests.
- Headset plugin tools and device delete requests are off or admin-gated by
  default.

## Contents

In this README:

- [Architecture](#architecture)
- [Install](#install)
- [Start with Stash](#start-with-stash)
- [Update](#update)
- [Pairing a device (Meta Quest)](#pairing-a-device-meta-quest)

Topic guides in [`docs/`](docs/):

- [Approving from your phone (MR Stash for iPhone)](docs/phone-approvals.md)
- [Pairing without a browser, after a credential login](docs/self-approval.md):
  the client flow for the MR Stash apps
- [Unity 6 Integration](docs/unity-integration.md): GraphQL metadata, video
  stream, seeking and supported formats
- [Sidecar endpoints quick reference](docs/endpoints.md)
- [MR Stash plugin tools (headset)](docs/plugin-tools.md): Sanitize, VR Tagger,
  Duplicate Manager, Transcode, Sourcerer and the Civitai key
- [Cold storage folders (phone apps)](docs/cold-storage.md): list and change
  MRStashColdStorage's folders, and read their sync status
- [Delete requests and their undo window](docs/delete-requests.md)
- [Tests](docs/testing.md)
- [Troubleshooting](docs/troubleshooting.md)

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
While you are there, add the `command:` from [Start with Stash](#start-with-stash).

Restart the container:
```bash
docker compose up -d stash
```

### 4. Reload plugins in Stash

Settings → Plugins → **Reload plugins**

The **Device Auth** page will appear in the sidebar. Navigate to it — the
sidecar starts automatically.

From then on the open Stash page starts the sidecar whenever it isn't running. After a
restart of Stash nothing does, until somebody opens that page, unless you set up the next section.

---

## Start with Stash

Stash can't run a plugin when it starts: plugins run from a task, from a change to a scene,
tag and so on, or in the open web page (checked in the source of v0.32.0 and the December 2026
development version). So whatever starts Stash has to start the sidecar too. It is one setting,
made once; plugin updates don't touch it.

**Docker compose.** Add this to the Stash service, then run `docker compose up -d stash`:

```yaml
    command:
      - sh
      - -c
      - |
        python3 -c "import flask, requests, yaml, PIL" || pip3 install -q --retries 1 --timeout 10 --break-system-packages flask requests pyyaml pillow
        python3 "$$(find /root/.stash/plugins -name MRStashDeviceAuth_sidecar.py | head -n 1)" --autostart </dev/null
        exec stash
```

- It finds the plugin wherever Stash installed it below `plugins/`. If your plugins are somewhere
  else, change that path. Keep the double `$$`: compose turns it into a single `$`.
- Stash starts even if the plugin or a Python package is missing.
- The first line installs the Python packages when they are missing, which they are each time the
  container is recreated (an image update, for example). It needs the internet then; without it
  Stash still starts, a few seconds later, but the sidecar doesn't. To avoid that, build your own
  image: `FROM stashapp/stash` and
  `RUN pip3 install --break-system-packages flask requests pyyaml pillow`.
- Pillow only makes thumbnails smaller. If it won't install (32-bit ARM), drop `PIL` and `pillow`
  from the line.
- This is for the official `stashapp/stash` image. An image with its own entrypoint needs the
  `python3` line in its own startup script instead; don't replace its command.

**Stash as a systemd service** (not tested). Run `systemctl edit stash` and use your own path:

```ini
[Service]
ExecStartPost=-/usr/bin/python3 /home/me/.stash/plugins/MRStashDeviceAuth/MRStashDeviceAuth_sidecar.py --autostart
```

**Windows** (not tested). Have the Task Scheduler run
`python MRStashDeviceAuth_sidecar.py --autostart` at log on, with the script's full path.

To check it, restart Stash, leave its page closed and open `http://<server>:9997/health`.

`--autostart` (0.15.0) reads Stash's address from `config.yml` and the `STASH_*` variables, and
does nothing if the plugin is turned off in Stash. Older versions ignore the option and
start with the defaults (port 9999, `/root/.stash/config.yml`), so the compose setting works with
them too. It never makes a second sidecar: the Stash page and the **Start Sidecar** task see the
running one, and if two start at the same moment, the one that doesn't get the port exits.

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

To approve pairing requests from the MR Stash iPhone app or the phone's
browser, see [Approving from your phone](docs/phone-approvals.md).

A client that is already signed in to Stash can approve its own pairing; see
[Pairing without a browser](docs/self-approval.md).

Next: [Unity 6 Integration](docs/unity-integration.md) for using the token,
and the [endpoint reference](docs/endpoints.md).

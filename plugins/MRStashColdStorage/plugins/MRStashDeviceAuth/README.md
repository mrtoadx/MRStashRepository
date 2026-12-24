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
- [Update](#update)
- [Pairing a device (Meta Quest)](#pairing-a-device-meta-quest)

Topic guides in [`docs/`](docs/):

- [Approving from your phone (MR Stash for iPhone)](docs/phone-approvals.md)
- [Unity 6 Integration](docs/unity-integration.md): GraphQL metadata, video
  stream, seeking and supported formats
- [Sidecar endpoints quick reference](docs/endpoints.md)
- [MR Stash plugin tools (headset)](docs/plugin-tools.md): Sanitize, VR Tagger,
  Duplicate Manager, Transcode, Sourcerer and the Civitai key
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

To approve pairing requests from the MR Stash iPhone app or the phone's
browser, see [Approving from your phone](docs/phone-approvals.md).

Next: [Unity 6 Integration](docs/unity-integration.md) for using the token,
and the [endpoint reference](docs/endpoints.md).

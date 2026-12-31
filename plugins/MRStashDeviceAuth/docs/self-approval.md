# Pairing without a browser, after a credential login

For client authors (MR Stash VR, iOS, Android). A client that has just signed in to Stash can pair
itself with the sidecar: the user never sees a code or opens a browser.

**No new endpoints, no minimum update.** This is the approval path the Stash page itself uses, run by
the client. It works with every plugin version from **0.6.0**. It was checked end to end against
Stash v0.32.0 with plugin 0.14.0; `tests/test_self_approval.py` holds the sidecar's side of it.

## Why it is safe

`POST /pair/approve` needs the sidecar's **admin secret**. Stash serves that secret at
`/plugin/MRStashDeviceAuth/assets/admin_secret.json`, and only to a signed-in caller (401 otherwise).
So being able to approve proves a Stash login. If Stash has no login configured, anyone who can reach
it can approve, just as anyone can already open its Device Auth page.

Rules for the client:

- The admin secret gives control over **all** paired devices. Keep it in memory for the upgrade only.
  Never save it, log it or put it in a URL, and send it only to the sidecar on the host it came from.
- Never log the password, session cookie, device token or secret.
- The upgrade never needs the raw Stash API key. Don't query `configuration { general { apiKey } }`,
  don't call `generateAPIKey` (its answer is the key), and don't call `/auth/validate`: its answer
  contains the key. Check a token through `/graphql` (step 7).
- The sign-in session is only needed until the end of the upgrade. Afterwards drop the cookie, the
  password and any API key saved for this server.

## The flow

`STASH` is the address the user signed in to, e.g. `http://pi:9999` (keep a path prefix if there is
one). `SIDECAR` is `http://<same host>:9997`; step 1 may give another port to try first.

Send the sign-in on every `STASH` request: `Cookie: session=…` from `POST /login`, or the `ApiKey`
header for an install that already stored a key. Stash may renew the cookie in any answer.

Do this right after the login succeeds and **before** fetching an API key for direct mode. Use short
timeouts (3 s for `/health`, 10 s for the rest). **Any failure means: stay on the credential login,
carry on, and try again at a later launch.** Never block or sign the user out because of it.

### 1. Is the plugin installed?

```http
POST STASH/graphql
{"query": "{ plugins { id version enabled } configuration { plugins(include: [\"MRStashDeviceAuth\"]) } }"}
```
```json
{"data": {"plugins": [{"id": "MRStashDeviceAuth", "version": "0.14.0", "enabled": true}],
          "configuration": {"plugins": {"MRStashDeviceAuth": {"sidecar_port": 9997}}}}}
```

- `plugins` is `null` when there are none. No `MRStashDeviceAuth` entry, or `enabled: false`: not
  available, stop.
- `version` below 0.6.0: too old, stop (see [Older versions](#older-versions)).
- `configuration.plugins` is `{}` until a setting is saved. If it has a `sidecar_port` other than 9997, try that
  port first in step 2, then 9997: up to 0.14.0 at least, the sidecar ignores the setting and listens on 9997.

### 2. Is the sidecar reachable?

```http
GET SIDECAR/health
```
```json
{"status": "ok", "version": "0.14.0", "stash_key_set": true, "pid": 71, "code": "a452f6dc9dae"}
```

- Accept only a 200 with JSON `status: "ok"`; anything else on that port is not the sidecar.
- `stash_key_set: false`: Stash has no API key, so the sidecar can't read a Stash that needs a login
  (`/graphql` answers 502). **Stop before pairing.** The user can create a key in Stash under
  Settings → Security; the next attempt then works. (It is fine if Stash has no login at all.)
- No answer on any port to try: the sidecar may just not be running. Start it once, then ask `/health` every second for
  up to 10 s. If it still doesn't answer, port 9997 probably isn't open: stop.

```http
POST STASH/graphql
{"query": "mutation { runPluginTask(plugin_id: \"MRStashDeviceAuth\", task_name: \"Start Sidecar\") }"}
```

The answer is a job id even when the task can't run, so only `/health` tells whether it worked.

### 3. Read the admin secret

```http
GET STASH/plugin/MRStashDeviceAuth/assets/admin_secret.json?t=<unix time>
```
```json
{"secret": "<64 hex characters>"}
```

| Answer | Meaning |
|---|---|
| 200 | Go on |
| 401 | The Stash sign-in has expired: sign in again |
| 400 | The plugin is turned off in Stash |
| 404 | Older than 0.6.0, or the sidecar has never started (step 2 starts it) |

Treat a 200 that isn't JSON with a `secret` as a failure (a reverse proxy's sign-in page, say).

### 4. Check that the secret fits this sidecar

```http
GET SIDECAR/pending
X-Admin-Secret: <secret>
```

200: this sidecar belongs to this Stash (ignore the body, a JSON array). 401: it doesn't, or the
secret has just changed. Repeat step 3 once, then stop.

### 5. Ask to pair

```http
POST SIDECAR/pair
Content-Type: application/json

{"device_name": "Quest 3"}
```
```json
{"code": "483921", "expires_in": 300}
```

The name (up to 64 characters) is what the owner sees in Stash's device list. Don't show the code.

### 6. Approve it and get the token

```http
POST SIDECAR/pair/approve
Content-Type: application/json
X-Admin-Secret: <secret>

{"code": "483921"}
```
```json
{"status": "approved", "device_name": "Quest 3", "token_hint": "57d5e5f2"}
```

The token isn't in this answer. Fetch it at once; it can be read for **60 seconds**:

```http
GET SIDECAR/pair/status?code=483921
```
```json
{"status": "approved", "token": "57d5e5f2-baeb-4337-9938-57aef15dcf90"}
```

Approve only the code you got in step 5, never others from `/pending`.

| Answer | What to do |
|---|---|
| approve 401 `{"error": "admin auth required"}` | Wrong secret: step 3 once, then stop |
| approve 400 `{"error": "Invalid or expired code"}` | Ask `/pair/status` once: `approved` means it was approved already. Otherwise stop |
| approve timed out or lost | Ask `/pair/status`: `approved` → go on; `pending` → approve again |
| status `denied` | Somebody denied it in Stash: stop, and don't retry by yourself |
| status `expired` | Over 300 s unapproved or 60 s after approval: start again at step 5, once |

`/pair/status` always answers 200 for a code; read `status`.

### 7. Check the token, then switch

```http
POST SIDECAR/graphql
Authorization: Bearer <token>

{"query": "{ version { version } }"}
```

200 with `data`: save the token and sidecar address **first**, switch this server to the sidecar, then
forget the sign-in. 401 means the token is bad; 502 or 504 that the sidecar can't use Stash.

If this fails for good, or the token can't be saved, remove the unused device and stay on the login:

```http
POST SIDECAR/revoke
Content-Type: application/json
X-Admin-Secret: <secret>

{"token_id": "<token>"}
```

From here on it is an ordinary paired device: the owner can revoke it in Stash, and it does not get
**Can approve pairings**. A later 401 for its token means it was revoked. Don't quietly pair again
with stored credentials then; ask the user to sign in or pair.

## Older versions

| Plugin | Recognised by | Do |
|---|---|---|
| Not installed or off | No enabled `MRStashDeviceAuth` in `plugins` | Stay on the login |
| Below 0.6.0 | `version` in step 1; `admin_secret.json` is 404 although `/health` answers | Stay on the login; you may suggest updating the plugin |
| 0.6.0 and some 0.7.0 | `/health` has no `version` | Supported. Use the version from step 1 |
| 0.7.0 and later | `/health` has `version` | Supported |

Compare versions as numbers (0.14.0 is newer than 0.6.0). After a plugin update the running sidecar can
stay behind the version in step 1 for a while; that makes no difference here.

The normal pairing (show the code, approve in Stash or on a phone) is unchanged and stays the way in
for clients without a Stash login.

---

Back to the [README](../README.md).

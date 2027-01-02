# Sidecar endpoints quick reference

| Method | Path | Auth | Description |
|--------|------|------|-------------|
| GET | `/health` | none | Liveness check: `{status, version, stash_key_set, pid, code}` |
| POST | `/pair` | none | Request pairing code `{device_name}` → `{code, expires_in}` |
| GET | `/pair/status?code=` | none | `{status}`: `pending`, `approved` (with `token`, for 60 s), `denied` or `expired` |
| POST | `/pair/approve` | admin | Approve a code `{code}` |
| POST | `/pair/deny` | admin | Deny a code `{code}` |
| GET | `/pending` | admin | List pending codes |
| GET | `/devices` | admin | List paired devices |
| POST | `/devices/approver` | admin | Let a device approve pairings `{token_id, can_approve}` |
| GET | `/approvals` | Bearer token | Pending pairing requests, for a device with **Can approve pairings** (long-poll with `since`/`wait`) |
| POST | `/approvals/approve` | Bearer token | Approve a pairing code from that device |
| POST | `/approvals/deny` | Bearer token | Deny a pairing code from that device |
| POST | `/revoke` | admin | Revoke a device token `{token_id}` |
| POST | `/graphql` | Bearer token | Authenticated GraphQL proxy |
| GET | `/stream/<id>` | ?token= | Authenticated stream proxy |
| GET | `/vtt/<id>` | Bearer token or ?token= | Stash's scrubber WebVTT (`/scene/<id>/vtt/thumbs`) with each cue's sprite pointed at the sidecar's `/sprite/<id>` (plus `?token=` if the VTT was fetched with one); 404 when Stash hasn't generated sprites |
| GET | `/sprite/<id>` | Bearer token or ?token= | Stash's scrubber sprite sheet (`/scene/<id>/vtt/sprite`); 404 when not generated |
| POST | `/actions/request` | Bearer token | Queue a request for the admin: `{type: "delete_scene", scene_id, delete_file?, merge_into?, reason?, undo_seconds?}` or `{type: "update_scene", scene_id, edit}` |
| POST | `/actions/request-batch` | admin | Queue delete requests for up to 200 scenes from a plugin in the Stash page `{scene_ids, source, reason?, confirm_auto?}` ([details](delete-requests.md#many-scenes-at-once)) |
| GET | `/actions/mine` | Bearer token | This device's requests and their status (`?scene_id=` to filter) |
| POST | `/actions/cancel` | Bearer token | Withdraw this device's pending request `{id}` |
| GET | `/` | none | Static page pointing to Stash |
| GET | `/plugins` | Bearer token | MRStash plugins the headset can drive (`enabled: false` unless **Plugin tools for headsets** is on) |
| POST | `/plugins/run` | Bearer token | Start an allowlisted MRStash plugin task `{plugin, task, args}` → `{job_id}` |
| POST | `/plugins/<id>/operation` | Bearer token | Run an allowlisted plugin operation `{operation, args}` → `{result}` (MRStashSanitize's Organize, [MRStashColdStorage's folders](cold-storage.md)); what the plugin refuses is in `result.error` |
| GET | `/plugins/<id>/assets/<file>` | Bearer token | A plugin task's report file (e.g. `audit.json`, `sanitize_report.json`) |
| POST | `/plugins/<id>/folder-rules` | Bearer token | Save the Folder Tags rules of `MRStashSanitize` or `MRStashSourcerer` (`/plugins/sanitize/folder-rules` still works) |
| GET | `/plugins/MRStashSourcerer/civitai-key` | Bearer token | `{saved}`: whether Sourcerer has a Civitai API key (never the key) |
| POST | `/plugins/MRStashSourcerer/civitai-key` | Bearer token | Save Sourcerer's Civitai API key `{key}`, or remove it `{clear: true}` → `{saved}` |

**admin** is the `X-Admin-Secret` header. Stash hands the secret only to a signed-in caller; a client with a
Stash login can use it to [approve its own pairing](self-approval.md).

---

Back to the [README](../README.md).

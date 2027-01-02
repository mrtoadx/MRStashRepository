# Cold storage folders (phone apps)

MRStashColdStorage backs up folders of the Stash server to a NAS (or an encrypted ZFS dataset). Through the sidecar a
paired device can list those folders, change the list and read each folder's sync status. This document is all a client
needs. It was written for the MR Stash iOS and Android apps (task #1899).

- [Requirements and auth](#requirements-and-auth)
- [Is it available?](#is-it-available)
- [The call](#the-call)
- [`folder_status`: the folders and their status](#folder_status-the-folders-and-their-status)
- [`folder`: change the list](#folder-change-the-list)
- [`folders`: browse for a folder](#folders-browse-for-a-folder)
- [Errors](#errors)
- [Not available to devices](#not-available-to-devices)

## Requirements and auth

| | |
|---|---|
| Sidecar | MRStashDeviceAuth **0.18.0** or later, at `http://<server>:9997` |
| Plugin | MRStashColdStorage **1.5.0** or later, installed and turned on in Stash |
| Setting | **Device Auth → Settings → Plugin tools for headsets** on (off by default). Without it: `403` |
| Auth | `Authorization: Bearer <device token>` on every request |

There is no permission per device: every paired device can do all of this while the setting is on.

## Is it available?

`GET /plugins` → the entry with `id` `MRStashColdStorage`:

```json
{
  "enabled": true,
  "plugins": [
    {
      "id": "MRStashColdStorage",
      "label": "Cold Storage",
      "installed": true,
      "enabled": true,
      "version": "1.5.0",
      "tasks": [],
      "operations": ["folder_status", "folder", "folders"]
    }
  ]
}
```

| What you get | What to show |
|---|---|
| Top-level `enabled: false`, `plugins: []` | Plugin tools are off: say where to turn them on |
| No entry for `MRStashColdStorage` | The sidecar is older than 0.18.0: update MRStashDeviceAuth |
| `installed: false` or the entry's `enabled: false` | Install the plugin, or turn it on in Stash |
| `version` below 1.5.0 | Update MRStashColdStorage. `operations` is what the sidecar allows, not what the plugin has, so check `version` |

## The call

Everything is one route, with an operation and its arguments:

`POST /plugins/MRStashColdStorage/operation`, `Content-Type: application/json`

```json
{"operation": "folder_status", "args": {}}
```

The answer is `200` with `{"result": {…}}`. **When the plugin refuses something, that is also a `200`**, with only
`result.error`, a sentence to show to the user:

```json
{"result": {"error": "/media/Likes/sub is inside /media/Likes, which is stored already"}}
```

So check the HTTP status first, then `result.error`. Arguments must have the listed JSON type (`"on": "true"` is
refused); `null` counts as left out. Ignore fields and values you don't know: later versions may add some.

All times are Unix seconds (UTC), all sizes bytes. Paths are those of the Stash server (in Docker: inside the container).

## `folder_status`: the folders and their status

No arguments. Answers in about 0.1 s and doesn't touch the storage or look through the folders. Each call starts a small
process on the server, so while a run goes on ask every 3 to 5 s, otherwise when the screen opens or the user refreshes.

Here *Likes* is being backed up, and *Saved* is turned off, with three new files that a comparison found:

```json
{
  "result": {
    "folders": [
      {
        "name": "Likes",
        "path": "/media/Likes",
        "on": true,
        "here": true,
        "files": 120,
        "bytes": 48000000000,
        "compressed": 47800000000,
        "sync": {
          "state": "running",
          "progress": {"done": 1, "total": 6},
          "checked_at": 1798770000,
          "counts": {
            "in_sync": {"files": 120, "bytes": 48000000000},
            "to_upload": {"files": 0, "bytes": 0},
            "to_download": {"files": 0, "bytes": 0},
            "moved": {"files": 0, "bytes": 0},
            "storage_only": {"files": 0, "bytes": 0},
            "attention": {"files": 0, "bytes": 0}
          },
          "last_sync": {"at": 1798770000, "mode": "sync"},
          "last_run": {
            "mode": "sync",
            "state": "done",
            "finished_at": 1798770000,
            "uploaded": 4,
            "downloaded": 0,
            "errors": 0,
            "error": null,
            "error_detail": []
          }
        }
      },
      {
        "name": "Saved",
        "path": "/media/Saved",
        "on": false,
        "here": true,
        "files": 10,
        "bytes": 2000000000,
        "compressed": 1990000000,
        "sync": {
          "state": "pending",
          "progress": null,
          "checked_at": 1798770000,
          "counts": {
            "in_sync": {"files": 8, "bytes": 1700000000},
            "to_upload": {"files": 3, "bytes": 500000000},
            "to_download": {"files": 0, "bytes": 0},
            "moved": {"files": 0, "bytes": 0},
            "storage_only": {"files": 2, "bytes": 300000000},
            "attention": {"files": 0, "bytes": 0}
          },
          "last_sync": {"at": 1798600000, "mode": "upload"},
          "last_run": {
            "mode": "upload",
            "state": "done",
            "finished_at": 1798600000,
            "uploaded": 10,
            "downloaded": 0,
            "errors": 0,
            "error": null,
            "error_detail": []
          }
        }
      }
    ],
    "others": [
      {"name": "Old clips", "path": "/media/Old clips", "files": 7, "bytes": 900000000, "compressed": 880000000}
    ],
    "stored_at": 1798770000,
    "storage": {"kind": "nas", "name": "\\\\192.168.1.20\\stash-cold", "configured": true},
    "run": {
      "state": "running",
      "mode": "sync",
      "folders": ["Likes"],
      "done": 1,
      "total": 6,
      "message": "uploading Likes/clip1.mp4",
      "started_at": 1798856124,
      "updated_at": 1798856126,
      "finished_at": null,
      "error": null,
      "damaged": 0
    }
  }
}
```

Before anything was set up:

```json
{
  "result": {
    "folders": [],
    "others": [],
    "stored_at": null,
    "storage": {"kind": null, "name": null, "configured": false},
    "run": null
  }
}
```

### A folder (`folders[]`)

| Field | Type | Meaning |
|---|---|---|
| `name` | string | Identifies the folder in every call. Made when it's added, never changes, unique |
| `path` | string | Where it is on the server |
| `on` | bool | Ticked: part of *Sync now*, *Back up all* and *Restore all*. Off: handled only through its own buttons in Stash |
| `here` | bool | The folder is there right now. `false`: probably a drive that isn't mounted |
| `files`, `bytes`, `compressed` | int | What the storage holds of it, as of `stored_at`. **Left out** while that isn't known (`stored_at` is `null`) |
| `sync` | object | See below |

`others[]` are folders the storage has files of that aren't in the list (removed, or another Stash's). `path` is where
the folder was on this server, or `null`. A `name` of `""` is the one folder of a storage from before version 1.4.

### Its status (`sync`)

`state` is the first of these that applies:

| `state` | Meaning |
|---|---|
| `running` | A run that's about this folder is going on. `progress` counts its files; `null` while the run still connects and compares, or has nothing to transfer in this folder |
| `offline` | The folder isn't there (`here` is `false`) |
| `error` | The last run about it failed or was stopped, or some of its files failed: see `last_run` |
| `empty` | The folder is entirely empty though files are stored from it, so a sync leaves it alone. Probably a drive that isn't mounted; otherwise *Restore* in Stash fills it |
| `not_checked` | No run has looked at it since it was added, its path changed, the storage changed or the plugin was updated to 1.5.0 |
| `pending` | The next sync has something to do: `to_upload`, `to_download` or `moved` |
| `attention` | Nothing to do, but a sync leaves some files alone: `attention`. *Compare* in Stash shows which and why |
| `in_sync` | Nothing to do |

**The status is as of `checked_at`.** Nothing watches the folders, so files added since then don't show until the next
run. Show the time next to the state, for example "In sync, checked 2 hours ago".

`on` has no influence on `state`: a folder that's off can be `pending`, and stays so.

| Field | Type | Meaning |
|---|---|---|
| `progress` | object or null | `{done, total}`, files of this folder in this run. Only with `running` |
| `checked_at` | int or null | When a run last compared this folder with the storage |
| `counts` | object or null | `{files, bytes}` for each group below, as of `checked_at`. `null` with `not_checked`; can also be `null` with `running`, `offline` and `error` |
| `last_sync` | object or null | `{at, mode}`: the last time a `sync`, `upload` or `download` did everything it had to in this folder, without errors |
| `last_run` | object or null | The last run about this folder, also a preview or comparison, and whether or not it worked |

| In `counts` | Files |
|---|---|
| `in_sync` | The same on both sides |
| `to_upload` | New or changed here |
| `to_download` | Newer in the storage, or stored and never seen here |
| `moved` | Moved or renamed here; the next sync records it without an upload |
| `storage_only` | Deleted here and kept in the storage. This is how files are offloaded, not a problem |
| `attention` | Conflicts, files another machine moved, and files that can't be checked. A sync leaves them alone |

| In `last_run` | Type | Meaning |
|---|---|---|
| `mode` | string | `sync`, `upload` (back up), `download` (restore), `preview`, `compare`, or for files picked in Compare `keep`, `restore`, `delete` |
| `state` | string | `done`, `done_with_errors` (some files failed), `error`, `interrupted` (cancelled, or Stash stopped) |
| `finished_at` | int | |
| `uploaded`, `downloaded` | int or null | Files of this folder. `null` when `interrupted` |
| `errors` | int | How many of its files failed |
| `error_detail` | array | The first 20 of them, each `[path, reason]`; the path starts with the folder's name |
| `error` | string or null | Why the run failed or ended early |

A folder with a failed file:

```json
{
  "state": "error",
  "progress": null,
  "checked_at": 1798856138,
  "counts": {
    "in_sync": {"files": 119, "bytes": 47600000000},
    "to_upload": {"files": 1, "bytes": 400000000},
    "to_download": {"files": 0, "bytes": 0},
    "moved": {"files": 0, "bytes": 0},
    "storage_only": {"files": 0, "bytes": 0},
    "attention": {"files": 0, "bytes": 0}
  },
  "last_sync": {"at": 1798770000, "mode": "sync"},
  "last_run": {
    "mode": "sync",
    "state": "done_with_errors",
    "finished_at": 1798856138,
    "uploaded": 5,
    "downloaded": 0,
    "errors": 1,
    "error": null,
    "error_detail": [["Likes/clip3.mp4", "[Errno 13] Permission denied: '/media/Likes/clip3.mp4'"]]
  }
}
```

### The storage and the last run

`storage`: `kind` is `nas`, `zfs`, `folder` (a local path) or `null`; `name` the network path, dataset or folder;
`configured` whether it's set up enough to run. With `false`, tell the user to set it up in Stash's Cold Storage window.
Folders can already be added.

`run` is the last run of any kind, or `null` before the first:

| Field | Type | Meaning |
|---|---|---|
| `state` | string | `running`, `done`, `done_with_errors`, `error`, `interrupted` |
| `mode` | string | As in `last_run`, or `check`, `verify`, `cleanup`. `apply_selection` for a moment before it's known which |
| `folders` | array | Names of the folders it's about; empty for `check`, `verify` and `cleanup` |
| `done`, `total` | int | The current step (hashing, transferring). `total` is 0 at the start. Files, except while hashing |
| `message` | string | What it's doing, in English. Can lag behind by a file |
| `started_at`, `updated_at`, `finished_at` | int or null | `updated_at` stands still while one large file is transferred |
| `error` | string or null | Why the run as a whole failed, for example that the NAS doesn't answer |
| `damaged` | int | Files the run found damaged in the storage (`verify` only) |

A run that waits in Stash's task queue isn't known here. `jobQueue` through `/graphql` shows it.

## `folder`: change the list

One change per call, saved at once. It applies from the next run on; one that's going on isn't affected. Nothing is
uploaded, downloaded or deleted by it.

| `do` | Other arguments | What happens |
|---|---|---|
| `add` | `path` (string) | Adds a folder, turned on. If it was in the list before, it gets its name and stored files back |
| `add` | `path`, `name` (string) | Puts one of `others` in the list: `path` says where its files are or should go |
| `switch` | `name`, `on` (bool) | Ticks or unticks it |
| `path` | `name`, `path` | The folder is somewhere else now, with the same files. Its status is `not_checked` until the next run |
| `remove` | `name` | Takes it off the list. Its files stay, here and in the storage, and it moves to `others` if anything is stored |

A folder can't be renamed. Ask before `remove` and `path`.

```json
{"operation": "folder", "args": {"do": "add", "path": "/media/Likes"}}
```

The answer has `folders`, `others` and `stored_at` as in `folder_status` (not `storage` and `run`), and `name`, the folder
that was added or changed:

```json
{
  "result": {
    "name": "Likes",
    "folders": [
      {
        "name": "Likes",
        "path": "/media/Likes",
        "on": true,
        "here": true,
        "sync": {
          "state": "not_checked",
          "progress": null,
          "checked_at": null,
          "counts": null,
          "last_sync": null,
          "last_run": null
        }
      }
    ],
    "others": [],
    "stored_at": null
  }
}
```

The other changes:

```json
[
  {"operation": "folder", "args": {"do": "switch", "name": "Likes", "on": false}},
  {"operation": "folder", "args": {"do": "path", "name": "Likes", "path": "/mnt/disk2/Likes"}},
  {"operation": "folder", "args": {"do": "remove", "name": "Likes"}},
  {"operation": "folder", "args": {"do": "add", "name": "Old clips", "path": "/media/Old clips"}}
]
```

What the plugin refuses (`result.error`, in these words; show them, don't match on them):

- `enter the folder's full path, as Stash sees it`
- `Stash can't see a folder /nope`
- `/media/Likes/sub is inside /media/Likes, which is stored already`
- `the storage folder and a folder to store must not contain each other`
- `that folder isn't in the list any more` (it was changed elsewhere: load `folder_status` again)
- `the storage has no files of that folder` (`add` with a `name` that isn't in `others`)
- `say whether the folder is on or off`, `unknown change`

## `folders`: browse for a folder

To pick a path on the server. Lists folders only, never files. `path` is optional; without it, the root. A good start is
one of Stash's library folders: `{ configuration { general { stashes { path } } } }` through `/graphql`.

```json
{"operation": "folders", "args": {"path": "/media"}}
```

```json
{
  "result": {
    "path": "/media",
    "parent": "/",
    "note": null,
    "folders": [
      {"name": "Likes", "path": "/media/Likes"},
      {"name": "Saved", "path": "/media/Saved"}
    ],
    "more": 0
  }
}
```

| Field | Type | Meaning |
|---|---|---|
| `path` | string | The folder that's listed. Use this one when the user picks "this folder" |
| `parent` | string or null | One folder up; `null` at the root |
| `note` | string or null | Set when the path that was asked for can't be opened. Then the nearest folder above it is listed, so don't take `path` for what the user typed |
| `folders` | array | At most 2000, hidden ones last |
| `more` | int | How many more there are |

## Errors

The sidecar's own errors are `{"error": "…"}` with one of these:

| Status | When |
|---|---|
| `400` | An operation or argument that isn't allowed, or of the wrong type. A bug in the client, or a sidecar older than 0.18.0 |
| `401` | No device token, or one that was revoked: pair again |
| `403` | Plugin tools are off; the body also has `"disabled": true` |
| `404` | The route is missing: the sidecar is older than 0.17.0 |
| `502` | Stash can't be reached, or the plugin gave no answer, for example because it is not installed or older than 1.5.0 |
| `504` | The plugin didn't answer in time (10 minutes) |

```json
{"error": "MR Stash plugin tools are turned off. Turn on \"Plugin tools for headsets\" in Stash: Device Auth → Settings.", "disabled": true}
```

## Not available to devices

These stay in the Cold Storage window in Stash:

- **The storage:** network path, NAS user and password, *Test connection*, the ZFS dataset, storage folder, ZFS command
  and unlock options. A device only reads the storage's kind and name.
- **The encryption key:** the key file, the recovery code, and *Restore the NAS key*.
- **Options for all folders:** compression and its level, skipping the read-back check, no scan after a restore.
- **Starting runs:** *Sync now*, *Preview*, *Back up*, *Restore*, *Check*, *Verify*, *Clean up*.
- **Compare:** the list of files, and keeping, restoring or deleting some of them.

No answer holds the password, the key or the recovery code. The plugin keeps the password and the NAS key in private
files, never in Stash's settings, so `configuration { plugins }` through `/graphql` doesn't have them either. It does
show the plugin's other settings, such as the NAS user and the *path* of a key file.

---

Back to the [README](../README.md).

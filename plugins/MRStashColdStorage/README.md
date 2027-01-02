# MRStashColdStorage

A Stash plugin that keeps one or more library folders in **cold storage** on a **NAS** (or an encrypted ZFS dataset on the
Stash host). Files are compressed on the way in and decompressed on the way back. The storage only ever holds
random object names; the mapping back to the original paths is sealed inside the storage. On a NAS the files
themselves are encrypted too.

## Set it up

Open **Cold Storage** (MRStash logo menu, the navbar icon, or the button under Settings → Plugins) and fill in:

| Field | Example | Notes |
|---|---|---|
| Network path | `\\192.168.1.20\stash-cold` | The shared folder's name, not `volume1`. A folder inside it works too (`\\nas\backup\stash`) and is made when missing. Must be empty the first time |
| User, Password | | A NAS user with read and write access to that shared folder |

**Save and test** logs in, writes, reads back and deletes a file. The first save makes the encryption key and shows
its **recovery code once: store it in your password manager**, a new Stash can't read the NAS without it. Then add
the folders to back up, and run **Preview** and **Sync now**.

### Folders to back up

**Add folder…** picks a folder on the Stash server (in Docker: inside the container); typing or pasting the path works
too. Add as many as you like: they all go into the one network path. Changes to the list are saved at once.

| In the list | What it does |
|---|---|
| Tick box | Ticked folders are part of *Sync now*, *Preview*, *Back up all* and *Restore all*, and of the tasks in Stash. An unticked folder keeps what's stored and is handled only through its own buttons |
| **Back up** | Uploads what's new or changed in that folder |
| **Restore** | Brings back every stored file that's missing in that folder, then scans it. For single files, use *Compare* |
| **Move…** | The folder is at another path now. Nothing is uploaded again |
| **Remove** | Takes it off the list. Its files stay, here and in the storage |
| *In the storage, but not in this list* | Removed folders, or those of another Stash. **Put in the list…** says where the files are or should go; then *Restore* |

- Each folder gets a **name** when it's added: that of the folder itself, or with a number after it when taken (`Likes`,
  `Likes 2`). The storage files everything under `<name>/<path in the folder>`. The name never changes, the path can.
- Folders can't be inside one another, nor contain the storage.
- A folder that isn't there (an unmounted drive) is skipped and reported; the others go on. Its files don't count as deleted.
- A folder that is suddenly **entirely empty** though files are stored from it is left alone by *Sync now*: it looks like
  an empty mount point. *Restore* fills it.

**Coming from 1.3 or earlier:** the one folder you had becomes the first in the list, named after itself. The next sync or
upload puts that name in front of the stored paths; nothing is uploaded again, and files kept in the storage only stay
there. From then on, earlier versions refuse the storage, so update every Stash that uses it.

Nothing needs mounting or installing, also with Stash in Docker: the plugin speaks SMB itself. The NAS must allow
SMB2 (the default; a NAS set to SMB3 only, or to forced SMB encryption, is refused with a message).

Part of the MRStash plugins, published through [MRStashRepository](https://github.com/mrtoadx/MRStashRepository)
(`https://mrtoadx.github.io/MRStashRepository/main/index.yml`). With MRStashHub installed it's the
**Cold Storage** entry in the MRStash logo menu; without it, it adds its own navbar icon.

## What it does

| Task (Settings → Tasks, or the Cold Storage window) | `args.mode` | What happens |
|---|---|---|
| **Sync with storage** | `sync` | Two-way: uploads files new or changed here, downloads files new to these folders or newer in the storage. A file moved or renamed here is moved in the storage too, without a new upload. A file deleted here stays in the storage only. |
| Upload to storage | `upload` | Uploads new and changed files and follows moved ones. Never touches local files. |
| Download from storage | `download` | Restores every stored file that's missing here or newer in the storage, then starts a Stash scan of the folders that got files. |
| Preview sync | `preview` | Lists what a sync would upload, download and move (`old path -> new path`). Changes nothing. |
| Compare with storage | `compare` | Works out the state of every file for the **Compare** view. Changes nothing on either side. |
| Check storage | `check` | Key file, dataset, manifest, free space, unreferenced and missing objects. |
| Verify stored files | `verify` | Decompresses every object and checks its SHA-256. Reads the whole storage. |
| Clean up storage | `cleanup` | Deletes objects the manifest doesn't reference (left by an interrupted sync). |

The tasks work on the ticked folders. A plugin task argument `folders` (a list of names) picks others.

Rules, per file (`plan()` in `colddelta.py`):

- Same size and mtime (within 2 s) on both sides: in sync. Otherwise the newer mtime wins. Same mtime but
  another size is a conflict and is skipped (shown in the window).
- A one-way task never overwrites the newer side.
- **Deletions are never mirrored to the storage.** To offload a file: sync, then delete it locally. It stays in the
  storage only, through any number of syncs, until you restore it (*Restore selected* in Compare, or *Download from
  storage* for everything). Only *Delete from storage* in Compare removes it there.
- Only the date differs, not the content: the date is recorded and nothing is transferred.
- Unfinished downloads (`.part`) and the plugins' own `.mrstash-*` files aren't stored.
- A changed file gets a new object; the old object is deleted only after the manifest that no longer needs it
  is saved.

### Moved and renamed files

Reorganize the folders as you like, also **from one folder in the list into another**: with MRStashSanitize, by hand or
with any other tool. A stored file that's missing
under its old path and turns up under a new one keeps its object; only the path and date in the manifest change (an
object's encryption is bound to its random id, not to the path).

- A move is recognized by content: same size first, then the SHA-256 of the local file. The date doesn't matter.
  Only files that could be a move are read; the plugin remembers their hashes, so a Compare, a Preview and the sync
  after them read them once.
- **Sync** and **Upload** apply moves. **Preview** and **Compare** show them. **Download** never changes stored paths:
  it leaves both names of a moved file alone and says so, instead of downloading a second copy.
- A sidecar (`.json`, `.nfo`, subtitles and so on) that was renamed along with its video **and** rewritten, say by a
  metadata sync, is recognized by the video's move: the new version is uploaded under the new name and replaces the old.
- A move is recorded whichever of the folders is being synced, so nothing is stored twice in between. Both have to be
  in the list: a file moved to a folder outside it counts as deleted here and stays in the storage.
- A copy isn't a move while the original is still here. Chains, swapped names, and a new file under the old name work.
- Identical files: those with the same file name go together, the rest only when as many are missing as are new.
  Otherwise it's unclear which one moved: the new ones are uploaded and the old object stays (*Deleted here*).
- A file moved over the name of another stored file isn't followed. Newer than that file, it's uploaded and replaces
  it, as any changed file does. Older, it's a conflict and both sides stay as they are.
- Two names swapped between files of the same size with the same date (within 2 s) look unchanged and aren't noticed.
- Several machines on one storage: a file another machine moved is skipped there (*Moved in storage*) until you move
  it on that machine too. It's neither uploaded under its old name nor moved back.

### What this machine remembers

`.mrstash-coldstorage.json` in each folder holds what was in sync here, what was deleted here (when that was first
noticed, and whether you chose to keep it in the storage only) and what has an unknown history. Files written by earlier
versions are read. Without it (a new Stash, or a lost file) nothing is called deleted: files only in the storage have an
*unknown history*, and a sync downloads them, as a new Stash needs. Versions before 1.3 forgot a deleted file one sync
after the deletion, so after updating, files you had offloaded can show up like that once: open Compare and choose
*Keep in storage only* **before the next sync** if you don't want them back.

### On the phone

`folder_status` (an operation like the window's own) answers the list of folders with each one's sync status: running with
progress, pending, in sync, the last sync, errors. MRStashDeviceAuth 0.18.0+ passes it on to paired phones, with the
changes to the list and the folder browser, when its *Plugin tools for headsets* is on. The password, the key and the other
settings aren't passed on. Fields and examples: `docs/cold-storage.md` in MRStashDeviceAuth.

What the last runs did and found per folder is in `folder_status.json`, a 0600 file next to the NAS password. It's filled
by the first run after the update to 1.5, and is as old as the last run: nothing watches the folders in between.

## Compare

**Compare** in the Cold Storage window shows every file's state, with a filter per state and per folder, a path search, sorting
and pages. The list is from the time it shows (each sync refreshes it too); **Compare now** looks again.

| State | Meaning |
|---|---|
| Deleted here | Was in sync on this machine, gone now; with the day that was first noticed |
| Moved here | Old path → new path; the next sync records it |
| New here, Changed here, Newer in storage, Conflict, In sync | As in the rules above |
| Storage only (kept) | You chose *Keep in storage only* |
| Storage only, never here | Stored by another machine |
| Storage only, history unknown | No record of it on this machine |
| Moved in storage | Another machine moved it |
| Folder not in the list | Stored from a folder you removed. Left alone by every task; it can only be deleted here |
| Can't check | Behind a symlinked folder, or in one that can't be read. Left alone by every task |

Select files (or everything the filter matches), then:

- **Keep in storage only:** marks them as reviewed. They leave *Deleted here* and get their own filter.
- **Restore selected:** downloads just those, with the same checks as a download, then starts a Stash scan.
- **Delete from storage:** only for files that aren't here. It asks first, with the number and size. The storage may hold
  the **only copy**, and there's no undo.

Each file is checked again when the task runs. One that came back, was stored again or was moved in the meantime is
skipped and listed.

**An unmounted drive looks like deleted files.** When 20 % or more of the stored files (at least 10), all of them, or
everything from one top-level folder is missing, Compare warns (for each folder in the list on its own), and deleting needs a second confirmation. If more goes
missing between the comparison and the deletion, nothing is deleted. Files you chose to keep don't count. Symlinked
folders aren't followed, and the window and the log say so.

**After a deletion** the manifest is saved first, then the objects are deleted, then the manifest is saved again so that
`manifest.bin.prev` doesn't name them either. An older copy of the manifest (a snapshot, a backup) still does: after
putting one back, those files are listed but can't be restored, and **Check** counts them as missing objects. If the
deletion is interrupted, *Clean up storage* removes what's left.

### Safety

- Every upload is written to `<object>.part`, read back and decompressed, and its SHA-256 compared before
  it's renamed into place and recorded (*Skip read-back check* turns this off). A file that changes while
  it's being uploaded waits for the next sync.
- Every download is decompressed to a hidden `.mrcs-*.part` file next to its target, checked against the
  SHA-256 recorded at upload, given back its original mtime, then renamed over the target. A damaged object
  never replaces a local file.
- 1 GB stays free on either side; a task stops when there isn't room.
- `<storage>/.lock` stops two syncs at once (stale after 24 h).
- The manifest is saved every 30 s during a sync and at the end, with the previous one kept as
  `manifest.bin.prev`.
- Manifest paths are checked: nothing can be written outside the folders in the list.

## NAS login and key

- The password is kept in `<Stash config folder>/mrstash-coldstorage/nas.password` and the key next to it in
  `coldstorage.key` (files 0600, folder 0700). Neither is in Stash's settings, which every Stash session can read,
  nor in the window, the log or the status file. The form only shows *set*; an empty password field keeps it.
- Login is NTLMv2 with signed messages, SMB 2.0.2/2.1 (`smbnas.py`). The password itself never crosses the network,
  and a NAS that lets the user in only as a guest is refused.
- Objects are AES-256-GCM encrypted before they leave Stash (own key per object, derived from the key file; through
  the libcrypto Python already uses).
- *Advanced → Restore the NAS key* takes the recovery code. A key it replaces is kept as
  `coldstorage.key.replaced-<time>`. If *Key file* is set under Advanced, that file is used instead of the plugin's
  key (for a store first written through a mounted NAS folder).

## Storage layout and what's hidden

```
<storage>/format               {"format": 1}
<storage>/manifest.bin         sealed manifest: <folder name>/<original relative path> -> object id, size, mtime, SHA-256, codec
<storage>/manifest.bin.prev    the previous manifest
<storage>/objects/ab/ab12…ef   one compressed file per object: 32 random hex digits, no extension
```

The sealed manifest has a format of its own: 2 since version 1.4 (named folders), 1 before.

- Object names are random (`secrets.token_hex(16)`), not derived from names or content, so nothing can be
  guessed or confirmed from them. Folders aren't recreated; extensions are dropped.
- gzip objects are written with zlib's raw gzip stream: no file name or mtime in the header.
- The manifest is compressed, then sealed with keys derived from the key file (HKDF-style HMAC-SHA256;
  HMAC-SHA256 counter-mode keystream; encrypt-then-MAC with a separate HMAC-SHA256 key; random 16-byte
  nonce). Standard library only, like the other MRStash plugins. A wrong key or a damaged manifest is
  refused, never half-read.
- On a NAS the data is encrypted by the plugin. On ZFS the **data itself is protected at rest by ZFS encryption**. While the dataset is unlocked, anyone who can
  read the mountpoint can decompress objects (but not tell which is which). With *Unlock the dataset* on,
  the plugin locks it again after each task.
- What still leaks: object sizes (roughly the compressed file sizes) and the number of files.
- `assets/coldstorage_status.json` (served by Stash to logged-in users, read by the window) holds counts, errors and up
  to 500 local paths per list of the last run, never the key or object ids. A comparison puts only counts there, and
  the names of linked or unreadable folders.
- The full comparison (`compare.json`), the hashes of files that could be moves (`hashes.json`) and a selection waiting for
  its task (`selection-<random>.json`, used once) are 0600 files next to the NAS password, like `stored.json`: the names, file counts and sizes of the stored folders. The window gets one page at a
  time through `runPluginOperation`; no argument is used as a path. Only a random token goes into Stash's task arguments.

## Design choices

- **NAS or ZFS:** a filled-in Network path means the NAS. With it empty, the storage is a local path: an encrypted
  dataset on the machine that runs Stash, or (with *ZFS dataset* empty) any mounted folder, whose encryption the
  plugin can't check. Setups made with version 1.0 keep working as they are; their settings are under Advanced.
- **Key handling (ZFS):** the settings hold only the key file's **path** (Stash settings are readable by every
  Stash user through GraphQL). The key file must be mode 600 and outside the plugin, the backed-up folders and
  the storage, or the plugin refuses it. The same file unlocks the dataset (`zfs load-key -L file://…`)
  and seals the manifest, so losing it loses the storage. **Back it up offline.**
- **Compression:** gzip by default (every Python has it). xz is smaller and much slower. zstd needs Python
  3.14 built with libzstd; Stash's official image (v0.32) doesn't have it, so the plugin says so and stops.
  Video is already compressed, so expect little gain on video and a lot on images, text and metadata.
- **Stash metadata isn't stored.** Tags, performers and so on live in Stash's database. To keep them for
  offloaded files, delete the files outside Stash (not with Stash's Delete) and don't run *Clean*: the
  scenes then keep their metadata and reattach when the files come back to the same paths. Also keep Stash's
  own backups (Settings → Tasks → Backup).

## Using an encrypted ZFS dataset instead

On the Stash host, as root (pool `tank` as an example):

```sh
install -d -m 700 /root/keys
dd if=/dev/urandom of=/root/keys/stash-cold.key bs=32 count=1
chmod 600 /root/keys/stash-cold.key
zfs create -o encryption=aes-256-gcm -o keyformat=raw \
    -o keylocation=file:///root/keys/stash-cold.key -o compression=off tank/stash-cold
```

ZFS compression is off because the plugin already compresses. Then leave Network path empty and,
in the Cold Storage window under Advanced:

| Setting | Example | Notes |
|---|---|---|
| ZFS dataset | `tank/stash-cold` | Refused if not encrypted |
| Storage folder | empty | Defaults to the dataset's mountpoint. Must be empty or an existing cold store |
| Key file | `/root/keys/stash-cold.key` | Must be readable by the user Stash runs as |
| Unlock the dataset | on or off | On: load the key and mount when locked, lock again after |
| ZFS command | `zfs` or `sudo -n zfs` | |
| Compression / level | `gzip` / empty | |

Run **Check** (under More) first, then **Preview**, then **Sync now**.

### Stash not running as root

`zfs load-key`, `mount` and `unmount` need root on Linux. Either leave *Unlock the dataset* off and unlock on
the host when needed (`zfs load-key tank/stash-cold && zfs mount tank/stash-cold`), or allow just those
commands, for example `/etc/sudoers.d/stash-cold`:

```
stash ALL=(root) NOPASSWD: /usr/sbin/zfs get * tank/stash-cold, /usr/sbin/zfs load-key -L file\:///home/stash/keys/stash-cold.key tank/stash-cold, /usr/sbin/zfs mount tank/stash-cold, /usr/sbin/zfs unmount tank/stash-cold, /usr/sbin/zfs unload-key tank/stash-cold
```

and set *ZFS command* to `sudo -n zfs`. The key file has to be readable by the Stash user (mode 600, owned by it).

### Stash in Docker

The container has no `zfs`. Unlock and mount the dataset on the host, bind-mount the mountpoint and the key
folder into the container (`-v /tank/stash-cold:/cold -v /root/keys:/keys:ro`), leave *ZFS dataset* empty
and set *Storage folder* `/cold` and *Key file* `/keys/stash-cold.key`. The log then warns that the
encryption can't be checked. Or run the CLI below on the host, which can manage the dataset.

## CLI

`coldstorage.py` runs on its own, for example on the host or from cron:

```sh
python3 coldstorage.py preview|sync|upload|download|check|verify|cleanup \
    --folder Likes=/srv/stash/likes --folder Saved=/srv/stash/saved [--only Likes] --dataset tank/stash-cold --key-file /root/keys/stash-cold.key [--manage]
```

For a NAS, give `--nas '\\192.168.1.20\stash-cold' --user NAME --password-file FILE` instead of `--dataset`, with the
plugin's `coldstorage.key` as `--key-file`. Use the names the plugin's list shows. `--only` picks some of the folders
(the others still count when files moved between them). `--local DIR` is for a storage that holds one folder without a
name, as up to version 1.3; once the plugin has given it a name, use `--folder`. It prints a JSON summary and exits 1 on errors.

The Compare view's actions, with the comparison in a file of your choice outside the backed-up folders:

```sh
python3 coldstorage.py compare <as above> --report ~/compare.json --state deleted --sort size --desc
python3 coldstorage.py keep    <as above> --report ~/compare.json --state deleted --search "Old Studio/"
python3 coldstorage.py restore <as above> --report ~/compare.json --path "Old Studio/clip.mp4"
python3 coldstorage.py delete  <as above> --report ~/compare.json --state deleted        # shows count and size only
python3 coldstorage.py delete  <as above> --report ~/compare.json --state deleted --yes  # deletes
```

`--state` (`deleted`, `kept`, `storage_new`, `unknown`, `moved`, `new_here`, …) and `--path` can be repeated; `--limit 0`
lists everything. `--drive-ok` is the second confirmation when a drive may not be mounted.

## Tests

```sh
python3 -m unittest discover -s tests
```

`tests/test_nas.py` runs the NAS mode (login, wrong password, sync, restore, damage) against a private Samba
server when `smbd` is installed. No real ZFS: a fake `zfs` runner and temp folders. Covers the sealing (round trip, wrong key, tampering),
compression round trips for every codec, no names in the storage, the sync rules in each direction,
deletions staying cold, damaged objects, key file checks, dataset states and the status file. Checked by
hand on 2026-12-23 against Stash v0.32 in a throwaway container: settings, tasks, sync, restore with name
and mtime, the scan after download, verify. The NAS form, test and sync were checked the same way in a browser.
`tests/test_delta.py` covers deletions, moves, states, the actions and the unmounted-drive check; `tests/test_compare_window.py`
the Compare view in a headless Chrome. Checked on 2027-01-01 against Stash v0.32.1 in a throwaway container with made-up
files: sync, a move through Stash's `moveFiles`, a renamed folder, deletions, keep, restore, delete and a missing drive.
`tests/test_multi.py` covers several folders: the list, moves between them, rewritten sidecars, folders that are empty or not
there, and storages from earlier versions. `tests/test_folders.py` covers the folder browser and the list in the window: the listing, and the window in a headless Chrome (skipped when there
is none; `COLDSTORAGE_CHROME` names one). `tests/test_folder_status.py` covers each folder's status: every state, errors and
progress per folder, runs that fail, stop early or are killed, and that no login is in the answer.

`python3 tests/e2e.py [--shots DIR]` drives the window in a throwaway Stash container with made-up clips and a private
Samba share (Docker, `smbd` and Chrome): three folders, backing up and restoring one of them, a clip renamed into another
folder through Stash, and its scene and tags afterwards.

## Files

| File | What |
|---|---|
| `MRStashColdStorage.yml` | Plugin manifest: tasks |
| `MRStashColdStorage.py` | Raw-interface task entry: the form's operations (settings, save, test, restore key, folder list, comparison pages and selections), reads settings, runs the engine, writes the status file, starts the scan |
| `coldstorage.py` | Engine and CLI: sealing, encryption, compression, NAS and ZFS session, sync, actions on a selection |
| `colddelta.py` | What differs: local scan, state file, moves, sync rules (`plan`), comparison, unmounted-drive check |
| `smbnas.py` | SMB2 client (standard library only) and the NAS store |
| `coldcrypt.py` | AES-256-GCM and recovery codes; the same file as GenHub's `genhub/coldcrypt.py` |
| `MRStashColdStorage.js` / `.css` | The Cold Storage window and MRStashHub entry (`coldstorage`, order 70, `#mcs-nav-btn`) |
| `tests/` | Unit tests and the end-to-end run (left out of the plugin zip) |

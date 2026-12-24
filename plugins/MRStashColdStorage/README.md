# MRStashColdStorage

A Stash plugin that keeps a library folder in **cold storage** on a **NAS** (or an encrypted ZFS dataset on the
Stash host). Files are compressed on the way in and decompressed on the way back. The storage only ever holds
random object names; the mapping back to the original paths is sealed inside the storage. On a NAS the files
themselves are encrypted too.

## Set it up

Open **Cold Storage** (MRStash logo menu, the navbar icon, or the button under Settings → Plugins) and fill in:

| Field | Example | Notes |
|---|---|---|
| Network path | `\\192.168.1.20\stash-cold` | The shared folder's name, not `volume1`. A folder inside it works too (`\\nas\backup\stash`) and is made when missing. Must be empty the first time |
| Folder to store | `/data/archive` | The library folder, as Stash sees it |
| User, Password | | A NAS user with read and write access to that shared folder |

**Save and test** logs in, writes, reads back and deletes a file. The first save makes the encryption key and shows
its **recovery code once: store it in your password manager**, a new Stash can't read the NAS without it. Then
**Preview** and **Sync now**.

Nothing needs mounting or installing, also with Stash in Docker: the plugin speaks SMB itself. The NAS must allow
SMB2 (the default; a NAS set to SMB3 only, or to forced SMB encryption, is refused with a message).

Part of the MRStash plugins, published through [MRStashRepository](https://github.com/mrtoadx/MRStashRepository)
(`https://mrtoadx.github.io/MRStashRepository/main/index.yml`). With MRStashHub installed it's the
**Cold Storage** entry in the MRStash logo menu; without it, it adds its own navbar icon.

## What it does

| Task (Settings → Tasks, or the Cold Storage window) | `args.mode` | What happens |
|---|---|---|
| **Sync with storage** | `sync` | Two-way: uploads files new or changed here, downloads files new to this folder or newer in the storage. A file deleted here since the last sync stays in the storage only. |
| Upload to storage | `upload` | Uploads new and changed files. Never touches local files. |
| Download from storage | `download` | Restores every stored file that's missing here or newer in the storage, then starts a Stash scan of the folder. |
| Preview sync | `preview` | Lists what a sync would upload and download. Changes nothing. |
| Check storage | `check` | Key file, dataset, manifest, free space, unreferenced objects. |
| Verify stored files | `verify` | Decompresses every object and checks its SHA-256. Reads the whole storage. |
| Clean up storage | `cleanup` | Deletes objects the manifest doesn't reference (left by an interrupted sync). |

Rules, per file (`plan()` in `coldstorage.py`):

- Same size and mtime (within 2 s) on both sides: in sync. Otherwise the newer mtime wins. Same mtime but
  another size is a conflict and is skipped (shown in the window).
- A one-way task never overwrites the newer side.
- **Deletions are never mirrored to the storage.** To offload a file: sync, then delete it locally; the next
  sync remembers it was in sync before (`.mrstash-coldstorage.json` in the local folder) and leaves it cold.
  *Download from storage* brings everything back.
- A changed file gets a new object; the old object is deleted only after the manifest that no longer needs it
  is saved.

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
- Manifest paths are checked: nothing can be written outside the local folder.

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
<storage>/manifest.bin         sealed manifest: original relative path -> object id, size, mtime, SHA-256, codec
<storage>/manifest.bin.prev    the previous manifest
<storage>/objects/ab/ab12…ef   one compressed file per object: 32 random hex digits, no extension
```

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
- `assets/coldstorage_status.json` (served by Stash to logged-in users, read by the window) holds counts,
  local paths and errors, never the key or object ids.

## Design choices

- **NAS or ZFS:** a filled-in Network path means the NAS. With it empty, the storage is a local path: an encrypted
  dataset on the machine that runs Stash, or (with *ZFS dataset* empty) any mounted folder, whose encryption the
  plugin can't check. Setups made with version 1.0 keep working as they are; their settings are under Advanced.
- **Key handling (ZFS):** the settings hold only the key file's **path** (Stash settings are readable by every
  Stash user through GraphQL). The key file must be mode 600 and outside the plugin, the local folder and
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
    --local /srv/stash/archive --dataset tank/stash-cold --key-file /root/keys/stash-cold.key [--manage]
```

For a NAS, give `--nas '\\192.168.1.20\stash-cold' --user NAME --password-file FILE` instead of `--dataset`, with the
plugin's `coldstorage.key` as `--key-file`. It prints a JSON summary and exits 1 on errors.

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

## Files

| File | What |
|---|---|
| `MRStashColdStorage.yml` | Plugin manifest: tasks |
| `MRStashColdStorage.py` | Raw-interface task entry: the form's operations (settings, save, test, restore key), reads settings, runs the engine, writes the status file, starts the scan |
| `coldstorage.py` | Engine and CLI: sealing, encryption, compression, NAS and ZFS session, plan, sync |
| `smbnas.py` | SMB2 client (standard library only) and the NAS store |
| `coldcrypt.py` | AES-256-GCM and recovery codes; the same file as GenHub's `genhub/coldcrypt.py` |
| `MRStashColdStorage.js` / `.css` | The Cold Storage window and MRStashHub entry (`coldstorage`, order 70, `#mcs-nav-btn`) |
| `tests/` | Unit tests (left out of the plugin zip) |

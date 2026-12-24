"""MRStash Cold Storage engine: syncs a local folder with an encrypted ZFS dataset.

Standard library only, so it runs inside Stash's plugin environment and from a shell on the host.
The Stash plugin (MRStashColdStorage.py) and the CLI at the bottom both call `run()`.

Storage layout (everything below the storage root):

    format                 {"format": 1}: tells this tool the folder is a cold store
    manifest.bin           the sealed manifest: original paths -> opaque object ids (see seal())
    manifest.bin.prev      the previous manifest, kept as a fallback
    objects/ab/ab12...ef   one compressed file per object; 32 random hex digits, no extension
    .lock                  present while a sync runs

Nothing in the storage carries an original name, title, path or extension. Object names are random,
not derived from content or names. The mapping back lives only in manifest.bin, which is compressed
and then sealed with a key derived from the key file (the same file that unlocks the ZFS dataset).
"""

import argparse
import hashlib
import hmac
import json
import lzma
import os
import secrets
import shutil
import socket
import subprocess
import sys
import time
import zlib

try:  # Python 3.14+
    from compression import zstd as _zstd
except ImportError:  # pragma: no cover - depends on the Python version
    _zstd = None

FORMAT = 1
FORMAT_FILE = "format"
MANIFEST = "manifest.bin"
MANIFEST_PREV = "manifest.bin.prev"
OBJECTS = "objects"
LOCK = ".lock"
STATE_FILE = ".mrstash-coldstorage.json"  # in the local folder: what was in sync after the last sync
PART_PREFIX = ".mrcs-"                    # local temp files while downloading
CHUNK = 1024 * 1024
RESERVE_BYTES = 1024 ** 3                 # keep 1 GB free on either side
MTIME_SLACK_NS = 2_000_000_000            # file systems round mtimes differently (FAT: 2 s)
SAVE_EVERY_S = 30                         # save the manifest at least this often during a sync
STALE_LOCK_S = 24 * 3600

DIRECTIONS = ("both", "upload", "download")


class ColdStorageError(Exception):
    """A problem the user has to fix (settings, key, dataset); shown without a traceback."""


# ── Manifest sealing ───────────────────────────────────────────────────────────
# Authenticated encryption from the standard library only: HMAC-SHA256 as a PRF in counter mode for
# the keystream, then encrypt-then-MAC with a second HMAC key. Keys come from the key file through an
# HKDF-style extract/expand. A fresh 16-byte random nonce per seal; the tag covers magic + nonce + body.

SEAL_MAGIC = b"MRCS\x01"
NONCE_LEN = 16
TAG_LEN = 32


def _hmac(key, data):
    return hmac.new(key, data, hashlib.sha256).digest()


def derive_keys(key_material):
    if not key_material:
        raise ColdStorageError("the key file is empty")
    prk = _hmac(b"mrstash-coldstorage/v1", key_material)
    return _hmac(prk, b"manifest-encrypt\x01"), _hmac(prk, b"manifest-mac\x01")


def _keystream_xor(enc_key, nonce, data):
    out = bytearray(len(data))
    for block, off in enumerate(range(0, len(data), 32)):
        ks = _hmac(enc_key, nonce + block.to_bytes(8, "big"))
        chunk = data[off:off + 32]
        out[off:off + len(chunk)] = (int.from_bytes(chunk, "big") ^ int.from_bytes(ks[:len(chunk)], "big")
                                     ).to_bytes(len(chunk), "big")
    return bytes(out)


def seal(key_material, plaintext):
    enc_key, mac_key = derive_keys(key_material)
    nonce = os.urandom(NONCE_LEN)
    body = _keystream_xor(enc_key, nonce, zlib.compress(plaintext, 9))
    return SEAL_MAGIC + nonce + body + _hmac(mac_key, SEAL_MAGIC + nonce + body)


def unseal(key_material, blob):
    enc_key, mac_key = derive_keys(key_material)
    if len(blob) < len(SEAL_MAGIC) + NONCE_LEN + TAG_LEN or not blob.startswith(SEAL_MAGIC):
        raise ColdStorageError("the manifest is not a cold storage manifest (damaged or wrong file)")
    nonce = blob[len(SEAL_MAGIC):len(SEAL_MAGIC) + NONCE_LEN]
    body, tag = blob[len(SEAL_MAGIC) + NONCE_LEN:-TAG_LEN], blob[-TAG_LEN:]
    if not hmac.compare_digest(tag, _hmac(mac_key, SEAL_MAGIC + nonce + body)):
        raise ColdStorageError("the manifest doesn't match this key file (wrong key, or the manifest is damaged)")
    return zlib.decompress(_keystream_xor(enc_key, nonce, body))


# ── Compression ────────────────────────────────────────────────────────────────

def codecs_available():
    return ["gzip", "xz"] + (["zstd"] if _zstd else [])


def _compressor(codec, level):
    if codec == "gzip":
        # raw gzip stream from zlib: no file name and mtime 0 in the header, unlike the gzip module
        return zlib.compressobj(level if level is not None else 6, zlib.DEFLATED, 31)
    if codec == "xz":
        return lzma.LZMACompressor(preset=level if level is not None else 6)
    if codec == "zstd" and _zstd:
        return _zstd.ZstdCompressor(level=level if level is not None else 3)
    raise ColdStorageError(f"compression {codec!r} isn't available here (choose one of {codecs_available()})")


def _decompressor(codec):
    if codec == "gzip":
        return zlib.decompressobj(31)
    if codec == "xz":
        return lzma.LZMADecompressor()
    if codec == "zstd" and _zstd:
        return _zstd.ZstdDecompressor()
    raise ColdStorageError(f"an object was stored with {codec!r}, which this Python can't decompress")


def compress_file(src, dst, codec, level=None):
    """Compress src into dst. Returns (sha256 of the original, original size, compressed size)."""
    comp, h, size = _compressor(codec, level), hashlib.sha256(), 0
    with open(src, "rb") as fi, open(dst, "wb") as fo:
        while True:
            buf = fi.read(CHUNK)
            if not buf:
                break
            h.update(buf)
            size += len(buf)
            fo.write(comp.compress(buf))
        fo.write(comp.flush())
        fo.flush()
        os.fsync(fo.fileno())
    return h.hexdigest(), size, os.path.getsize(dst)


def decompress_file(src, dst, codec):
    """Decompress src into dst (None: only hash it). Returns (sha256, size) of the original."""
    dec, h, size = _decompressor(codec), hashlib.sha256(), 0
    fo = open(dst, "wb") if dst else None
    try:
        with open(src, "rb") as fi:
            while True:
                buf = fi.read(CHUNK)
                if not buf:
                    break
                out = dec.decompress(buf)
                h.update(out)
                size += len(out)
                if fo:
                    fo.write(out)
        if codec == "gzip":
            tail = dec.flush()
            h.update(tail)
            size += len(tail)
            if fo:
                fo.write(tail)
            if not dec.eof:
                raise ColdStorageError("compressed object is truncated")
        elif not dec.eof:
            raise ColdStorageError("compressed object is truncated")
        if fo:
            fo.flush()
            os.fsync(fo.fileno())
    finally:
        if fo:
            fo.close()
    return h.hexdigest(), size


# ── Opaque names ───────────────────────────────────────────────────────────────

def new_object_id(taken=()):
    while True:
        oid = secrets.token_hex(16)
        if oid not in taken:
            return oid


def object_path(root, oid):
    if len(oid) != 32 or any(c not in "0123456789abcdef" for c in oid):
        raise ColdStorageError(f"bad object id in the manifest: {oid!r}")
    return os.path.join(root, OBJECTS, oid[:2], oid)


def safe_rel(rel):
    """A manifest path as a relative path that can't leave the local folder, or an error."""
    if not isinstance(rel, str) or not rel or "\x00" in rel or "\\" in rel:
        raise ColdStorageError(f"bad path in the manifest: {rel!r}")
    parts = rel.split("/")
    if rel.startswith("/") or any(p in ("", ".", "..") for p in parts):
        raise ColdStorageError(f"bad path in the manifest: {rel!r}")
    return os.path.join(*parts)


# ── Key file ───────────────────────────────────────────────────────────────────

def _inside(path, folder):
    if not folder:
        return False
    path, folder = os.path.realpath(path), os.path.realpath(folder)
    return path == folder or path.startswith(folder.rstrip(os.sep) + os.sep)


def read_key_file(path, forbidden_dirs=()):
    """The key file's bytes. Refuses a key that others can read or that sits in a synced/served folder."""
    if not path:
        raise ColdStorageError("set the Key file setting: the path to the file that unlocks the ZFS dataset")
    if not os.path.isabs(path):
        raise ColdStorageError(f"the key file path must be absolute: {path!r}")
    try:
        st = os.stat(path)
    except OSError as e:
        raise ColdStorageError(f"can't read the key file {path}: {e.strerror}") from None
    if not os.path.isfile(path):
        raise ColdStorageError(f"the key file {path} isn't a regular file")
    if st.st_mode & 0o077:
        raise ColdStorageError(f"the key file {path} can be read by other users "
                               f"(mode {st.st_mode & 0o777:o}); run: chmod 600 {path}")
    for d in forbidden_dirs:
        if _inside(path, d):
            raise ColdStorageError(f"the key file {path} is inside {d}; keep it outside the plugin, the synced "
                                   f"folder and the storage")
    with open(path, "rb") as f:
        key = f.read()
    if len(key) < 8:
        raise ColdStorageError(f"the key file {path} is too short to be a key")
    return key


# ── ZFS ────────────────────────────────────────────────────────────────────────

class Zfs:
    """Thin wrapper around the zfs command. `runner` is swapped for a fake in the tests."""

    def __init__(self, command=("zfs",), runner=None):
        self.command = list(command)
        self.runner = runner or self._run

    @staticmethod
    def _run(argv):
        try:
            p = subprocess.run(argv, capture_output=True, text=True, timeout=300)
        except FileNotFoundError:
            raise ColdStorageError(f"{argv[0]!r} not found: is ZFS installed where Stash runs? (see README, "
                                   f"'Stash in Docker')") from None
        return p.returncode, p.stdout, p.stderr

    def _zfs(self, *args):
        rc, out, err = self.runner(self.command + list(args))
        if rc != 0:
            raise ColdStorageError(f"zfs {' '.join(args[:1])} failed: {(err or out).strip()}")
        return out

    def props(self, dataset):
        out = self._zfs("get", "-H", "-p", "-o", "property,value",
                        "encryption,keystatus,mounted,mountpoint", dataset)
        props = {}
        for line in out.splitlines():
            if "\t" in line:
                k, v = line.split("\t", 1)
                props[k.strip()] = v.strip()
        return props

    def load_key(self, dataset, key_file):
        self._zfs("load-key", "-L", "file://" + key_file, dataset)

    def unload_key(self, dataset):
        self._zfs("unload-key", dataset)

    def mount(self, dataset):
        self._zfs("mount", dataset)

    def unmount(self, dataset):
        self._zfs("unmount", dataset)


class StorageSession:
    """Opens the storage for one run: checks (and if managed, unlocks and mounts) the encrypted dataset
    and takes the storage lock. On exit releases the lock and locks the dataset again if it opened it."""

    def __init__(self, cfg, key_file, zfs=None, log=print):
        self.cfg, self.key_file, self.log = cfg, key_file, log
        cmd = cfg.get("zfs_command") or "zfs"
        self.zfs = zfs or Zfs(cmd.split() if isinstance(cmd, str) else cmd)
        self.dataset = (cfg.get("zfs_dataset") or "").strip()
        self.root = (cfg.get("storage_path") or "").strip()
        self.opened_key = self.mounted = self.locked = False

    def __enter__(self):
        try:
            self._open_dataset()
            self._check_root()
            self._take_lock()
        except BaseException:
            self._close_dataset()
            raise
        return self

    def __exit__(self, *exc):
        if self.locked:
            try:
                os.unlink(os.path.join(self.root, LOCK))
            except OSError:
                pass
        self._close_dataset()
        return False

    def _open_dataset(self):
        if not self.dataset:
            self.log("No ZFS dataset set: the storage folder is used as it is and its encryption isn't checked. "
                     "Set ZFS dataset so the plugin can check that it's encrypted.", "w")
            return
        p = self.zfs.props(self.dataset)
        if p.get("encryption", "off") in ("off", "-", ""):
            raise ColdStorageError(f"ZFS dataset {self.dataset} isn't encrypted; cold storage needs an "
                                   f"encrypted dataset (see README, 'Setting up the dataset')")
        manage = self.cfg.get("zfs_manage")
        if p.get("keystatus") != "available":
            if not manage:
                raise ColdStorageError(f"the key of {self.dataset} isn't loaded. Load it on the host "
                                       f"(zfs load-key {self.dataset}) or switch on 'Unlock the dataset'")
            self.zfs.load_key(self.dataset, self.key_file)
            self.opened_key = True
            self.log(f"Loaded the key of {self.dataset}")
        if p.get("mounted") != "yes":
            if not manage:
                raise ColdStorageError(f"{self.dataset} isn't mounted. Mount it on the host "
                                       f"(zfs mount {self.dataset}) or switch on 'Unlock the dataset'")
            self.zfs.mount(self.dataset)
            self.mounted = True
            self.log(f"Mounted {self.dataset}")
        mountpoint = p.get("mountpoint", "")
        if not self.root:
            self.root = mountpoint
        elif mountpoint.startswith("/") and not _inside(self.root, mountpoint):
            raise ColdStorageError(f"storage folder {self.root} isn't inside {self.dataset}'s mountpoint "
                                   f"{mountpoint}")

    def _close_dataset(self):
        if not self.dataset or self.cfg.get("zfs_keep_unlocked"):
            return
        try:
            if self.mounted:
                self.zfs.unmount(self.dataset)
                self.log(f"Unmounted {self.dataset}")
            if self.opened_key:
                self.zfs.unload_key(self.dataset)
                self.log(f"Unloaded the key of {self.dataset}")
        except ColdStorageError as e:
            self.log(f"Couldn't lock {self.dataset} again: {e}", "w")

    def _check_root(self):
        if not self.root:
            raise ColdStorageError("set Storage folder (or ZFS dataset, to use its mountpoint)")
        if not os.path.isabs(self.root):
            raise ColdStorageError(f"the storage folder must be an absolute path: {self.root!r}")
        if not os.path.isdir(self.root):
            raise ColdStorageError(f"storage folder {self.root} doesn't exist (is the dataset mounted?)")
        fmt = os.path.join(self.root, FORMAT_FILE)
        if os.path.exists(fmt):
            with open(fmt) as f:
                version = json.load(f).get("format")
            if version != FORMAT:
                raise ColdStorageError(f"{self.root} uses cold storage format {version}; this plugin reads {FORMAT}")
        elif any(n for n in os.listdir(self.root) if not n.startswith(".")):
            raise ColdStorageError(f"storage folder {self.root} isn't empty and isn't a cold store; "
                                   f"point it at an empty folder")
        else:
            with open(fmt, "w") as f:
                json.dump({"format": FORMAT}, f)

    def _take_lock(self):
        path = os.path.join(self.root, LOCK)
        info = json.dumps({"host": socket.gethostname(), "pid": os.getpid(), "since": int(time.time())})
        for _ in range(2):
            try:
                fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            except FileExistsError:
                try:
                    with open(path) as f:
                        held = json.load(f)
                except (OSError, ValueError):
                    held = {}
                if time.time() - held.get("since", 0) > STALE_LOCK_S:
                    self.log(f"Removing a stale storage lock from {held}", "w")
                    os.unlink(path)
                    continue
                raise ColdStorageError(f"another sync is running ({held}); if it isn't, delete {path}") from None
            with os.fdopen(fd, "w") as f:
                f.write(info)
            self.locked = True
            return
        raise ColdStorageError(f"couldn't take the storage lock {path}")


# ── Manifest ───────────────────────────────────────────────────────────────────

class Manifest:
    def __init__(self, root, key):
        self.root, self.key = root, key
        self.files = {}

    def load(self):
        path = os.path.join(self.root, MANIFEST)
        if not os.path.exists(path):
            if os.path.isdir(os.path.join(self.root, OBJECTS)) and any(os.scandir(os.path.join(self.root, OBJECTS))):
                raise ColdStorageError(f"{self.root} has objects but no manifest; restore {MANIFEST} from "
                                       f"{MANIFEST_PREV} or a snapshot before syncing")
            self.files = {}
            return self
        with open(path, "rb") as f:
            data = json.loads(unseal(self.key, f.read()))
        if data.get("format") != FORMAT:
            raise ColdStorageError(f"manifest format {data.get('format')} isn't supported")
        self.files = data.get("files") or {}
        for rel, e in self.files.items():
            safe_rel(rel)
            object_path(self.root, e["id"])
        return self

    def save(self):
        path = os.path.join(self.root, MANIFEST)
        blob = seal(self.key, json.dumps({"format": FORMAT, "saved": int(time.time()), "files": self.files},
                                         separators=(",", ":"), sort_keys=True).encode())
        tmp = path + ".part"
        with open(tmp, "wb") as f:
            f.write(blob)
            f.flush()
            os.fsync(f.fileno())
        if os.path.exists(path):
            os.replace(path, os.path.join(self.root, MANIFEST_PREV))
        os.replace(tmp, path)

    def ids(self):
        return {e["id"] for e in self.files.values()}


# ── Local scan and state ───────────────────────────────────────────────────────

def scan_local(local_dir):
    """{relative posix path: (size, mtime_ns)} for every regular file, skipping our own files."""
    files, skipped = {}, []
    for dirpath, dirnames, filenames in os.walk(local_dir):
        dirnames.sort()
        for name in sorted(filenames):
            if name == STATE_FILE or name.startswith(PART_PREFIX):
                continue
            full = os.path.join(dirpath, name)
            rel = os.path.relpath(full, local_dir).replace(os.sep, "/")
            if os.path.islink(full) or not os.path.isfile(full):
                skipped.append(rel)
                continue
            st = os.stat(full)
            files[rel] = (st.st_size, st.st_mtime_ns)
    return files, skipped


def load_state(local_dir):
    try:
        with open(os.path.join(local_dir, STATE_FILE)) as f:
            return set(json.load(f).get("in_sync") or [])
    except (OSError, ValueError):
        return set()


def save_state(local_dir, in_sync):
    path = os.path.join(local_dir, STATE_FILE)
    with open(path + ".part", "w") as f:
        json.dump({"in_sync": sorted(in_sync), "saved": int(time.time())}, f)
    os.replace(path + ".part", path)


# ── Plan ───────────────────────────────────────────────────────────────────────

def plan(local, stored, last_in_sync, direction):
    """Decide each file's action. Pure: no I/O, so the rules are easy to test.

    local: {rel: (size, mtime_ns)}; stored: {rel: manifest entry}; last_in_sync: paths that were on both
    sides after the last sync. Returns {"upload": [...], "download": [...], "same": [...], "kept_cold":
    [...], "skipped": [(rel, why)]}.

    - Only here: upload.
    - Only in storage: download. In two-way sync, a file that was in sync last time and is gone locally
      now was deleted here on purpose, so it stays in storage only ("kept_cold"). Download from storage
      restores those too. Deletions are never mirrored to the storage.
    - Both: same size and mtime (within MTIME_SLACK_NS) is in sync; otherwise the newer side wins.
      Same mtime but another size is a conflict and is skipped. A one-way run never overwrites the newer
      side.
    """
    if direction not in DIRECTIONS:
        raise ColdStorageError(f"unknown direction {direction!r}")
    up_ok, down_ok = direction in ("both", "upload"), direction in ("both", "download")
    out = {"upload": [], "download": [], "same": [], "kept_cold": [], "skipped": []}
    for rel in sorted(set(local) | set(stored)):
        lo, st = local.get(rel), stored.get(rel)
        if st is None:
            if up_ok:
                out["upload"].append(rel)
            continue
        if lo is None:
            if direction == "both" and rel in last_in_sync:
                out["kept_cold"].append(rel)
            elif down_ok:
                out["download"].append(rel)
            continue
        size, mtime = lo
        diff = mtime - st["mtime_ns"]
        if abs(diff) <= MTIME_SLACK_NS:
            if size == st["size"]:
                out["same"].append(rel)
            else:
                out["skipped"].append((rel, "conflict: same time, different size"))
        elif diff > 0:
            if up_ok:
                out["upload"].append(rel)
            else:
                out["skipped"].append((rel, "newer here; not overwritten by a download"))
        else:
            if down_ok:
                out["download"].append(rel)
            else:
                out["skipped"].append((rel, "newer in storage; not overwritten by an upload"))
    return out


# ── Run ────────────────────────────────────────────────────────────────────────

def _free(path):
    return shutil.disk_usage(path).free


class Syncer:
    def __init__(self, local_dir, root, key, codec="gzip", level=None, verify=True, log=print, progress=None):
        self.local_dir, self.root, self.key = local_dir, root, key
        self.codec, self.level, self.verify = codec, level, verify
        self.log, self.progress = log, progress or (lambda done, total, msg: None)
        self.manifest = Manifest(root, key).load()
        self.garbage = []
        self.last_save = time.monotonic()

    def checkpoint(self, force=False):
        if force or time.monotonic() - self.last_save >= SAVE_EVERY_S:
            self.manifest.save()
            self.last_save = time.monotonic()
            for oid in self.garbage:
                try:
                    os.unlink(object_path(self.root, oid))
                except OSError:
                    pass
            self.garbage = []

    def upload(self, rel, local_stat):
        src = os.path.join(self.local_dir, safe_rel(rel))
        size, mtime = local_stat
        if _free(self.root) < size + RESERVE_BYTES:
            raise ColdStorageError(f"not enough room in the storage for a {size} byte file")
        oid = new_object_id(self.manifest.ids())
        dst = object_path(self.root, oid)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        part = dst + ".part"
        try:
            sha, plain, stored = compress_file(src, part, self.codec, self.level)
            st = os.stat(src)
            if (st.st_size, st.st_mtime_ns) != (size, mtime) or plain != size:
                os.unlink(part)
                return "changed while uploading; next sync"
            if self.verify:
                vsha, vsize = decompress_file(part, None, self.codec)
                if (vsha, vsize) != (sha, plain):
                    os.unlink(part)
                    raise ColdStorageError(f"read-back check failed for {rel}")
            os.replace(part, dst)
        except BaseException:
            if os.path.exists(part):
                os.unlink(part)
            raise
        old = self.manifest.files.get(rel)
        if old:
            self.garbage.append(old["id"])
        self.manifest.files[rel] = {"id": oid, "size": size, "mtime_ns": mtime, "sha256": sha,
                                    "stored": stored, "codec": self.codec, "at": int(time.time())}
        return None

    def download(self, rel):
        e = self.manifest.files[rel]
        dst = os.path.join(self.local_dir, safe_rel(rel))
        if not _inside(dst, self.local_dir):
            raise ColdStorageError(f"{rel} would land outside the local folder")
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        if _free(os.path.dirname(dst)) < e["size"] + RESERVE_BYTES:
            raise ColdStorageError(f"not enough room in the local folder for {rel} ({e['size']} bytes)")
        part = os.path.join(os.path.dirname(dst), PART_PREFIX + secrets.token_hex(6) + ".part")
        try:
            sha, size = decompress_file(object_path(self.root, e["id"]), part, e["codec"])
            if (sha, size) != (e["sha256"], e["size"]):
                raise ColdStorageError(f"stored copy of {rel} doesn't match its checksum; nothing was replaced")
            os.utime(part, ns=(e["mtime_ns"], e["mtime_ns"]))
            os.replace(part, dst)
        finally:
            if os.path.exists(part):
                os.unlink(part)

    def orphans(self):
        """Objects in the storage that the manifest doesn't reference (an interrupted run leaves these)."""
        ids, found = self.manifest.ids(), []
        base = os.path.join(self.root, OBJECTS)
        if os.path.isdir(base):
            for sub in sorted(os.listdir(base)):
                for name in sorted(os.listdir(os.path.join(base, sub))):
                    if name not in ids:
                        found.append(os.path.join(base, sub, name))
        return found


def run(cfg, mode, log=print, progress=None, zfs=None, forbidden_dirs=()):
    """One cold storage run. mode: preview | sync | upload | download | check | verify | cleanup.
    cfg keys: local_dir, storage_path, zfs_dataset, zfs_manage, zfs_keep_unlocked, zfs_command, key_file,
    compression, compression_level, skip_verify. Returns a summary dict (no opaque ids in it)."""
    local_dir = (cfg.get("local_dir") or "").strip()
    if not local_dir or not os.path.isabs(local_dir):
        raise ColdStorageError("set Local folder to the absolute path of the folder to sync")
    if not os.path.isdir(local_dir):
        raise ColdStorageError(f"local folder {local_dir} doesn't exist")
    local_dir = os.path.realpath(local_dir)
    codec = (cfg.get("compression") or "gzip").strip().lower()
    level = cfg.get("compression_level")
    level = int(level) if str(level or "").strip() else None
    _compressor(codec, level)  # fail early on a bad setting
    key_file = (cfg.get("key_file") or "").strip()
    storage = (cfg.get("storage_path") or "").strip()
    key = read_key_file(key_file, [local_dir] + ([storage] if storage else []) + list(forbidden_dirs))
    direction = {"sync": "both", "preview": "both", "upload": "upload", "download": "download"}.get(mode)
    progress = progress or (lambda done, total, msg: None)

    with StorageSession(cfg, key_file, zfs=zfs, log=log) as session:
        root = session.root
        if _inside(root, local_dir) or _inside(local_dir, root):
            raise ColdStorageError("the local folder and the storage folder must not contain each other")
        if _inside(key_file, root):
            raise ColdStorageError("keep the key file outside the storage")
        s = Syncer(local_dir, root, key, codec, level, verify=not cfg.get("skip_verify"), log=log,
                   progress=progress)
        summary = {"mode": mode, "local_dir": local_dir, "stored_files": len(s.manifest.files),
                   "stored_bytes": sum(e["size"] for e in s.manifest.files.values()),
                   "stored_compressed_bytes": sum(e["stored"] for e in s.manifest.files.values())}

        if mode in ("check", "verify", "cleanup"):
            orphans = s.orphans()
            summary["orphans"] = len(orphans)
            summary["storage_free_bytes"] = _free(root)
            if mode == "verify":
                bad, total = [], len(s.manifest.files)
                for i, (rel, e) in enumerate(sorted(s.manifest.files.items())):
                    progress(i, total, "verifying")
                    try:
                        if decompress_file(object_path(root, e["id"]), None, e["codec"]) != (e["sha256"], e["size"]):
                            bad.append(rel)
                    except (OSError, ColdStorageError, zlib.error, lzma.LZMAError) as err:
                        bad.append(rel)
                        log(f"{rel}: {err}", "w")
                summary["damaged"] = bad
                log(f"Verified {total - len(bad)}/{total} stored files" + (f"; damaged: {bad}" if bad else ""),
                    "e" if bad else "i")
            if mode == "cleanup":
                for p in orphans:
                    os.unlink(p)
                summary["removed_orphans"] = len(orphans)
                log(f"Removed {len(orphans)} unreferenced objects")
            return summary

        local, skipped_links = scan_local(local_dir)
        last = load_state(local_dir)
        p = plan(local, s.manifest.files, last, direction)
        summary.update({k: len(v) for k, v in p.items()})
        summary["upload_bytes"] = sum(local[r][0] for r in p["upload"])
        summary["download_bytes"] = sum(s.manifest.files[r]["size"] for r in p["download"])
        summary["skipped_detail"] = p["skipped"][:200] + [(r, "symlink or special file") for r in skipped_links[:50]]
        summary["pending"] = {"upload": p["upload"][:500], "download": p["download"][:500]}
        if mode == "preview":
            return summary

        total, done, errors, uploaded, downloaded = len(p["upload"]) + len(p["download"]), 0, [], [], []
        try:
            for rel in p["upload"]:
                progress(done, total, f"uploading {rel}")
                try:
                    why = s.upload(rel, local[rel])
                    if why:
                        summary["skipped_detail"].append((rel, why))
                    else:
                        uploaded.append(rel)
                        log(f"Uploaded {rel}", "d")
                except (OSError, ColdStorageError, zlib.error, lzma.LZMAError) as e:
                    errors.append((rel, str(e)))
                    log(f"Upload failed for {rel}: {e}", "e")
                    if isinstance(e, ColdStorageError) and "not enough room" in str(e):
                        break
                done += 1
                s.checkpoint()
            for rel in p["download"]:
                progress(done, total, f"downloading {rel}")
                try:
                    s.download(rel)
                    downloaded.append(rel)
                    log(f"Downloaded {rel}", "d")
                except (OSError, ColdStorageError, zlib.error, lzma.LZMAError) as e:
                    errors.append((rel, str(e)))
                    log(f"Download failed for {rel}: {e}", "e")
                    if isinstance(e, ColdStorageError) and "not enough room" in str(e):
                        break
                done += 1
        finally:
            s.checkpoint(force=True)
        progress(total, total, "done")

        # what's on both sides now: the base for spotting local deletions next time
        now_local, _ = scan_local(local_dir)
        in_sync = set()
        for rel, e in s.manifest.files.items():
            lo = now_local.get(rel)
            if lo and lo[0] == e["size"] and abs(lo[1] - e["mtime_ns"]) <= MTIME_SLACK_NS:
                in_sync.add(rel)
        save_state(local_dir, in_sync)

        summary.update({"uploaded": len(uploaded), "downloaded": len(downloaded),
                        "downloaded_paths": downloaded[:500], "errors": errors[:200],
                        "stored_files": len(s.manifest.files),
                        "stored_bytes": sum(e["size"] for e in s.manifest.files.values()),
                        "stored_compressed_bytes": sum(e["stored"] for e in s.manifest.files.values())})
        return summary


# ── CLI ────────────────────────────────────────────────────────────────────────

def main(argv=None):
    ap = argparse.ArgumentParser(description="MRStash Cold Storage: sync a folder with an encrypted ZFS dataset")
    ap.add_argument("mode", choices=["preview", "sync", "upload", "download", "check", "verify", "cleanup"])
    ap.add_argument("--local", required=True, help="local folder to sync")
    ap.add_argument("--storage", default="", help="storage folder (default: the dataset's mountpoint)")
    ap.add_argument("--dataset", default="", help="encrypted ZFS dataset, e.g. tank/stash-cold")
    ap.add_argument("--key-file", required=True, help="file holding the dataset key")
    ap.add_argument("--manage", action="store_true", help="load the key and mount the dataset if needed")
    ap.add_argument("--keep-unlocked", action="store_true", help="don't lock the dataset again afterwards")
    ap.add_argument("--zfs-command", default="zfs", help='e.g. "sudo -n zfs"')
    ap.add_argument("--compression", default="gzip", choices=codecs_available())
    ap.add_argument("--level", default="")
    ap.add_argument("--skip-verify", action="store_true")
    a = ap.parse_args(argv)
    cfg = {"local_dir": a.local, "storage_path": a.storage, "zfs_dataset": a.dataset, "key_file": a.key_file,
           "zfs_manage": a.manage, "zfs_keep_unlocked": a.keep_unlocked, "zfs_command": a.zfs_command,
           "compression": a.compression, "compression_level": a.level, "skip_verify": a.skip_verify}

    def log(msg, level="i"):
        print(("" if level in "id" else level.upper() + ": ") + msg, file=sys.stderr)

    try:
        summary = run(cfg, a.mode, log=log)
    except ColdStorageError as e:
        log(str(e), "e")
        return 1
    print(json.dumps(summary, indent=2))
    return 1 if summary.get("errors") or summary.get("damaged") else 0


if __name__ == "__main__":
    sys.exit(main())

"""MRStash Cold Storage engine: syncs local folders with one NAS folder or encrypted ZFS dataset.

Standard library only, so it runs inside Stash's plugin environment and from a shell on the host.
The Stash plugin (MRStashColdStorage.py) and the CLI at the bottom both call `run()`. What differs between the two
sides (scan, state file, moves, rules, comparison) is worked out in colddelta.py.

Storage layout (everything below the storage root):

    format                 {"format": 1}: tells this tool the folder is a cold store
    manifest.bin           the sealed manifest: original paths -> opaque object ids (see seal())
    manifest.bin.prev      the previous manifest, kept as a fallback
    objects/ab/ab12...ef   one compressed file per object; 32 random hex digits, no extension
    .lock                  present while a sync runs

Nothing in the storage carries an original name, title, path or extension. Object names are random,
not derived from content or names. The mapping back lives only in manifest.bin ("<folder name>/<path in it>" -> object), which is compressed
and then sealed with a key derived from the key file (the same file that unlocks the ZFS dataset).

The storage is reached through a store object with paths relative to its root: LocalStore (a folder on this
machine, normally an encrypted ZFS dataset) or smbnas.SmbStore (a NAS folder, with a user name and a password).
On a NAS the objects themselves are encrypted too (AES-256-GCM, see EncryptedWriter), since nothing there is known
to be encrypted at rest.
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

import coldcrypt
import smbnas
from colddelta import (ALLOWED, DIRECTIONS, MTIME_SLACK_NS, PART_PREFIX, STATE_FILE, UNFINISHED, UNLISTED,  # noqa: F401
                       ColdStorageError, Hasher, Report, Roots, STATES, State, States, classify, drive_warnings, find_moves, make_plan,
                       matches, plan, scan_local, scan_roots, tag)

try:  # Python 3.14+
    from compression import zstd as _zstd
except ImportError:  # pragma: no cover - depends on the Python version
    _zstd = None

FORMAT = 1
MANIFEST_FORMATS = (1, 2)                 # 1: one folder without a name; 2: paths start with a folder's name
FORMAT_FILE = "format"
MANIFEST = "manifest.bin"
MANIFEST_PREV = "manifest.bin.prev"
OBJECTS = "objects"
LOCK = ".lock"
CHUNK = 1024 * 1024
RESERVE_BYTES = 1024 ** 3                 # keep 1 GB free on either side
SAVE_EVERY_S = 30                         # save the manifest at least this often during a sync
STALE_LOCK_S = 24 * 3600

FILE_ERRORS = (OSError, ColdStorageError, zlib.error, lzma.LZMAError)   # one file failed; the run goes on


# ── Stores ─────────────────────────────────────────────────────────────────────

class _LocalFile:
    def __init__(self, path, mode):
        self.f = open(path, mode)
        self.read, self.write = self.f.read, self.f.write

    def finish(self):
        self.f.flush()
        os.fsync(self.f.fileno())

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.f.close()


class LocalStore:
    """A storage folder on this machine. Relative paths use "/"; smbnas.SmbStore has the same methods."""

    def __init__(self, root):
        self.name = root

    def path(self, rel):
        return os.path.join(self.name, *rel.split("/")) if rel else self.name

    def exists(self, rel):
        return os.path.exists(self.path(rel))

    def mkdir(self, rel):
        os.makedirs(self.path(rel), exist_ok=True)

    def listdir(self, rel=""):
        return os.listdir(self.path(rel))

    def size(self, rel):
        return os.path.getsize(self.path(rel))

    def open_read(self, rel):
        return _LocalFile(self.path(rel), "rb")

    def open_write(self, rel):
        return _LocalFile(self.path(rel), "wb")

    def read(self, rel):
        with open(self.path(rel), "rb") as f:
            return f.read()

    def write(self, rel, data, new=False):
        flags = os.O_CREAT | os.O_WRONLY | (os.O_EXCL if new else os.O_TRUNC)
        with os.fdopen(os.open(self.path(rel), flags, 0o600 if new else 0o666), "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())

    def replace(self, src, dst):
        os.replace(self.path(src), self.path(dst))

    def unlink(self, rel):
        os.unlink(self.path(rel))

    def free(self):
        return _free(self.name)


def _unlink_quietly(store, rel):
    try:
        store.unlink(rel)
    except OSError:
        pass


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


def compress_stream(src, out, codec, level=None):
    """Compress the file src into out (anything with write). Returns (sha256 of the original, original size)."""
    comp, h, size = _compressor(codec, level), hashlib.sha256(), 0
    with open(src, "rb") as fi:
        while True:
            buf = fi.read(CHUNK)
            if not buf:
                break
            h.update(buf)
            size += len(buf)
            out.write(comp.compress(buf))
    out.write(comp.flush())
    return h.hexdigest(), size


def decompress_stream(src, out, codec):
    """Decompress src (anything with read) into out (None: only hash it). Returns (sha256, size) of the original."""
    dec, h, size = _decompressor(codec), hashlib.sha256(), 0

    def put(data):
        nonlocal size
        h.update(data)
        size += len(data)
        if out:
            out.write(data)

    while True:
        buf = src.read(CHUNK)
        if not buf:
            break
        put(dec.decompress(buf))
    if codec == "gzip":
        put(dec.flush())
    if not dec.eof:
        raise ColdStorageError("compressed object is truncated")
    return h.hexdigest(), size


def compress_file(src, dst, codec, level=None):
    """Compress src into dst. Returns (sha256 of the original, original size, compressed size)."""
    with _LocalFile(dst, "wb") as fo:
        sha, size = compress_stream(src, fo, codec, level)
        fo.finish()
    return sha, size, os.path.getsize(dst)


def decompress_file(src, dst, codec):
    """Decompress src into dst (None: only hash it). Returns (sha256, size) of the original."""
    with open(src, "rb") as fi:
        return _decompress_to(fi, dst, codec)


def _decompress_to(fi, dst, codec):
    if not dst:
        return decompress_stream(fi, None, codec)
    with _LocalFile(dst, "wb") as fo:
        result = decompress_stream(fi, fo, codec)
        fo.finish()
    return result


# ── Object encryption (NAS) ────────────────────────────────────────────────────
# magic + 16-byte random salt, then the compressed stream in 1 MiB chunks, each AES-256-GCM with its tag after it.
# Every object has its own key: HKDF-SHA256(key file, salt, "mrstash-coldstorage object v1"). Nonce: the chunk
# number. Associated data: the header, the object id and 1 on the last chunk (else 0), so chunks can't be dropped,
# reordered, or moved to another object.

ENC = "aes-256-gcm"
ENC_MAGIC = b"MRCO\x01"
ENC_SALT = 16
ENC_TAG = 16


class _Cipher:
    def __init__(self, key_material, oid, salt):
        self.key = coldcrypt.hkdf(key_material, b"mrstash-coldstorage object v1", 32, salt)
        self.aad = ENC_MAGIC + salt + oid.encode()
        self.n = 0

    def _next(self, last):
        nonce, self.n = self.n.to_bytes(12, "big"), self.n + 1
        return nonce, self.aad + bytes([1 if last else 0])

    def seal(self, data, last):
        nonce, aad = self._next(last)
        ct, tag = coldcrypt.gcm(True, self.key, nonce, aad, data)
        return ct + tag

    def open(self, blob, last):
        nonce, aad = self._next(last)
        try:
            return coldcrypt.gcm(False, self.key, nonce, aad, blob[:-ENC_TAG], blob[-ENC_TAG:])
        except coldcrypt.CryptoError:
            raise ColdStorageError("the stored object is damaged or was written with another key") from None


class EncryptedWriter:
    def __init__(self, f, key_material, oid):
        salt = os.urandom(ENC_SALT)
        self.f, self.buf, self.cipher = f, bytearray(), _Cipher(key_material, oid, salt)
        f.write(ENC_MAGIC + salt)

    def write(self, data):
        self.buf += data
        while len(self.buf) > CHUNK:
            self.f.write(self.cipher.seal(self.buf[:CHUNK], False))
            del self.buf[:CHUNK]

    def finish(self):
        self.f.write(self.cipher.seal(self.buf, True))
        self.buf = bytearray()
        self.f.finish()


class DecryptedReader:
    def __init__(self, f, key_material, oid):
        self.f, self.buf, self.end, self.done = f, bytearray(), False, False
        self._fill(len(ENC_MAGIC) + ENC_SALT)
        head = bytes(self.buf[:len(ENC_MAGIC) + ENC_SALT])
        if len(head) != len(ENC_MAGIC) + ENC_SALT or not head.startswith(ENC_MAGIC):
            raise ColdStorageError("the stored object is damaged")
        del self.buf[:len(head)]
        self.cipher = _Cipher(key_material, oid, head[len(ENC_MAGIC):])

    def _fill(self, n):
        while len(self.buf) < n and not self.end:
            piece = self.f.read(CHUNK)
            self.end = not piece
            self.buf += piece

    def read(self, _n=None):
        """The next chunk, b"" at the end (whatever size is asked for)."""
        if self.done:
            return b""
        full = CHUNK + ENC_TAG
        self._fill(full + 1)
        self.done = len(self.buf) <= full
        blob = bytes(self.buf[:full])
        del self.buf[:full]
        if len(blob) < ENC_TAG:
            raise ColdStorageError("compressed object is truncated")
        return self.cipher.open(blob, self.done)


# ── Opaque names ───────────────────────────────────────────────────────────────

def new_object_id(taken=()):
    while True:
        oid = secrets.token_hex(16)
        if oid not in taken:
            return oid


def object_rel(oid):
    if len(oid) != 32 or any(c not in "0123456789abcdef" for c in oid):
        raise ColdStorageError(f"bad object id in the manifest: {oid!r}")
    return f"{OBJECTS}/{oid[:2]}/{oid}"


def object_path(root, oid):
    return os.path.join(root, *object_rel(oid).split("/"))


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
        raise ColdStorageError("set Key file: the path to the file that unlocks the ZFS dataset")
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
    """Opens the storage for one run (.store). A NAS (cfg nas_path): logs in with nas_user and nas_password.
    Otherwise checks (and if managed, unlocks and mounts) the encrypted dataset
    and takes the storage lock. On exit releases the lock and locks the dataset again if it opened it."""

    def __init__(self, cfg, key_file, zfs=None, log=print, create=True):
        self.cfg, self.key_file, self.log, self.create = cfg, key_file, log, create
        cmd = cfg.get("zfs_command") or "zfs"
        self.zfs = zfs or Zfs(cmd.split() if isinstance(cmd, str) else cmd)
        self.dataset = (cfg.get("zfs_dataset") or "").strip()
        self.root = (cfg.get("storage_path") or "").strip()
        self.nas = (cfg.get("nas_path") or "").strip()
        self.store = None
        self.opened_key = self.mounted = self.locked = False

    def __enter__(self):
        try:
            if self.nas:
                self.store = open_nas(self.cfg)
            else:
                self._open_dataset()
                self._check_root()
                self.store = LocalStore(self.root)
            check_format(self.store, self.create)
            self._take_lock()
        except BaseException:
            self._close()
            raise
        return self

    def __exit__(self, *exc):
        if self.locked:
            _unlink_quietly(self.store, LOCK)
        self._close()
        return False

    def _close(self):
        if not self.nas:
            self._close_dataset()
        elif self.store:
            self.store.close()

    def _open_dataset(self):
        if not self.dataset:
            self.log("No ZFS dataset set: the storage folder is used as it is and its encryption isn't checked. "
                     "Set ZFS dataset so the plugin can check that it's encrypted.", "w")
            return
        p = self.zfs.props(self.dataset)
        if p.get("encryption", "off") in ("off", "-", ""):
            raise ColdStorageError(f"ZFS dataset {self.dataset} isn't encrypted; cold storage needs an "
                                   f"encrypted dataset (see README, 'Using an encrypted ZFS dataset instead')")
        manage = self.cfg.get("zfs_manage")
        if p.get("keystatus") != "available":
            if not manage:
                raise ColdStorageError(f"the key of {self.dataset} isn't loaded. Load it on the host "
                                       f"(zfs load-key {self.dataset}) or switch on 'Unlock the dataset' (Advanced)")
            self.zfs.load_key(self.dataset, self.key_file)
            self.opened_key = True
            self.log(f"Loaded the key of {self.dataset}")
        if p.get("mounted") != "yes":
            if not manage:
                raise ColdStorageError(f"{self.dataset} isn't mounted. Mount it on the host "
                                       f"(zfs mount {self.dataset}) or switch on 'Unlock the dataset' (Advanced)")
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
            raise ColdStorageError("enter the NAS network path (or, under Advanced, a ZFS dataset or storage folder)")
        if not os.path.isabs(self.root):
            raise ColdStorageError(f"the storage folder must be an absolute path: {self.root!r}")
        if not os.path.isdir(self.root):
            raise ColdStorageError(f"storage folder {self.root} doesn't exist (is the dataset mounted?)")

    def _take_lock(self):
        path = self.store.path(LOCK)
        info = json.dumps({"host": socket.gethostname(), "pid": os.getpid(), "since": int(time.time())})
        for _ in range(2):
            try:
                self.store.write(LOCK, info.encode(), new=True)
            except FileExistsError:
                try:
                    held = json.loads(self.store.read(LOCK))
                except (OSError, ValueError):
                    held = {}
                if time.time() - held.get("since", 0) > STALE_LOCK_S:
                    self.log(f"Removing a stale storage lock from {held}", "w")
                    self.store.unlink(LOCK)
                    continue
                raise ColdStorageError(f"another sync is running ({held}); if it isn't, delete {path}") from None
            self.locked = True
            return
        raise ColdStorageError(f"couldn't take the storage lock {path}")


def check_format(store, create=True):
    """Is this folder a cold store, or empty (then it becomes one, with `create`)? Anything else is refused."""
    if store.exists(FORMAT_FILE):
        version = json.loads(store.read(FORMAT_FILE)).get("format")
        if version != FORMAT:
            raise ColdStorageError(f"{store.name} uses cold storage format {version}; this plugin reads {FORMAT}")
    elif any(n for n in store.listdir() if n[0] not in ".#@"):     # "@eaDir", "#recycle": made by the NAS itself
        raise ColdStorageError(f"storage folder {store.name} isn't empty and isn't a cold store; "
                               f"point it at an empty folder")
    elif create:
        store.write(FORMAT_FILE, json.dumps({"format": FORMAT}).encode())


# ── NAS ────────────────────────────────────────────────────────────────────────

def open_nas(cfg):
    """The connected SmbStore for cfg's nas_path, nas_user and nas_password."""
    ok, why = coldcrypt.available()
    if not ok:
        raise ColdStorageError(f"can't encrypt files for the NAS here: {why}")
    try:
        store = smbnas.SmbStore(cfg["nas_path"], cfg.get("nas_user") or "", cfg.get("nas_password") or "")
    except ValueError as e:
        raise ColdStorageError(str(e)) from None
    if not cfg.get("nas_user"):
        raise ColdStorageError("enter the NAS user name")
    if not cfg.get("nas_password"):
        raise ColdStorageError("enter the NAS password")
    try:
        return store.connect()
    except OSError as e:
        store.close()
        raise ColdStorageError(f"{store.name}: {e}") from None


def test_nas(cfg):
    """Test connection: log in, write, read back and delete a file, and check the key against what's stored there.
    Returns {"path", "free_bytes", "stored_files", "stored_folders"}."""
    key = read_key_file((cfg.get("key_file") or "").strip())
    store = open_nas(cfg)
    try:
        check_format(store, create=False)
        probe, data = f".mrcs-test-{secrets.token_hex(6)}", os.urandom(4096)
        try:
            store.write(probe, data)
            if store.read(probe) != data:
                raise ColdStorageError("a test file came back changed")
        finally:
            _unlink_quietly(store, probe)
        if store.exists(probe):
            raise ColdStorageError("this user can write but not delete files there; cold storage needs both")
        manifest = Manifest(store, key).load()
        return {"path": store.name, "free_bytes": store.free(), "stored_files": len(manifest.files),
                "stored_folders": manifest.folders()}
    except OSError as e:
        raise ColdStorageError(f"{store.name}: {e}") from None
    finally:
        store.close()


# ── Manifest ───────────────────────────────────────────────────────────────────

class Manifest:
    def __init__(self, store, key):
        self.store, self.key = LocalStore(store) if isinstance(store, str) else store, key
        self.files, self.format = {}, 1

    def load(self):
        if not self.store.exists(MANIFEST):
            if self.store.exists(OBJECTS) and self.store.listdir(OBJECTS):
                raise ColdStorageError(f"{self.store.name} has objects but no manifest; restore {MANIFEST} from "
                                       f"{MANIFEST_PREV} or a snapshot before syncing")
            self.files = {}
            return self
        data = json.loads(unseal(self.key, self.store.read(MANIFEST)))
        self.format = data.get("format")
        if self.format not in MANIFEST_FORMATS:
            raise ColdStorageError(f"manifest format {self.format} isn't supported; update this plugin")
        self.files = data.get("files") or {}
        for rel, e in self.files.items():
            safe_rel(rel)
            if self.format == 2 and "/" not in rel:
                raise ColdStorageError(f"bad path in the manifest: {rel!r}")
            object_rel(e["id"])
        return self

    def save(self):
        blob = seal(self.key, json.dumps({"format": self.format, "saved": int(time.time()), "files": self.files},
                                         separators=(",", ":"), sort_keys=True).encode())
        self.store.write(MANIFEST + ".part", blob)
        if self.store.exists(MANIFEST):
            self.store.replace(MANIFEST, MANIFEST_PREV)
        self.store.replace(MANIFEST + ".part", MANIFEST)

    def ids(self):
        return {e["id"] for e in self.files.values()}

    def folders(self):
        """[{"name", "files", "bytes", "compressed"}]: what's stored for each folder. Format 1 has one, named ""."""
        out = {}
        for rel, e in self.files.items():
            name = rel.partition("/")[0] if self.format == 2 else ""
            f = out.setdefault(name, {"name": name, "files": 0, "bytes": 0, "compressed": 0})
            f["files"] += 1
            f["bytes"] += e["size"]
            f["compressed"] += e["stored"]
        return sorted(out.values(), key=lambda f: f["name"].casefold())

    def fit(self, roots, owner):
        """Make the paths fit the folders to store: a manifest from before folders had names (format 1) gets its
        folder's name in front of every path. owner: that folder's name; "" when nothing says which one it was, None when
        it was taken off the list. Only in memory until the next save."""
        if not self.files:
            self.format = 2 if roots.named else 1
        elif roots.named and self.format == 1:
            if owner == "" and len(roots.folders) == 1:
                owner = roots.folders[0][0]
            if not owner:
                raise ColdStorageError("the files in this storage were stored by an earlier version, from a single folder, and "
                                       "it isn't clear which of your folders that is. Have only that folder in the list, run a "
                                       "sync or a backup once, then add the others")
            self.files = {f"{owner}/{rel}": e for rel, e in self.files.items()}
            self.format = 2
        elif not roots.named and self.format == 2:
            raise ColdStorageError("this storage holds folders with names; say which one this is (--folder NAME=PATH): "
                                   + ", ".join(f["name"] for f in self.folders()))


# ── Run ────────────────────────────────────────────────────────────────────────

def _free(path):
    return shutil.disk_usage(path).free


class Syncer:
    def __init__(self, roots, store, key, codec="gzip", level=None, verify=True, log=print, progress=None,
                 encrypt=False):
        self.roots, self.store, self.key, self.encrypt = roots, store, key, encrypt
        self.codec, self.level, self.verify = codec, level, verify
        self.log, self.progress = log, progress or (lambda done, total, msg: None)
        self.manifest = Manifest(store, key).load()
        self.garbage = []
        self.last_save = time.monotonic()

    def listed(self):
        """The manifest's entries of the folders in the list. The others are another machine's, or were taken off."""
        return {rel: e for rel, e in self.manifest.files.items() if rel in self.roots}

    def checkpoint(self, force=False):
        """Save the manifest when it's time, then delete the objects it no longer needs. True when it did."""
        due = force or time.monotonic() - self.last_save >= SAVE_EVERY_S
        if due:
            self.manifest.save()
            self.last_save = time.monotonic()
            for oid in self.garbage:
                _unlink_quietly(self.store, object_rel(oid))
            self.garbage = []
        return due

    def delete(self, rels):
        """Delete stored files for good. The manifest goes first, so it never names an object that's gone. Saving it
        once more afterwards makes manifest.bin.prev one without them too. Returns how many objects wouldn't go
        (unreferenced now: Clean up storage removes them)."""
        gone = [self.manifest.files.pop(rel)["id"] for rel in rels]
        self.manifest.save()
        left = 0
        for i, oid in enumerate(gone):
            self.progress(i, len(gone), "deleting from storage")
            try:
                self.store.unlink(object_rel(oid))
            except FileNotFoundError:
                pass
            except OSError as e:
                if getattr(e, "lost", False):
                    left += len(gone) - i
                    self.log(f"The storage went away while deleting: {e}", "e")
                    return left
                left += 1
        self.manifest.save()
        return left

    def read_object(self, rel, oid, codec, enc, dst=None):
        """Decrypt (when enc) and decompress a stored file into dst (None: only hash it) -> (sha256, size)."""
        if enc not in (None, ENC):
            raise ColdStorageError(f"an object was encrypted with {enc!r}, which this version can't read")
        with self.store.open_read(rel) as f:
            return _decompress_to(DecryptedReader(f, self.key, oid) if enc else f, dst, codec)

    def upload(self, rel, local_stat):
        src = self.roots.path(rel)
        size, mtime = local_stat
        if self.store.free() < size + RESERVE_BYTES:
            raise ColdStorageError(f"not enough room in the storage for a {size} byte file")
        oid = new_object_id(self.manifest.ids())
        dst = object_rel(oid)
        self.store.mkdir(OBJECTS)
        self.store.mkdir(dst.rpartition("/")[0])
        part, enc = dst + ".part", ENC if self.encrypt else None
        try:
            with self.store.open_write(part) as f:
                out = EncryptedWriter(f, self.key, oid) if enc else f
                sha, plain = compress_stream(src, out, self.codec, self.level)
                out.finish()
            st = os.stat(src)
            if (st.st_size, st.st_mtime_ns) != (size, mtime) or plain != size:
                self.store.unlink(part)
                return "changed while uploading; next sync"
            if self.verify and self.read_object(part, oid, self.codec, enc) != (sha, plain):
                raise ColdStorageError(f"read-back check failed for {rel}")
            stored = self.store.size(part)
            self.store.replace(part, dst)
        except BaseException:
            _unlink_quietly(self.store, part)
            raise
        old = self.manifest.files.get(rel)
        if old:
            self.garbage.append(old["id"])
        self.manifest.files[rel] = {"id": oid, "size": size, "mtime_ns": mtime, "sha256": sha,
                                    "stored": stored, "codec": self.codec, "at": int(time.time())}
        if enc:
            self.manifest.files[rel]["enc"] = enc
        return None

    def download(self, rel):
        e = self.manifest.files[rel]
        safe_rel(rel)
        dst = self.roots.path(rel)
        if not _inside(dst, self.roots.by_name[self.roots.name(rel)]):
            raise ColdStorageError(f"{rel} would land outside the local folder")
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        if _free(os.path.dirname(dst)) < e["size"] + RESERVE_BYTES:
            raise ColdStorageError(f"not enough room in the local folder for {rel} ({e['size']} bytes)")
        part = os.path.join(os.path.dirname(dst), PART_PREFIX + secrets.token_hex(6) + ".part")
        try:
            sha, size = self.read_object(object_rel(e["id"]), e["id"], e["codec"], e.get("enc"), part)
            if (sha, size) != (e["sha256"], e["size"]):
                raise ColdStorageError(f"stored copy of {rel} doesn't match its checksum; nothing was replaced")
            os.utime(part, ns=(e["mtime_ns"], e["mtime_ns"]))
            os.replace(part, dst)
        finally:
            if os.path.exists(part):
                os.unlink(part)

    def orphans(self):
        """Objects in the storage that the manifest doesn't reference (an interrupted run leaves these)."""
        return self.objects()[0]

    def objects(self):
        """(unreferenced objects, how many objects the manifest names that aren't there)"""
        ids, found, here = self.manifest.ids(), [], set()
        if self.store.exists(OBJECTS):
            for sub in sorted(self.store.listdir(OBJECTS)):
                if sub.startswith("@"):           # Synology's own folders
                    continue
                for n in sorted(self.store.listdir(f"{OBJECTS}/{sub}")):
                    if n in ids:
                        here.add(n)
                    elif not n.startswith("@"):
                        found.append(f"{OBJECTS}/{sub}/{n}")
        return found, len(ids - here)


def _ends_run(e):
    """No use trying the other files: no room, or the NAS is gone."""
    return getattr(e, "lost", False) or isinstance(e, ColdStorageError) and "not enough room" in str(e)


DIRECTION_OF = {"sync": "both", "preview": "both", "upload": "upload", "download": "download"}
READ_ONLY = ("preview", "compare")


def run(cfg, mode, log=print, progress=None, zfs=None, forbidden_dirs=(), selection=None, confirmed=False,
        drive_ok=False, tally=None):
    """One cold storage run. mode: preview | sync | upload | download | check | verify | cleanup | compare, or with a
    selection (Report.selection) keep | restore | delete. delete also needs confirmed, and drive_ok when files may be
    missing because a drive isn't mounted.
    cfg keys: folders ([{"name", "path", "on"}]; or local_dir, one folder without a name), only (names of the folders to
    do; default: those that are on. Moves are followed between all of them, and compare always looks at all), owner (see
    Manifest.fit), nas_path + nas_user + nas_password (a NAS; wins over the ZFS keys), storage_path, zfs_dataset, zfs_manage,
    zfs_keep_unlocked, zfs_command, key_file, compression, compression_level, skip_verify, report_file (the comparison,
    rewritten by every run that looks at both sides except preview), hash_cache.
    tally: a dict to fill with {folder name: {"done": files, "total": files}} while files are transferred.
    Returns a summary dict (no opaque ids in it)."""
    tally = {} if tally is None else tally
    roots, only = _folders_of(cfg, mode)
    codec = (cfg.get("compression") or "gzip").strip().lower()
    level = cfg.get("compression_level")
    level = int(level) if str(level or "").strip() else None
    _compressor(codec, level)  # fail early on a bad setting
    key_file = (cfg.get("key_file") or "").strip()
    nas = bool((cfg.get("nas_path") or "").strip())
    storage = "" if nas else (cfg.get("storage_path") or "").strip()
    key = read_key_file(key_file, list(roots.by_name.values()) + ([storage] if storage else []) + list(forbidden_dirs))
    direction = DIRECTION_OF.get(mode)
    progress = progress or (lambda done, total, msg: None)
    if mode in ALLOWED:
        if not selection or selection.get("action") != mode:
            raise ColdStorageError("nothing was selected")
        if any(roots.by_name.get(name) != path for name, path in selection["folders"].items()):
            raise ColdStorageError("the folders to store have changed since the comparison; compare again")
        if mode == "delete" and not confirmed:
            raise ColdStorageError("deleting from the storage wasn't confirmed")

    with StorageSession(cfg, key_file, zfs=zfs, log=log, create=mode not in READ_ONLY) as session:
        store, root = session.store, session.root
        if nas:
            pass
        elif any(_inside(root, path) or _inside(path, root) for path in roots.by_name.values()):
            raise ColdStorageError("the local folder and the storage folder must not contain each other")
        if not nas and _inside(key_file, root):
            raise ColdStorageError("keep the key file outside the storage")
        s = Syncer(roots, store, key, codec, level, verify=not cfg.get("skip_verify"), log=log,
                   progress=progress, encrypt=nas)
        summary = {"mode": mode, "storage": store.name}

        def stored_now():
            summary.update(stored_files=len(s.manifest.files), stored_folders=s.manifest.folders(),
                           stored_bytes=sum(e["size"] for e in s.manifest.files.values()),
                           stored_compressed_bytes=sum(e["stored"] for e in s.manifest.files.values()))
        stored_now()

        if mode in ("check", "verify", "cleanup"):
            orphans, absent = s.objects()
            summary["orphans"], summary["missing_objects"] = len(orphans), absent
            if absent:
                log(f"{absent} stored files are in the manifest but their objects are gone", "w")
            summary["storage_free_bytes"] = store.free()
            if mode == "verify":
                bad, total = [], len(s.manifest.files)
                for i, (rel, e) in enumerate(sorted(s.manifest.files.items())):
                    progress(i, total, "verifying")
                    try:
                        if s.read_object(object_rel(e["id"]), e["id"], e["codec"], e.get("enc")) != (e["sha256"], e["size"]):
                            bad.append(rel)
                    except FILE_ERRORS as err:
                        if getattr(err, "lost", False):
                            raise
                        bad.append(rel)
                        log(f"{rel}: {err}", "w")
                summary["damaged"] = bad
                log(f"Verified {total - len(bad)}/{total} stored files" + (f"; damaged: {bad}" if bad else ""),
                    "e" if bad else "i")
            if mode == "cleanup":
                for p in orphans:
                    store.unlink(p)
                summary["removed_orphans"] = len(orphans)
                log(f"Removed {len(orphans)} unreferenced objects")
            return summary

        if mode in ALLOWED and selection["storage"] != store.name:
            raise ColdStorageError("the storage has changed since the comparison; compare again")
        s.manifest.fit(roots, cfg.get("owner", ""))
        stored_now()
        summary["folders"] = [{"name": n, "path": p} for n, p in roots.folders if n in only or mode in (*ALLOWED, "compare")]
        look = Look(s, cfg, log, progress)
        summary.update(look.warn())
        if mode == "compare":
            rows = look.report(save=True)
            summary["counts"] = rows.counts()
            summary["per_folder"] = look.per_folder(rows, tally)
            return summary
        if mode in ALLOWED:
            _run_selection(s, look, mode, selection, drive_ok, summary, tally)
        else:
            if not _run_plan(s, look, mode, direction, only, summary, tally):
                return summary
        progress(1, 1, "done")
        stored_now()
        return summary


def _folders_of(cfg, mode):
    """(Roots, names of the folders this run is about) from cfg."""
    given = cfg.get("folders")
    if given is None:
        path = (cfg.get("local_dir") or "").strip()
        given = [{"name": "", "path": path}] if path else []
    for f in given:
        if not os.path.isabs(f["path"]):
            raise ColdStorageError(f"the path of a folder to store must be absolute: {f['path']!r}")
    roots = Roots([(f["name"], f["path"]) for f in given])
    if mode in ("check", "verify", "cleanup"):        # about the storage only
        return roots, set()
    if not given:
        raise ColdStorageError("add a folder to store first")
    only = cfg.get("only")
    if only is None:
        only = [f["name"] for f in given if f.get("on", True)]
        if not only and mode in DIRECTION_OF:
            raise ColdStorageError("every folder is switched off; switch one on, or start one folder by itself")
    for name in only:
        if name not in roots.by_name:
            raise ColdStorageError(f"there's no folder {name!r} in the list")
    missing = [roots.by_name[n] for n in only if not os.path.isdir(roots.by_name[n])]
    if missing and (len(missing) == len(only) or not roots.named) and mode not in ALLOWED:
        raise ColdStorageError(f"local folder {', '.join(missing)} doesn't exist. Is its drive mounted?")
    return roots, set(only)


class Look:
    """Both sides as they are now: the scan, the state file and the files that were moved."""

    def __init__(self, syncer, cfg, log, progress):
        self.s, self.cfg, self.log, self.progress = syncer, cfg, log, progress
        self.roots = syncer.roots
        last = Report.load(cfg.get("report_file"))
        self.noticed = last.noticed(self.roots) if last else {}
        self.scan = scan_roots(self.roots)
        self.state = States(self.roots, self.scan, syncer.listed())
        self.find()

    def find(self):
        """Look for moved files."""
        self.hasher = Hasher(self.roots, self.cfg.get("hash_cache"), self.progress)
        self.found = find_moves(self.scan, self.s.listed(), self.state, self.hasher)
        self.hasher.save()

    def warn(self):
        """Log and return what the user should know before trusting "missing"."""
        out = {}
        if self.scan.offline:
            out["offline_folders"] = [f"{n} ({self.roots.by_name[n]})" for n in self.scan.offline]
            self.log(f"Not there, so left alone: {', '.join(out['offline_folders'])}. Is a drive not mounted?", "w")
        if self.scan.unfinished:
            out["unfinished"] = self.scan.unfinished
            self.log(f"{self.scan.unfinished} unfinished downloads ({UNFINISHED}) aren't stored")
        if self.scan.linked:
            out["linked_folders"] = self.scan.linked[:50]
            self.log(f"{len(self.scan.linked)} linked folders (symlinks) aren't followed: their files aren't stored", "w")
        if self.scan.unreadable:
            out["unreadable_folders"] = self.scan.unreadable[:50]
            self.log(f"{len(self.scan.unreadable)} folders can't be read: their files were left alone", "w")
        if self.warnings():
            out["drive_warning"] = True
            self.log("Many files that were stored from here, or a whole folder of them, are missing. If that's "
                     "unexpected, check that every drive is mounted", "w")
        if not self.state.found and self.s.listed():
            out["no_history"] = True
            self.log("No record of earlier syncs in a local folder, so its files only in the storage have an unknown "
                     "history; a sync downloads them", "w")
        return out

    def rows(self):
        rows = classify(self.scan, self.s.listed(), self.state, self.found, self.hasher.failed, self.noticed)
        rows += [{"path": rel, "state": UNLISTED, "size": e["size"], "mtime": e["mtime_ns"] // 10 ** 9, "tag": tag(e)}
                 for rel, e in self.s.manifest.files.items() if rel not in self.roots]
        return sorted(rows, key=lambda r: r["path"])

    def warnings(self):
        return drive_warnings([r for r in self.rows() if r["state"] != UNLISTED], self.scan, self.roots)

    def report(self, save=False):
        r = Report.build(self.roots, self.s.store.name, self.rows(), self.scan, self.state.found)
        if save and self.cfg.get("report_file"):
            r.save(self.cfg["report_file"])
        return r

    def finish(self):
        """After a run that changed something: what's on both sides now, in the state file and the comparison."""
        self.scan = scan_roots(self.roots)
        self.state.refresh(self.scan, self.s.listed(), self.noticed)
        self.state.save()
        if self.cfg.get("report_file"):
            self.find()
            return self.report(save=True)
        return None

    def per_folder(self, report, tally, uploaded=(), downloaded=(), errors=()):
        """What a run did and found, for each folder in the list: {name: {"states": as Report.counts (None without a
        report), "offline", "empty" (though files are stored from it), "complete": nothing was left undone, "uploaded",
        "downloaded", "errors": files, "error_detail": the first [path, why]}}"""
        name, out = self.roots.name, {}
        stored = {name(rel) for rel in self.s.listed()}
        for n, _ in self.roots.folders:
            mine, t = [e for e in errors if name(e[0]) == n], tally.get(n, {"done": 0, "total": 0})
            out[n] = {"states": report.counts(n) if report else None, "offline": n in self.scan.offline,
                      "empty": n in self.scan.empty and n in stored, "complete": t["done"] >= t["total"],
                      "uploaded": sum(name(r) == n for r in uploaded), "downloaded": sum(name(r) == n for r in downloaded),
                      "errors": len(mine), "error_detail": mine[:20]}
        return out


def _count(tally, roots, rels):
    """Start tally (see run) for the files that are about to be transferred."""
    for rel in rels:
        tally.setdefault(roots.name(rel), {"done": 0, "total": 0})["total"] += 1


def _run_plan(s, look, mode, direction, only, summary, tally):
    """preview, sync, upload and download, for the folders in only. False when there's nothing to finish (preview)."""
    log, progress, state, local, moves = s.log, s.progress, look.state, look.scan.files, look.found.moves
    p, after = make_plan(look.scan, s.listed(), state, direction, look.found, look.hasher.failed)
    p = {k: [x for x in v if s.roots.name(x[0] if k == "skipped" else x) in only] for k, v in p.items()}
    suspect = [n for n in state.suspect if n in only]
    if direction == "both" and suspect:      # a sync never fills an empty folder: that's what Restore is for
        p["download"] = [r for r in p["download"] if s.roots.name(r) not in suspect]
        summary["empty_folders"] = [s.roots.by_name[n] for n in suspect]
        log(f"Empty, though files are stored from there: {', '.join(summary['empty_folders'])}. Left alone: is a drive not "
            "mounted? To bring the files back, restore the folder", "w")
    applies = direction != "download"           # a download never changes stored paths
    targets = set(moves.values()) if applies else set()
    p["same"] = [r for r in p["same"] if r not in targets]
    summary.update({k: len(v) for k, v in p.items()})
    summary["moved"] = len(targets)
    summary["moves"] = [f"{old} -> {new}" for old, new in sorted(moves.items())][:500] if applies else []
    summary["edited"], summary["touched"] = (len(look.found.edited), len(look.found.touched)) if applies else (0, 0)
    summary["upload_bytes"] = sum(local[r][0] for r in p["upload"])
    summary["download_bytes"] = sum(s.manifest.files[r]["size"] for r in p["download"])
    detail = p["skipped"][:200] + [(r, "symlink or special file") for r in sorted(look.scan.skipped)[:50]]
    summary["skipped_detail"] = detail + [(r, "linked folder, not followed") for r in look.scan.linked[:50]]
    summary["pending"] = {"upload": p["upload"][:500], "download": p["download"][:500]}
    if mode == "preview":
        summary["per_folder"] = look.per_folder(look.report(), tally)
        return False
    _count(tally, s.roots, p["upload"] + p["download"])

    if applies and (moves or look.found.edited or look.found.touched):
        s.manifest.files = {**{r: e for r, e in s.manifest.files.items() if r not in s.roots}, **after}
        s.checkpoint(force=True)
        for new in targets:
            state.mark(new)
        log(f"Followed {len(targets) + len(look.found.edited)} moved files")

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
                    state.mark(rel)
                    log(f"Uploaded {rel}", "d")
            except FILE_ERRORS as e:
                errors.append((rel, str(e)))
                log(f"Upload failed for {rel}: {e}", "e")
                if _ends_run(e):
                    break
            done += 1
            tally[s.roots.name(rel)]["done"] += 1
            if s.checkpoint():
                state.save()
        for rel in p["download"]:
            progress(done, total, f"downloading {rel}")
            if not _download(s, state, rel, downloaded, errors):
                break
            done += 1
            tally[s.roots.name(rel)]["done"] += 1
    finally:
        try:
            s.checkpoint(force=True)
        finally:
            state.save()           # also when the run fails: what was synced counts as having been here
    summary["per_folder"] = look.per_folder(look.finish(), tally, uploaded, downloaded, errors)
    summary.update({"uploaded": len(uploaded), "downloaded": len(downloaded), "downloaded_paths": downloaded[:500],
                    "downloaded_to": sorted({s.roots.name(r) for r in downloaded}),
                    "errors": errors[:200]})
    return True


def _download(s, state, rel, downloaded, errors):
    """Download one file for a run. False: no use going on."""
    try:
        s.download(rel)
        downloaded.append(rel)
        state.mark(rel)
        s.log(f"Downloaded {rel}", "d")
    except FILE_ERRORS as e:
        errors.append((rel, str(e)))
        s.log(f"Download failed for {rel}: {e}", "e")
        if _ends_run(e):
            return False
    if time.monotonic() - state.last_write >= SAVE_EVERY_S:
        state.save()
    return True


def _run_selection(s, look, action, selection, drive_ok, summary, tally):
    """keep, restore or delete the selected files. Each one is checked again first: what changed since the comparison
    is skipped and reported."""
    state, skipped, todo = look.state, [], []
    if action == "delete":
        known = {(w["root"], w["kind"], w.get("folder")) for w in selection["warnings"]}
        now = [w for w in look.warnings() if w["root"] in selection["folders"]]
        if any((w["root"], w["kind"], w.get("folder")) not in known for w in now):
            raise ColdStorageError("more files are missing here than at the comparison; a drive may not be mounted. "
                                   "Nothing was deleted: compare again")
        if now and not drive_ok:
            raise ColdStorageError("many files are missing here at once; a drive may not be mounted. Nothing was "
                                   "deleted: confirm that the files are really gone")

    def changed(row):
        rel, entry = row["path"], s.manifest.files.get(row["path"])
        if not entry:
            return "no longer in the storage under this name"
        if tag(entry) != row["tag"]:
            return "stored again since the comparison"
        if row["state"] == UNLISTED:
            return "its folder is in the list now" if rel in s.roots else None
        lo = look.scan.files.get(rel)
        if row["state"] == "newer_there":
            try:
                st = os.stat(s.roots.path(rel))
            except OSError:
                return "deleted here since the comparison"
            return None if [st.st_size, st.st_mtime_ns] == list(row["local"]) else "changed here since the comparison"
        if lo or os.path.lexists(s.roots.path(rel)):
            return "it's back in the local folder"
        if rel in look.found.moves:
            return f"it's here as {look.found.moves[rel]}"
        return look.scan.blocked(rel)

    for row in selection["rows"]:
        why = changed(row) if row["state"] in ALLOWED[action] else "can't be done for this file"
        if why:
            skipped.append((row["path"], why))
        else:
            todo.append(row)
    sizes = {r["path"]: s.manifest.files[r["path"]]["size"] for r in todo}
    done, errors = [], []
    if action == "keep":
        for row in todo:
            state.keep(row["path"], row.get("since"))
            done.append(row["path"])
    elif action == "delete" and todo:
        s.log(f"Deleting {len(todo)} files ({sum(sizes.values())} bytes) from the storage")
        summary["left_objects"] = s.delete([row["path"] for row in todo])
        done = [row["path"] for row in todo]
    elif action == "restore":
        _count(tally, s.roots, [row["path"] for row in todo])
        try:
            for i, row in enumerate(todo):
                s.progress(i, len(todo), f"downloading {row['path']}")
                why = changed(row)            # a long restore: look once more
                if why:
                    skipped.append((row["path"], why))
                elif not _download(s, state, row["path"], done, errors):
                    break
                tally[s.roots.name(row["path"])]["done"] += 1
        finally:
            state.save()
        summary.update({"downloaded": len(done), "downloaded_paths": done[:500],
                        "downloaded_to": sorted({s.roots.name(r) for r in done})})
    summary["per_folder"] = look.per_folder(look.finish(), tally, (), done if action == "restore" else (), errors)
    summary.update({"action_files": len(done), "action_bytes": sum(sizes[r] for r in done), "selected": len(selection["rows"]),
                    "not_done": len(skipped), "skipped_detail": skipped[:200], "errors": errors[:200]})
    if skipped:
        s.log(f"{len(skipped)} of the selected files changed since the comparison and were skipped", "w")


# ── CLI ────────────────────────────────────────────────────────────────────────

def main(argv=None):
    ap = argparse.ArgumentParser(description="MRStash Cold Storage: sync folders with a NAS or an encrypted ZFS dataset")
    ap.add_argument("mode", choices=["preview", "sync", "upload", "download", "check", "verify", "cleanup", "compare",
                                     "keep", "restore", "delete"],
                    help="keep, restore and delete work on files picked from the last compare (--state, --search, --path)")
    ap.add_argument("--folder", action="append", default=[], metavar="NAME=PATH",
                    help="a folder to sync and its name in the storage, as in the plugin's list; can be repeated")
    ap.add_argument("--only", action="append", metavar="NAME", help="sync, back up or restore just this folder; can be repeated")
    ap.add_argument("--local", default="", help="instead of --folder: one folder, for a storage that holds only that")
    ap.add_argument("--nas", default="", help=r"NAS network path, e.g. \\192.168.1.20\stash-cold")
    ap.add_argument("--user", default="", help="NAS user name")
    ap.add_argument("--password-file", default="", help="file holding the NAS password (never an argument)")
    ap.add_argument("--storage", default="", help="storage folder (default: the dataset's mountpoint)")
    ap.add_argument("--dataset", default="", help="encrypted ZFS dataset, e.g. tank/stash-cold")
    ap.add_argument("--key-file", required=True, help="file holding the dataset key")
    ap.add_argument("--manage", action="store_true", help="load the key and mount the dataset if needed")
    ap.add_argument("--keep-unlocked", action="store_true", help="don't lock the dataset again afterwards")
    ap.add_argument("--zfs-command", default="zfs", help='e.g. "sudo -n zfs"')
    ap.add_argument("--compression", default="gzip", choices=codecs_available())
    ap.add_argument("--level", default="")
    ap.add_argument("--skip-verify", action="store_true")
    pick = ap.add_argument_group("comparison")
    pick.add_argument("--report", default="", help="file for the comparison: compare writes it, the actions read it")
    pick.add_argument("--state", action="append", choices=STATES, help="only files in this state; can be repeated")
    pick.add_argument("--search", default="", help="only paths with this text in them")
    pick.add_argument("--path", action="append", help="only this path, as compare shows it; can be repeated")
    pick.add_argument("--sort", default="path", choices=["path", "size", "date"])
    pick.add_argument("--desc", action="store_true")
    pick.add_argument("--limit", type=int, default=100, help="how many files compare lists (0: all)")
    pick.add_argument("--yes", action="store_true", help="delete: really delete the picked files from the storage")
    pick.add_argument("--drive-ok", action="store_true",
                      help="delete: go on although a drive may not be mounted (see the comparison's warnings)")
    a = ap.parse_args(argv)
    password = ""
    if a.password_file:
        with open(a.password_file) as f:
            password = f.read().rstrip("\r\n")
    cfg = {"nas_path": a.nas, "nas_user": a.user, "nas_password": password,
           "storage_path": a.storage, "zfs_dataset": a.dataset, "key_file": a.key_file,
           "zfs_manage": a.manage, "zfs_keep_unlocked": a.keep_unlocked, "zfs_command": a.zfs_command,
           "compression": a.compression, "compression_level": a.level, "skip_verify": a.skip_verify,
           "report_file": os.path.abspath(a.report) if a.report else ""}

    if a.folder:
        cfg["folders"] = [dict(zip(("name", "path"), f.partition("=")[::2])) for f in a.folder]
    else:
        cfg["local_dir"] = a.local
    cfg["only"] = a.only
    places = [f["path"] for f in cfg.get("folders", [])] or [a.local]

    def log(msg, level="i"):
        print(("" if level in "id" else level.upper() + ": ") + msg, file=sys.stderr)

    def picked(report):
        ids = report.select(a.state, a.search, a.sort, a.desc)
        return [i for i in ids if not a.path or report.rows[i]["path"] in a.path]

    try:
        if a.folder and a.local or not (a.folder or a.local):
            raise ColdStorageError("say what to sync: --folder NAME=PATH for each folder, or --local PATH")
        if a.mode in (*ALLOWED, "compare") and not a.report:
            raise ColdStorageError("give --report FILE, outside the folder to store")
        if a.report and any(_inside(cfg["report_file"], p) for p in places):
            raise ColdStorageError("keep the --report file outside the folder to store")
        selection = None
        if a.mode in ALLOWED:
            report = Report.load(cfg["report_file"])
            if not report:
                raise ColdStorageError("no comparison there; run compare first")
            if not (a.state or a.search or a.path):
                raise ColdStorageError("say which files: --state, --search or --path")
            selection = report.selection(a.mode, picked(report))
            if a.mode == "delete" and not a.yes:
                print(json.dumps({k: selection[k] for k in ("action", "files", "bytes", "ignored", "unknown", "warnings")},
                                 indent=2))
                log("Nothing was deleted. The storage may hold the ONLY copy of these files: add --yes to delete them"
                    + (", and --drive-ok if every drive is mounted" if selection["warnings"] else ""), "w")
                return 1
        summary = run(cfg, a.mode, log=log, selection=selection, confirmed=a.yes, drive_ok=a.drive_ok)
        if a.mode == "compare":
            report = Report.load(cfg["report_file"])
            ids = picked(report)
            shown = ids[:a.limit] if a.limit > 0 else ids
            summary.update(warnings=report.data["warnings"], matching=len(ids),
                           files=[{k: v for k, v in report.rows[i].items() if k not in ("tag", "local")} for i in shown])
    except (ColdStorageError, smbnas.NasError) as e:
        log(str(e), "e")
        return 1
    print(json.dumps(summary, indent=2))
    return 1 if summary.get("errors") or summary.get("damaged") else 0


if __name__ == "__main__":
    sys.exit(main())

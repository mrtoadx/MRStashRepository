"""MRStash Cold Storage engine: syncs a local folder with a NAS folder or an encrypted ZFS dataset.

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

    def __init__(self, cfg, key_file, zfs=None, log=print):
        self.cfg, self.key_file, self.log = cfg, key_file, log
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
            check_format(self.store)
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
    Returns {"path", "free_bytes", "stored_files"}."""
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
        return {"path": store.name, "free_bytes": store.free(),
                "stored_files": len(Manifest(store, key).load().files)}
    except OSError as e:
        raise ColdStorageError(f"{store.name}: {e}") from None
    finally:
        store.close()


# ── Manifest ───────────────────────────────────────────────────────────────────

class Manifest:
    def __init__(self, store, key):
        self.store, self.key = LocalStore(store) if isinstance(store, str) else store, key
        self.files = {}

    def load(self):
        if not self.store.exists(MANIFEST):
            if self.store.exists(OBJECTS) and self.store.listdir(OBJECTS):
                raise ColdStorageError(f"{self.store.name} has objects but no manifest; restore {MANIFEST} from "
                                       f"{MANIFEST_PREV} or a snapshot before syncing")
            self.files = {}
            return self
        data = json.loads(unseal(self.key, self.store.read(MANIFEST)))
        if data.get("format") != FORMAT:
            raise ColdStorageError(f"manifest format {data.get('format')} isn't supported")
        self.files = data.get("files") or {}
        for rel, e in self.files.items():
            safe_rel(rel)
            object_rel(e["id"])
        return self

    def save(self):
        blob = seal(self.key, json.dumps({"format": FORMAT, "saved": int(time.time()), "files": self.files},
                                         separators=(",", ":"), sort_keys=True).encode())
        self.store.write(MANIFEST + ".part", blob)
        if self.store.exists(MANIFEST):
            self.store.replace(MANIFEST, MANIFEST_PREV)
        self.store.replace(MANIFEST + ".part", MANIFEST)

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
    def __init__(self, local_dir, store, key, codec="gzip", level=None, verify=True, log=print, progress=None,
                 encrypt=False):
        self.local_dir, self.store, self.key, self.encrypt = local_dir, store, key, encrypt
        self.codec, self.level, self.verify = codec, level, verify
        self.log, self.progress = log, progress or (lambda done, total, msg: None)
        self.manifest = Manifest(store, key).load()
        self.garbage = []
        self.last_save = time.monotonic()

    def checkpoint(self, force=False):
        if force or time.monotonic() - self.last_save >= SAVE_EVERY_S:
            self.manifest.save()
            self.last_save = time.monotonic()
            for oid in self.garbage:
                _unlink_quietly(self.store, object_rel(oid))
            self.garbage = []

    def read_object(self, rel, oid, codec, enc, dst=None):
        """Decrypt (when enc) and decompress a stored file into dst (None: only hash it) -> (sha256, size)."""
        if enc not in (None, ENC):
            raise ColdStorageError(f"an object was encrypted with {enc!r}, which this version can't read")
        with self.store.open_read(rel) as f:
            return _decompress_to(DecryptedReader(f, self.key, oid) if enc else f, dst, codec)

    def upload(self, rel, local_stat):
        src = os.path.join(self.local_dir, safe_rel(rel))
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
        dst = os.path.join(self.local_dir, safe_rel(rel))
        if not _inside(dst, self.local_dir):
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
        ids, found = self.manifest.ids(), []
        if self.store.exists(OBJECTS):
            for sub in sorted(self.store.listdir(OBJECTS)):
                if sub.startswith("@"):           # Synology's own folders
                    continue
                found += [f"{OBJECTS}/{sub}/{n}" for n in sorted(self.store.listdir(f"{OBJECTS}/{sub}"))
                          if n not in ids and not n.startswith("@")]
        return found


def _ends_run(e):
    """No use trying the other files: no room, or the NAS is gone."""
    return getattr(e, "lost", False) or isinstance(e, ColdStorageError) and "not enough room" in str(e)


def run(cfg, mode, log=print, progress=None, zfs=None, forbidden_dirs=()):
    """One cold storage run. mode: preview | sync | upload | download | check | verify | cleanup.
    cfg keys: local_dir, nas_path + nas_user + nas_password (a NAS; wins over the ZFS keys), storage_path, zfs_dataset, zfs_manage, zfs_keep_unlocked, zfs_command, key_file,
    compression, compression_level, skip_verify. Returns a summary dict (no opaque ids in it)."""
    local_dir = (cfg.get("local_dir") or "").strip()
    if not local_dir or not os.path.isabs(local_dir):
        raise ColdStorageError("set Folder to store: the absolute path of the folder to sync")
    if not os.path.isdir(local_dir):
        raise ColdStorageError(f"local folder {local_dir} doesn't exist")
    local_dir = os.path.realpath(local_dir)
    codec = (cfg.get("compression") or "gzip").strip().lower()
    level = cfg.get("compression_level")
    level = int(level) if str(level or "").strip() else None
    _compressor(codec, level)  # fail early on a bad setting
    key_file = (cfg.get("key_file") or "").strip()
    nas = bool((cfg.get("nas_path") or "").strip())
    storage = "" if nas else (cfg.get("storage_path") or "").strip()
    key = read_key_file(key_file, [local_dir] + ([storage] if storage else []) + list(forbidden_dirs))
    direction = {"sync": "both", "preview": "both", "upload": "upload", "download": "download"}.get(mode)
    progress = progress or (lambda done, total, msg: None)

    with StorageSession(cfg, key_file, zfs=zfs, log=log) as session:
        store, root = session.store, session.root
        if nas:
            pass
        elif _inside(root, local_dir) or _inside(local_dir, root):
            raise ColdStorageError("the local folder and the storage folder must not contain each other")
        if not nas and _inside(key_file, root):
            raise ColdStorageError("keep the key file outside the storage")
        s = Syncer(local_dir, store, key, codec, level, verify=not cfg.get("skip_verify"), log=log,
                   progress=progress, encrypt=nas)
        summary = {"mode": mode, "local_dir": local_dir, "storage": store.name, "stored_files": len(s.manifest.files),
                   "stored_bytes": sum(e["size"] for e in s.manifest.files.values()),
                   "stored_compressed_bytes": sum(e["stored"] for e in s.manifest.files.values())}

        if mode in ("check", "verify", "cleanup"):
            orphans = s.orphans()
            summary["orphans"] = len(orphans)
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
                except FILE_ERRORS as e:
                    errors.append((rel, str(e)))
                    log(f"Upload failed for {rel}: {e}", "e")
                    if _ends_run(e):
                        break
                done += 1
                s.checkpoint()
            for rel in p["download"]:
                progress(done, total, f"downloading {rel}")
                try:
                    s.download(rel)
                    downloaded.append(rel)
                    log(f"Downloaded {rel}", "d")
                except FILE_ERRORS as e:
                    errors.append((rel, str(e)))
                    log(f"Download failed for {rel}: {e}", "e")
                    if _ends_run(e):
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
    ap = argparse.ArgumentParser(description="MRStash Cold Storage: sync a folder with a NAS or an encrypted ZFS dataset")
    ap.add_argument("mode", choices=["preview", "sync", "upload", "download", "check", "verify", "cleanup"])
    ap.add_argument("--local", required=True, help="local folder to sync")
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
    a = ap.parse_args(argv)
    password = ""
    if a.password_file:
        with open(a.password_file) as f:
            password = f.read().rstrip("\r\n")
    cfg = {"nas_path": a.nas, "nas_user": a.user, "nas_password": password,
           "local_dir": a.local, "storage_path": a.storage, "zfs_dataset": a.dataset, "key_file": a.key_file,
           "zfs_manage": a.manage, "zfs_keep_unlocked": a.keep_unlocked, "zfs_command": a.zfs_command,
           "compression": a.compression, "compression_level": a.level, "skip_verify": a.skip_verify}

    def log(msg, level="i"):
        print(("" if level in "id" else level.upper() + ": ") + msg, file=sys.stderr)

    try:
        summary = run(cfg, a.mode, log=log)
    except (ColdStorageError, smbnas.NasError) as e:
        log(str(e), "e")
        return 1
    print(json.dumps(summary, indent=2))
    return 1 if summary.get("errors") or summary.get("damaged") else 0


if __name__ == "__main__":
    sys.exit(main())

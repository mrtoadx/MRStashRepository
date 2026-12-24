"""Encryption and opaque names for model cold storage (task #1236; design: MediaGen docs/model-cold-storage.md 3.1).

SHARED FILE: the same module is AIGenSatellite agent/coldcrypt.py and GenHub genhub/coldcrypt.py. Keep the two
copies identical (each repo has a test that checks the other copy when both checkouts sit side by side). Python
standard library only: AES-256-GCM comes from OpenSSL's EVP API through ctypes, from the libcrypto Python itself
ships for `ssl`/`hashlib` (Windows: DLLs\\libcrypto-3*.dll, or next to python.exe in an embedded Python; Linux: the
libcrypto.so.3 the running Python has loaded).

Keys. One random 256-bit master key (GenHub makes it). HKDF-SHA256 (RFC 5869, no salt) derives:
  name key  info "aigen coldstore v1 name"   blob names: <id> = hex HMAC-SHA256(name key, the 32 raw SHA-256 bytes)
  data key  info "aigen coldstore v1 data"   AES-256-GCM key of every blob, record and index
  key_id    info "aigen coldstore v1 id"     8 bytes, shown as 16 hex digits (in headers, the NAS's coldstore.json)
  key_check HMAC-SHA256(HKDF info "aigen coldstore v1 check", "aigen coldstore key check"), hex: the NAS's
            coldstore.json holds it, so a PC with another key refuses to read or write.

Encrypted file (a blob, a .m record, index.enc), STREAM-style:
  header  32 bytes: "AGCS", format 1, 3 zero bytes, key_id (8), file nonce (8 random bytes), 8 zero bytes
  stream  8-byte little-endian plaintext length + the plaintext + zero padding, padded to padded(8 + length)
          (Padme-style: rounded up to a multiple of 2^(floor(log2 n) - 6), so at most 1/64 = 1.6% extra)
  chunks  the stream in 4 MiB chunks, each AES-256-GCM sealed with a 16-byte tag after it.
          nonce = file nonce + chunk counter (4 bytes, big-endian)
          AAD   = header + 2-byte length + context + 1 byte (1 on the last chunk, else 0)
The context names what the file is (b"b:" + id for a blob, b"m:" + id for its record, b"index"), so a file
can't be passed off as another one. A dropped, reordered, swapped, appended or truncated chunk fails a tag or the
length check; a wrong key fails the key_id check (KeyMismatch) or the tags.
"""
import base64
import ctypes
import ctypes.util
import glob
import hashlib
import hmac
import io
import os
import struct
import sys
import threading

FORMAT = 1
MAGIC = b"AGCS"
HEADER = 32
CHUNK = 4 << 20
TAG = 16
LEN = 8
NAME_INFO, DATA_INFO, ID_INFO, CHECK_INFO = (b"aigen coldstore v1 name", b"aigen coldstore v1 data",
                                             b"aigen coldstore v1 id", b"aigen coldstore v1 check")
CHECK_TEXT = b"aigen coldstore key check"
RECOVERY_CHECK = 3            # bytes of SHA-256 after the key in a recovery code (35 bytes = 56 base32 letters)
MISMATCH = "cold storage key doesn't match GenHub's"


class CryptoError(ValueError):
    """The file is damaged, tampered with, truncated, or not an encrypted cold storage file."""


class KeyMismatch(CryptoError):
    """The file (or the NAS) was written with another key."""


class Unavailable(RuntimeError):
    """No usable libcrypto (AES-256-GCM) in this Python."""


# ----------------------------------------------------------------------------- libcrypto through ctypes

_lock = threading.Lock()
_lib = None
_error = None


def _candidates():
    out = []
    try:
        import _hashlib  # noqa: F401  Python's own libcrypto is then loaded in this process
    except ImportError:
        pass
    if sys.platform.startswith("linux"):
        try:
            with open("/proc/self/maps") as f:
                for line in f:
                    p = line.split()[-1] if line.strip() else ""
                    if p.startswith("/") and os.path.basename(p).startswith("libcrypto"):
                        out.append(p)
        except OSError:
            pass
    if os.name == "nt":
        dirs = []
        for mod in ("_ssl", "_hashlib"):
            try:
                dirs.append(os.path.dirname(__import__(mod).__file__))
            except (ImportError, AttributeError, TypeError):
                pass
        dirs += [os.path.join(sys.base_prefix, "DLLs"), sys.base_prefix, os.path.dirname(sys.executable),
                 os.path.join(sys.prefix, "DLLs")]
        for d in dirs:
            for pat in ("libcrypto-3*.dll", "libcrypto-1_1*.dll"):
                out += sorted(glob.glob(os.path.join(d, pat)))
    out += ["libcrypto.so.3", "libcrypto.3.dylib"]
    found = ctypes.util.find_library("crypto")
    if found:
        out.append(found)
    out.append("libcrypto.so.1.1")
    seen, uniq = set(), []
    for p in out:
        if p not in seen:
            seen.add(p)
            uniq.append(p)
    return uniq


def _bind(lib):
    vp, i, pi = ctypes.c_void_p, ctypes.c_int, ctypes.POINTER(ctypes.c_int)
    sigs = {"EVP_CIPHER_CTX_new": (vp, []), "EVP_CIPHER_CTX_free": (None, [vp]), "EVP_aes_256_gcm": (vp, []),
            "EVP_EncryptInit_ex": (i, [vp, vp, vp, vp, vp]), "EVP_DecryptInit_ex": (i, [vp, vp, vp, vp, vp]),
            "EVP_EncryptUpdate": (i, [vp, vp, pi, vp, i]), "EVP_DecryptUpdate": (i, [vp, vp, pi, vp, i]),
            "EVP_EncryptFinal_ex": (i, [vp, vp, pi]), "EVP_DecryptFinal_ex": (i, [vp, vp, pi]),
            "EVP_CIPHER_CTX_ctrl": (i, [vp, i, i, vp])}
    for name, (res, args) in sigs.items():
        fn = getattr(lib, name)
        fn.restype, fn.argtypes = res, args
    return lib


def load():
    """The bound libcrypto (checked against a NIST GCM vector once). Raises Unavailable."""
    global _lib, _error
    with _lock:
        if _lib is not None:
            return _lib
        if _error is not None:
            raise Unavailable(_error)
        errors = []
        for cand in _candidates():
            try:
                lib = _bind(ctypes.CDLL(cand))
            except (OSError, AttributeError) as e:
                errors.append(f"{cand}: {e}")
                continue
            _lib = lib
            try:
                _selftest()
            except Exception as e:  # noqa: BLE001 - a broken library: try the next one
                _lib = None
                errors.append(f"{cand}: self-test failed: {e}")
                continue
            return _lib
        _error = "no usable libcrypto (AES-256-GCM) for this Python: " + ("; ".join(errors[-3:]) or "none found")
        raise Unavailable(_error)


def available():
    """(ok, error)."""
    try:
        load()
        return True, None
    except Unavailable as e:
        return False, str(e)


GCM_SET_IVLEN, GCM_GET_TAG, GCM_SET_TAG = 0x9, 0x10, 0x11


def gcm(encrypt, key, iv, aad, data, tag=None):
    """One AES-256-GCM operation. encrypt -> (ciphertext, tag); decrypt -> plaintext (CryptoError on a bad tag)."""
    if len(key) != 32 or not iv:
        raise ValueError("AES-256-GCM needs a 32-byte key and an IV")
    lib = _lib or load()
    init = lib.EVP_EncryptInit_ex if encrypt else lib.EVP_DecryptInit_ex
    update = lib.EVP_EncryptUpdate if encrypt else lib.EVP_DecryptUpdate
    final = lib.EVP_EncryptFinal_ex if encrypt else lib.EVP_DecryptFinal_ex
    data, aad = bytes(data), bytes(aad or b"")
    ctx = lib.EVP_CIPHER_CTX_new()
    if not ctx:
        raise MemoryError("EVP_CIPHER_CTX_new")
    try:
        n = ctypes.c_int(0)
        if init(ctx, lib.EVP_aes_256_gcm(), None, None, None) != 1 \
                or lib.EVP_CIPHER_CTX_ctrl(ctx, GCM_SET_IVLEN, len(iv), None) != 1 \
                or init(ctx, None, None, bytes(key), bytes(iv)) != 1:
            raise Unavailable("libcrypto refused the AES-256-GCM setup")
        if aad and update(ctx, None, ctypes.byref(n), aad, len(aad)) != 1:
            raise Unavailable("libcrypto refused the AAD")
        out = ctypes.create_string_buffer(len(data) + 32)
        got = 0
        if data:
            if update(ctx, out, ctypes.byref(n), data, len(data)) != 1:
                raise Unavailable("libcrypto refused the data")
            got = n.value
        if not encrypt:
            if tag is None or len(tag) != TAG:
                raise CryptoError("no tag")
            tb = ctypes.create_string_buffer(bytes(tag), TAG)
            if lib.EVP_CIPHER_CTX_ctrl(ctx, GCM_SET_TAG, TAG, tb) != 1:
                raise Unavailable("libcrypto refused the tag")
        tail = ctypes.create_string_buffer(32)
        if final(ctx, tail, ctypes.byref(n)) != 1:
            if encrypt:
                raise Unavailable("libcrypto failed to finish")
            raise CryptoError("authentication failed (damaged, tampered with or another key)")
        body = ctypes.string_at(out, got) + ctypes.string_at(tail, n.value)
        if not encrypt:
            return body
        tb = ctypes.create_string_buffer(TAG)
        if lib.EVP_CIPHER_CTX_ctrl(ctx, GCM_GET_TAG, TAG, tb) != 1:
            raise Unavailable("libcrypto gave no tag")
        return body, tb.raw
    finally:
        lib.EVP_CIPHER_CTX_free(ctx)


def _selftest():
    """NIST/McGrew-Viega GCM test case 16 (AES-256, 96-bit IV, AAD)."""
    h = bytes.fromhex
    key = h("feffe9928665731c6d6a8f9467308308feffe9928665731c6d6a8f9467308308")
    iv, aad = h("cafebabefacedbaddecaf888"), h("feedfacedeadbeeffeedfacedeadbeefabaddad2")
    pt = h("d9313225f88406e5a55909c5aff5269a86a7a9531534f7da2e4c303d8a318a721c3c0c95956809532fcf0e2449a6b525"
           "b16aedf5aa0de657ba637b39")
    ct = h("522dc1f099567d07f47f37a32a84427d643a8cdcbfe5c0c97598a2bd2555d1aa8cb08e48590dbb3da7b08b1056828838"
           "c5f61e6393ba7a0abcc9f662")
    tag = h("76fc6ece0f4e1768cddf8853bb2d551b")
    if gcm(True, key, iv, aad, pt) != (ct, tag) or gcm(False, key, iv, aad, ct, tag) != pt:
        raise Unavailable("AES-256-GCM gave the wrong answer for a NIST test vector")
    try:
        gcm(False, key, iv, aad, ct, bytes(16))
    except CryptoError:
        return
    raise Unavailable("AES-256-GCM accepted a wrong tag")


# ----------------------------------------------------------------------------- keys

def hkdf(ikm, info, length=32, salt=b""):
    """HKDF-SHA256 (RFC 5869)."""
    prk = hmac.new(salt or bytes(32), ikm, hashlib.sha256).digest()
    out, t, i = b"", b"", 1
    while len(out) < length:
        t = hmac.new(prk, t + info + bytes([i]), hashlib.sha256).digest()
        out += t
        i += 1
    return out[:length]


def new_master():
    return os.urandom(32)


class Keys:
    """The keys derived from a 32-byte master key. Never put a Keys (or its fields) in a log line."""

    def __init__(self, master):
        if isinstance(master, str):
            master = bytes.fromhex(master.strip())
        if not isinstance(master, (bytes, bytearray)) or len(master) != 32:
            raise ValueError("the cold storage key must be 32 bytes (64 hex digits)")
        master = bytes(master)
        self._name = hkdf(master, NAME_INFO)
        self._data = hkdf(master, DATA_INFO)
        self.key_id_raw = hkdf(master, ID_INFO, 8)
        self.key_id = self.key_id_raw.hex()
        self.key_check = hmac.new(hkdf(master, CHECK_INFO), CHECK_TEXT, hashlib.sha256).hexdigest()

    def __repr__(self):
        return f"<cold storage keys {self.key_id}>"

    def blob_id(self, sha256_hex):
        """The opaque NAS name of a file whose SHA-256 is sha256_hex: the same on every PC with this key."""
        raw = bytes.fromhex(sha256_hex)
        if len(raw) != 32:
            raise ValueError("not a SHA-256")
        return hmac.new(self._name, raw, hashlib.sha256).hexdigest()

    def marker(self):
        """The NAS's coldstore.json."""
        return {"format": FORMAT, "key_id": self.key_id, "key_check": self.key_check}

    def matches(self, marker):
        """Does the NAS's coldstore.json belong to this key?"""
        return isinstance(marker, dict) and hmac.compare_digest(str(marker.get("key_check") or ""), self.key_check)


def recovery_code(master):
    """The master key as 14 groups of 4 base32 letters (32 key bytes + 3 check bytes), for a password manager."""
    master = bytes.fromhex(master) if isinstance(master, str) else bytes(master)
    raw = master + hashlib.sha256(master).digest()[:RECOVERY_CHECK]
    s = base64.b32encode(raw).decode()
    return "-".join(s[i:i + 4] for i in range(0, len(s), 4))


def parse_recovery(text):
    """The master key (32 bytes) from a recovery code (spaces, dashes and case don't matter; 0/1/8 read as O/I/B).
    Raises ValueError."""
    s = "".join(c for c in str(text or "").upper() if c.isalnum()).translate(str.maketrans("018", "OIB"))
    try:
        raw = base64.b32decode(s)
    except (ValueError, TypeError):
        raise ValueError("that isn't a recovery code (56 letters and digits 2-7)") from None
    if len(raw) != 32 + RECOVERY_CHECK or hashlib.sha256(raw[:32]).digest()[:RECOVERY_CHECK] != raw[32:]:
        raise ValueError("the recovery code doesn't check out: look for a typo")
    return raw[:32]


# ----------------------------------------------------------------------------- the file format

def padded(n):
    """Padme-style size step: n rounded up to a multiple of 2^(floor(log2 n) - 6) (at most 1/64 more)."""
    if n < 128:
        return n
    bits = n.bit_length() - 1 - 6
    mask = (1 << bits) - 1
    return (n + mask) & ~mask


def stream_len(size):
    return padded(LEN + size)


def nchunks(size):
    return -(-stream_len(size) // CHUNK)


def enc_size(size):
    """The encrypted file's size for size plaintext bytes."""
    return HEADER + stream_len(size) + TAG * nchunks(size)


def _ctx(context):
    context = context.encode() if isinstance(context, str) else bytes(context)
    return struct.pack(">H", len(context)) + context


def blob_context(blob_id):
    return b"b:" + blob_id.encode()


def record_context(blob_id):
    return b"m:" + blob_id.encode()


class Encryptor:
    """Encrypt `size` bytes fed in any pieces: header() first, then update(data)..., then final()."""

    def __init__(self, keys, size, context, nonce=None):
        self.key, self.size = keys._data, int(size)
        self.nonce = nonce or os.urandom(8)
        self.head = MAGIC + bytes([FORMAT]) + bytes(3) + keys.key_id_raw + self.nonce + bytes(8)
        self.aad = self.head + _ctx(context)
        self.total, self.n = stream_len(self.size), nchunks(self.size)
        self.buf = bytearray(struct.pack("<Q", self.size))
        self.i = self.fed = 0

    def header(self):
        return self.head

    def _seal(self, data, last):
        ct, tag = gcm(True, self.key, self.nonce + struct.pack(">I", self.i), self.aad + bytes([last]), data)
        self.i += 1
        return ct + tag

    def update(self, data):
        self.fed += len(data)
        if self.fed > self.size:
            raise CryptoError("more data than announced (the file changed)")
        self.buf += data
        out = []
        while len(self.buf) >= CHUNK and self.i < self.n - 1:
            out.append(self._seal(self.buf[:CHUNK], 0))
            del self.buf[:CHUNK]
        return b"".join(out)

    def final(self):
        if self.fed != self.size:
            raise CryptoError(f"{self.fed} bytes instead of {self.size} (the file changed)")
        rest = self.total - self.i * CHUNK
        self.buf += bytes(rest - len(self.buf))
        out = []
        while self.i < self.n:
            piece = self.buf[:CHUNK]
            del self.buf[:CHUNK]
            out.append(self._seal(piece, 1 if self.i == self.n - 1 else 0))
        return b"".join(out)


class Reader:
    """Decrypt an encrypted file opened for reading (binary, seekable). Raises KeyMismatch / CryptoError.
    .size is the plaintext size (from the authenticated first chunk); data(start) yields the plaintext."""

    def __init__(self, f, keys, context, total=None):
        self.f, self.key = f, keys._data
        if total is None:
            total = os.fstat(f.fileno()).st_size
        self.total_bytes = total
        f.seek(0)
        head = f.read(HEADER)
        if len(head) != HEADER or head[:4] != MAGIC:
            raise CryptoError("not an encrypted cold storage file")
        if head[4] != FORMAT:
            raise CryptoError(f"unknown format {head[4]}")
        if not hmac.compare_digest(head[8:16], keys.key_id_raw):
            raise KeyMismatch(f"written with key {head[8:16].hex()}, not {keys.key_id}: {MISMATCH}")
        self.nonce = head[16:24]
        self.aad = head + _ctx(context)
        if total < HEADER + LEN + TAG:
            raise CryptoError("truncated")
        last0 = total - HEADER <= CHUNK + TAG
        first = f.read(min(CHUNK + TAG, total - HEADER))
        self.pt0 = self._open(0, first, last0)
        self.size = struct.unpack("<Q", self.pt0[:LEN])[0]
        self.n = nchunks(self.size)
        if enc_size(self.size) != total or last0 != (self.n == 1):
            raise CryptoError("truncated or extended")

    def _open(self, i, blob, last):
        if len(blob) <= TAG:
            raise CryptoError("truncated")
        return gcm(False, self.key, self.nonce + struct.pack(">I", i), self.aad + bytes([1 if last else 0]),
                   blob[:-TAG], blob[-TAG:])

    def data(self, start=0):
        """The plaintext from byte `start` on, chunk by chunk."""
        total = stream_len(self.size)
        lo, hi = LEN + start, LEN + self.size
        for i in range((LEN + start) // CHUNK, self.n):
            if i == 0:
                pt = self.pt0
            else:
                want = min(CHUNK, total - i * CHUNK) + TAG
                self.f.seek(HEADER + i * (CHUNK + TAG))
                blob = self.f.read(want)
                if len(blob) != want:
                    raise CryptoError("truncated")
                pt = self._open(i, blob, i == self.n - 1)
            a, b = max(lo, i * CHUNK), min(hi, i * CHUNK + len(pt))
            if a < b:
                yield pt[a - i * CHUNK:b - i * CHUNK]


def seal(keys, data, context):
    """A small file (a record, the index) encrypted in one go."""
    e = Encryptor(keys, len(data), context)
    return e.header() + e.update(data) + e.final()


def unseal(keys, blob, context):
    r = Reader(io.BytesIO(blob), keys, context, total=len(blob))
    return b"".join(r.data())


def decrypt_file(src, dst, keys, context, sha256=None):
    """Decrypt the file src to dst (for disasters: GenHub's `coldstore decrypt`). Checks every tag, and the
    plaintext SHA-256 when given. -> (size, sha256 hex)."""
    h = hashlib.sha256()
    tmp = f"{dst}.{os.getpid()}.part"
    try:
        with open(src, "rb") as fin, open(tmp, "wb") as fout:
            r = Reader(fin, keys, context)
            for piece in r.data():
                h.update(piece)
                fout.write(piece)
        if sha256 and h.hexdigest() != sha256:
            raise CryptoError("the plaintext SHA-256 doesn't match")
        os.replace(tmp, dst)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise
    return r.size, h.hexdigest()

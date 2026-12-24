"""A small SMB2 client, so the plugin can reach a NAS folder with a user name and a password.

Standard library only: Stash's Docker image has no smbclient, and mounting a share needs root and extra container
rights. It speaks SMB 2.0.2/2.1 (every Synology, QNAP, TrueNAS, Samba and Windows server accepts these unless SMB3
is forced), logs in with NTLMv2 and signs every message. The password never goes over the network, only the NTLMv2
answer to the server's challenge, and it's never part of an error text or repr().

`Share` is the connection; `SmbStore` is the storage interface coldstorage.py works with (see LocalStore there).
"""
import hashlib
import hmac
import os
import re
import socket
import struct
import time

CONNECT_TIMEOUT_S = 10
IO_TIMEOUT_S = 60
IO_CHUNK = 1024 * 1024
CREDITS = 128

NEGOTIATE, SESSION_SETUP, LOGOFF, TREE_CONNECT, TREE_DISCONNECT, CREATE, CLOSE, FLUSH, READ, WRITE = range(10)
QUERY_DIRECTORY, QUERY_INFO, SET_INFO = 14, 16, 17

OK, PENDING, NO_MORE_FILES, MORE_PROCESSING = 0, 0x103, 0x80000006, 0xC0000016
END_OF_FILE = 0xC0000011
NOT_FOUND = (0xC0000034, 0xC000003A, 0xC000000F)
COLLISION = 0xC0000035
MESSAGES = {
    0xC000006D: "wrong user name or password",
    0xC000006A: "wrong user name or password",
    0xC0000064: "wrong user name or password",
    0xC000006E: "the NAS doesn't let this user log in (account restriction)",
    0xC000006F: "the NAS doesn't let this user log in at this hour",
    0xC0000071: "this user's password has expired",
    0xC0000224: "this user must change the password on the NAS first",
    0xC0000072: "this user is disabled on the NAS",
    0xC0000234: "this user is locked out on the NAS (too many wrong passwords)",
    0xC000015B: "the NAS doesn't let this user log in over the network",
    0xC0000022: "access denied: give this user read and write access to the shared folder",
    0xC00000CC: "there is no shared folder with that name on the NAS",
    0xC000007F: "the NAS is full",
    0xC0000043: "the file is in use on the NAS",
    0xC00000BB: "the NAS refused SMB2: allow SMB2 there (it may be set to SMB3 only)",
}


class NasError(OSError):
    """A NAS problem in words. `lost`: the connection is gone and couldn't be used any more."""

    def __init__(self, msg, status=None, lost=False):
        super().__init__(msg)
        self.status, self.lost = status, lost


def parse_path(text):
    r"""\\192.168.1.20\stash-cold or \\nas\share\folder (also //nas/share, smb://nas/share, nas:port).
    -> (host, port, share, "folder/sub"). Raises ValueError with a message for the form."""
    s = str(text or "").strip()
    s = re.sub(r"^smb:", "", s, flags=re.I).replace("\\", "/")
    m = re.fullmatch(r"//([A-Za-z0-9._-]{1,253})(?::(\d{1,5}))?/([^/]+)((?:/[^/]+)*)/*", s)
    parts = (m.group(3) + m.group(4)).split("/") if m else []
    if not m or any(p in (".", "..") or re.search(r'[\x00-\x1f:*?"<>|]', p) or len(p) > 255 for p in parts):
        raise ValueError(r"the network path must look like \\192.168.1.20\stash-cold (the shared folder's name, "
                         r"not volume1), optionally with a folder: \\192.168.1.20\backup\stash")
    port = int(m.group(2) or 445)
    if not 0 < port < 65536:
        raise ValueError("the port in the network path isn't valid")
    return m.group(1), port, parts[0], "/".join(parts[1:])


# ── NTLMv2 ─────────────────────────────────────────────────────────────────────

def md4(data):
    """MD4 (RFC 1320): OpenSSL 3 no longer offers it, and the NT password hash needs it."""
    mask = 0xFFFFFFFF
    msg = data + b"\x80" + bytes((55 - len(data)) % 64) + struct.pack("<Q", 8 * len(data))
    state = [0x67452301, 0xEFCDAB89, 0x98BADCFE, 0x10325476]
    rounds = (
        (lambda x, y, z: (x & y) | (~x & z), 0, range(16), (3, 7, 11, 19)),
        (lambda x, y, z: (x & y) | (x & z) | (y & z), 0x5A827999,
         (0, 4, 8, 12, 1, 5, 9, 13, 2, 6, 10, 14, 3, 7, 11, 15), (3, 5, 9, 13)),
        (lambda x, y, z: x ^ y ^ z, 0x6ED9EBA1,
         (0, 8, 4, 12, 2, 10, 6, 14, 1, 9, 5, 13, 3, 11, 7, 15), (3, 9, 11, 15)),
    )
    for off in range(0, len(msg), 64):
        x = struct.unpack("<16I", msg[off:off + 64])
        a, b, c, d = state
        for fn, add, order, shifts in rounds:
            for i, k in enumerate(order):
                t = (a + (fn(b, c, d) & mask) + x[k] + add) & mask
                s = shifts[i % 4]
                a, b, c, d = d, ((t << s) | (t >> (32 - s))) & mask, b, c
        state = [(p + q) & mask for p, q in zip(state, (a, b, c, d))]
    return struct.pack("<4I", *state)


def _hmac_md5(key, data):
    return hmac.new(key, data, hashlib.md5).digest()


# UNICODE, REQUEST_TARGET, SIGN, NTLM, ALWAYS_SIGN, EXTENDED_SESSIONSECURITY, TARGET_INFO, VERSION, 128
NTLM_FLAGS = 0x1 | 0x4 | 0x10 | 0x200 | 0x8000 | 0x80000 | 0x800000 | 0x2000000 | 0x20000000
NTLM_VERSION = bytes((10, 0, 0, 0, 0, 0, 0, 15))


def ntlm_negotiate():
    return b"NTLMSSP\x00" + struct.pack("<II", 1, NTLM_FLAGS) + bytes(16) + NTLM_VERSION


def ntlm_authenticate(negotiate, challenge, user, password, client_challenge=None):
    """-> (the AUTHENTICATE message, the session key)."""
    if len(challenge) < 48 or challenge[:12] != b"NTLMSSP\x00\x02\x00\x00\x00":
        raise NasError("the NAS sent an unexpected login answer")
    server_challenge = challenge[24:32]
    flags = struct.unpack_from("<I", challenge, 20)[0] & NTLM_FLAGS
    n, off = struct.unpack_from("<H2xI", challenge, 40)
    info, pairs, stamp, i = challenge[off:off + n], b"", None, 0
    while i + 4 <= len(info):
        kind, size = struct.unpack_from("<HH", info, i)
        if kind == 0:
            break
        value = info[i + 4:i + 4 + size]
        if kind == 7:
            stamp = value
        if kind != 6:
            pairs += info[i:i + 4 + size]
        i += 4 + size
    pairs += struct.pack("<HHI", 6, 4, 2) + bytes(4)     # "this message has a MIC", end of list
    domain, _, name = user.rpartition("\\")
    key = _hmac_md5(md4(password.encode("utf-16-le")), (name.upper() + domain).encode("utf-16-le"))
    stamp = stamp or struct.pack("<Q", int((time.time() + 11644473600) * 10_000_000))
    blob = b"\x01\x01" + bytes(6) + stamp + (client_challenge or os.urandom(8)) + bytes(4) + pairs + bytes(4)
    proof = _hmac_md5(key, server_challenge + blob)
    session_key = _hmac_md5(key, proof)
    fields = [bytes(24), proof + blob, domain.encode("utf-16-le"), name.encode("utf-16-le"), b"", b""]
    head, body, off = b"NTLMSSP\x00" + struct.pack("<I", 3), b"", 88
    for f in fields:
        head += struct.pack("<HHI", len(f), len(f), off + len(body))
        body += f
    head += struct.pack("<I", flags) + NTLM_VERSION
    mic = _hmac_md5(session_key, negotiate + challenge + head + bytes(16) + body)
    return head + mic + body, session_key


# ── SMB2 ───────────────────────────────────────────────────────────────────────

class Share:
    """One connection to one shared folder. Not thread-safe; one request at a time."""

    def __init__(self, host, port, share, user, password):
        self.host, self.port, self.share, self.user, self._password = host, port, share, user, password
        self.sock = None

    def __repr__(self):
        return f"<share \\\\{self.host}\\{self.share}>"

    # connection
    def connect(self):
        self.drop()
        self.mid, self.credits, self.session, self.tree, self._key = 0, 1, 0, 0, None
        self.large = False
        self.max_read = self.max_write = 65536
        try:
            self.sock = socket.create_connection((self.host, self.port), CONNECT_TIMEOUT_S)
            self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except socket.gaierror:
            raise NasError(f"can't find {self.host} on the network: check the name or use its IP address",
                           lost=True) from None
        except OSError as e:
            raise NasError(f"can't reach {self.host} on port {self.port} ({e.strerror or 'no answer'}): is the NAS "
                           "on, and is SMB file sharing enabled?", lost=True) from None
        try:
            self._login()
        except BaseException:
            self.drop()
            raise
        self.sock.settimeout(IO_TIMEOUT_S)
        return self

    def _login(self):
        body = struct.pack("<HHHHI16sQHH", 36, 2, 1, 0, 0, os.urandom(16), 0, 0x0202, 0x0210)
        _, r = self._call(NEGOTIATE, body)
        dialect, caps, _, max_read, max_write = struct.unpack_from("<H18x4I", r, 4)
        if dialect not in (0x0202, 0x0210):
            raise NasError(MESSAGES[0xC00000BB])
        self.large = dialect == 0x0210 and bool(caps & 4)
        limit = IO_CHUNK if self.large else 65536
        self.max_read, self.max_write = min(max_read, limit), min(max_write, limit)

        def setup(token, allowed):
            fixed = struct.pack("<HBBIIHHQ", 25, 0, 1, 0, 0, 88, len(token), 0)
            return self._call(SESSION_SETUP, fixed + token, allowed)

        first = ntlm_negotiate()
        status, r = setup(first, (OK, MORE_PROCESSING))
        if status != MORE_PROCESSING:
            raise NasError("the NAS didn't ask for a password: guest access isn't used for cold storage")
        off, n = struct.unpack_from("<HH", r, 4)
        # a SPNEGO wrapper, if the server adds one, is skipped by looking for the NTLM message itself
        token = r[off - 64:off - 64 + n]
        at = token.find(b"NTLMSSP\x00")
        answer, key = ntlm_authenticate(first, token[at:] if at >= 0 else b"", self.user, self._password)
        _, r = setup(answer, (OK,))
        if struct.unpack_from("<H", r, 2)[0] & 3:
            raise NasError("the NAS only let this user in as a guest: check the user name and password")
        self._key = key
        path = f"\\\\{self.host}\\{self.share}".encode("utf-16-le")
        self._call(TREE_CONNECT, struct.pack("<HHHH", 9, 0, 72, len(path)) + path)

    def drop(self):
        if self.sock:
            try:
                self.sock.close()
            except OSError:
                pass
        self.sock = None

    def close(self):
        if self.sock:
            try:
                self._call(TREE_DISCONNECT, struct.pack("<HH", 4, 0))
                self._call(LOGOFF, struct.pack("<HH", 4, 0))
            except OSError:
                pass
        self.drop()

    # messages
    def _recv(self, n):
        buf = bytearray()
        while len(buf) < n:
            piece = self.sock.recv(min(n - len(buf), IO_CHUNK))
            if not piece:
                raise ConnectionError("closed by the NAS")
            buf += piece
        return bytes(buf)

    def _sign(self, msg):
        return hmac.new(self._key, msg[:48] + bytes(16) + msg[64:], hashlib.sha256).digest()[:16]

    def _call(self, command, body, allowed=(OK,), payload=0):
        """One request and its answer -> (status, body). Any status not in `allowed` raises."""
        if not self.sock:
            raise NasError("not connected to the NAS", lost=True)
        charge = max(1, (payload + 65535) // 65536) if self.large else 0
        mid, self.mid = self.mid, self.mid + max(1, charge)
        flags = 8 if self._key else 0
        head = struct.pack("<4sHHIHHIIQIIQ16s", b"\xfeSMB", 64, charge, 0, command, CREDITS, flags, 0, mid, 0,
                           self.tree, self.session, bytes(16))
        msg = head + body
        if self._key:
            msg = msg[:48] + self._sign(msg) + msg[64:]
        self.credits -= max(1, charge)
        try:
            self.sock.sendall(struct.pack(">I", len(msg)) + msg)
            while True:
                size = struct.unpack(">I", self._recv(4))[0] & 0xFFFFFF
                r = self._recv(size)
                if size < 64 or r[:4] != b"\xfeSMB":
                    raise ConnectionError("not an SMB2 answer")
                status, _, granted, rflags, _, rmid, _, tree, session = struct.unpack_from("<IHHIIQIIQ", r, 8)
                if rmid != mid:
                    continue
                self.credits += granted
                if status == PENDING:
                    continue
                break
        except OSError as e:
            self.drop()
            why = "no answer in time" if isinstance(e, TimeoutError) else (e.strerror or str(e))
            if command == NEGOTIATE:
                raise NasError(f"{self.host} closed the connection ({why}): allow SMB2 there (it may be set to SMB3 "
                               "only)", lost=True) from None
            raise NasError(f"lost the connection to the NAS ({why})", lost=True) from None
        if self._key and (not rflags & 8 or not hmac.compare_digest(r[48:64], self._sign(r))):
            self.drop()
            raise NasError("the NAS's answer has a wrong signature; the connection was closed", lost=True)
        if command == SESSION_SETUP:
            self.session = session
        elif command == TREE_CONNECT and status == OK:
            self.tree = tree
        if status not in allowed:
            if status in NOT_FOUND and command == CREATE:
                raise FileNotFoundError(2, "not on the NAS")
            if status == COLLISION:
                raise FileExistsError(17, "already on the NAS")
            raise NasError(MESSAGES.get(status, f"the NAS answered with error 0x{status:08X}"), status)
        return status, r[64:]

    def _span(self, limit):
        """How many bytes one read or write may carry with the credits the server granted."""
        return max(1, min(limit, max(1, self.credits) * 65536)) if self.large else limit

    # files (paths are relative to the shared folder, with "/")
    def create(self, path, access, disposition, options=0, share=7):
        """CREATE. disposition: 1 open, 2 create new, 3 open or create, 5 overwrite or create. -> (id, size)"""
        if not self.sock:
            self.connect()
        name = path.strip("/").replace("/", "\\").encode("utf-16-le")
        body = struct.pack("<HBBIQQIIIIIHHII", 57, 0, 0, 2, 0, 0, access, 0, share, disposition, options, 120,
                           len(name), 0, 0) + (name or b"\0\0")
        _, r = self._call(CREATE, body)
        return r[64:80], struct.unpack_from("<Q", r, 48)[0]

    def close_file(self, fid):
        self._call(CLOSE, struct.pack("<HHI", 24, 0, 0) + fid)

    def flush(self, fid):
        self._call(FLUSH, struct.pack("<HHI", 24, 0, 0) + fid)

    def read(self, fid, offset, n):
        n = min(n, self._span(self.max_read))
        body = struct.pack("<HBBIQ16sIIIHH", 49, 80, 0, n, offset, fid, 0, 0, 0, 0, 0) + b"\0"
        status, r = self._call(READ, body, (OK, END_OF_FILE), payload=n)
        if status == END_OF_FILE:
            return b""
        start, size = r[2] - 64, struct.unpack_from("<I", r, 4)[0]
        if start < 16 or start + size > len(r) or size > n:
            raise NasError("the NAS sent a malformed answer")
        return r[start:start + size]

    def write(self, fid, offset, data):
        done = 0
        while done < len(data):
            piece = bytes(data[done:done + self._span(self.max_write)])
            body = struct.pack("<HHIQ16sIIHHI", 49, 112, len(piece), offset + done, fid, 0, 0, 0, 0, 0) + piece
            _, r = self._call(WRITE, body, payload=len(piece))
            wrote = struct.unpack_from("<I", r, 4)[0]
            if not 0 < wrote <= len(piece):
                raise NasError("the NAS didn't write the data")
            done += wrote

    def set_info(self, fid, info_class, data):
        self._call(SET_INFO, struct.pack("<HBBIHHI16s", 33, 1, info_class, len(data), 96, 0, 0, fid) + data)

    def names(self, fid):
        out, star = [], "*".encode("utf-16-le")
        while True:
            body = struct.pack("<HBBI16sHHI", 33, 12, 0, 0, fid, 96, len(star), 65536) + star
            status, r = self._call(QUERY_DIRECTORY, body, (OK, NO_MORE_FILES), payload=65536)
            if status == NO_MORE_FILES:
                return out
            off, size = struct.unpack_from("<HI", r, 2)
            buf, i = r[off - 64:off - 64 + size], 0
            while True:
                following, _, n = struct.unpack_from("<III", buf, i)
                name = buf[i + 12:i + 12 + n].decode("utf-16-le", "replace")
                if name not in (".", ".."):
                    out.append(name)
                if not following:
                    break
                i += following

    def free(self, fid):
        body = struct.pack("<HBBIHHIII16s", 41, 2, 7, 4096, 0, 0, 0, 0, 0, fid)
        _, r = self._call(QUERY_INFO, body)
        off = struct.unpack_from("<H", r, 2)[0] - 64
        _, avail, _, sectors, size = struct.unpack_from("<QQQII", r, off)
        return avail * sectors * size


READ_ACCESS, WRITE_ACCESS, DELETE_ACCESS = 0x00120089, 0x00120116, 0x00110080
DIRECTORY, NOT_DIRECTORY = 0x1, 0x40


class _File:
    def __init__(self, share, fid):
        self.share, self.fid, self.pos, self.buf = share, fid, 0, bytearray()

    def read(self, n):
        data = self.share.read(self.fid, self.pos, n)
        self.pos += len(data)
        return data

    def write(self, data):
        self.buf += data
        while len(self.buf) >= IO_CHUNK:
            self._put(self.buf[:IO_CHUNK])
            del self.buf[:IO_CHUNK]

    def _put(self, data):
        self.share.write(self.fid, self.pos, data)
        self.pos += len(data)

    def finish(self):
        """The rest of the written data, on the NAS's disk."""
        self._put(self.buf)
        self.buf = bytearray()
        self.share.flush(self.fid)

    def close(self):
        fid, self.fid = self.fid, None
        if fid and self.share.sock:
            self.share.close_file(fid)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        try:
            self.close()
        except OSError:
            if not exc[0]:
                raise


class SmbStore:
    r"""The storage folder \\host\share\folder. Same methods as coldstorage.LocalStore."""

    def __init__(self, path, user, password):
        host, port, share, self.base = parse_path(path)
        self.name = "\\\\" + host + (f":{port}" if port != 445 else "") + "\\" + "\\".join(
            [share] + (self.base.split("/") if self.base else []))
        self.share = Share(host, port, share, user, password)

    def connect(self):
        """Log in, and make the folder inside the shared folder when it isn't there yet."""
        self.share.connect()
        made = ""
        for part in self.base.split("/") if self.base else []:
            made = f"{made}/{part}"
            self._mkdir(made)
        return self

    def close(self):
        self.share.close()

    def path(self, rel):
        return "\\".join([self.name] + (rel.split("/") if rel else []))

    def _full(self, rel):
        return f"{self.base}/{rel}".strip("/")

    def _mkdir(self, full):
        fid, _ = self.share.create(full, READ_ACCESS, 3, DIRECTORY)
        self.share.close_file(fid)

    def _open(self, rel, access, disposition, options=NOT_DIRECTORY):
        return _File(self.share, self.share.create(self._full(rel), access, disposition, options)[0])

    def exists(self, rel):
        try:
            self._open(rel, 0x80, 1, 0).close()
            return True
        except FileNotFoundError:
            return False

    def mkdir(self, rel):
        self._mkdir(self._full(rel))

    def listdir(self, rel=""):
        with self._open(rel, READ_ACCESS, 1, DIRECTORY) as d:
            return self.share.names(d.fid)

    def size(self, rel):
        fid, size = self.share.create(self._full(rel), 0x80, 1, NOT_DIRECTORY)
        self.share.close_file(fid)
        return size

    def open_read(self, rel):
        return self._open(rel, READ_ACCESS, 1)

    def open_write(self, rel):
        return self._open(rel, WRITE_ACCESS, 5)

    def read(self, rel):
        out = bytearray()
        with self.open_read(rel) as f:
            while True:
                piece = f.read(IO_CHUNK)
                if not piece:
                    return bytes(out)
                out += piece

    def write(self, rel, data, new=False):
        """The whole file at once. new: FileExistsError when it's already there."""
        with self._open(rel, WRITE_ACCESS, 2 if new else 5) as f:
            f.write(data)
            f.finish()

    def replace(self, src, dst):
        name = self._full(dst).replace("/", "\\").encode("utf-16-le")
        with self._open(src, DELETE_ACCESS, 1) as f:
            self.share.set_info(f.fid, 10, struct.pack("<B7xQI", 1, 0, len(name)) + name)

    def unlink(self, rel):
        with self._open(rel, DELETE_ACCESS, 1) as f:
            self.share.set_info(f.fid, 13, b"\x01")

    def free(self):
        with self._open("", READ_ACCESS, 1, DIRECTORY) as d:
            return self.share.free(d.fid)

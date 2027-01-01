"""Organize: moving files. Takes a resolved list of moves (organize_plan.py decides them) and carries it out safely.

Same drive: Stash's moveFiles renames the file and updates its record.

Other drive: moveFiles would copy without a checksum or a flush to disk, leave half a file behind when it fails, and keep
Stash's database locked for the whole copy. So the copy is made here, flushed and read back, and moveFiles then only
carries an empty placeholder across to update the record:

  1. copy <old> to <new folder>/.mrstash-<file id>.part, flush, read it back, compare SHA-256
  2. rename <old> to .mrstash-keep-<file id> (same folder) and put an empty file at <old>
  3. moveFiles <old> -> <new>: instant, the scene keeps its id and everything on it
  4. rename the .part over the empty <new>, check it, then delete the kept original

The journal gets a line before and after each move. recover() looks at the disk and at Stash's record to finish or take
back whatever a killed run left half done. The original is only ever deleted after step 4's check.
"""

import errno
import hashlib
import json
import os
import shutil
import stat
import time

CHUNK = 8 * 1024 * 1024


class MoveError(Exception):
    """This file wasn't moved; the message is for the user. Nothing was lost."""


class NoSpace(MoveError):
    pass


class Cancelled(Exception):
    pass


class StashGone(Exception):
    """Stash stopped answering, so the state of a move is unknown until recover() can ask."""


class Unclear(MoveError):
    """The files aren't what they should be. Nothing was deleted; someone has to look."""


# ── Drives ────────────────────────────────────────────────────────────────────

class Volumes:
    """Drives as this process sees them, which is how Stash sees them: plugins run inside Stash's own environment."""

    def __init__(self, mountinfo="/proc/self/mountinfo"):
        self.mounts, self._near, self._info = [], {}, {}
        try:
            with open(mountinfo, encoding="utf-8", errors="surrogateescape") as f:
                for line in f:
                    p = line.split()[4]
                    for esc, c in (("\\040", " "), ("\\011", "\t"), ("\\012", "\n"), ("\\134", "\\")):
                        p = p.replace(esc, c)
                    self.mounts.append(p)
        except (OSError, IndexError):
            pass

    def existing(self, path):
        """path, or its nearest parent that exists."""
        if path not in self._near:
            p = path
            while not os.path.isdir(p) and os.path.dirname(p) != p:
                p = os.path.dirname(p)
            self._near[path] = os.path.realpath(p)
        return self._near[path]

    def mount(self, path):
        real = self.existing(path)
        hits = [m for m in self.mounts if real == m or real.startswith(m.rstrip("/") + "/")]
        return max(hits, key=len) if hits else ""

    def dev(self, path):
        return os.stat(self.existing(path)).st_dev

    def info(self, path):
        near = self.existing(path)
        if near not in self._info:
            u = shutil.disk_usage(near)
            self._info[near] = {"dev": str(self.dev(path)), "mount": self.mount(path) or near, "total": u.total, "free": u.free}
        return self._info[near]

    def needs_copy(self, src_dir, dst_dir):
        """A rename can't cross filesystems, nor two bind mounts of one filesystem even though st_dev is the same there."""
        return self.dev(src_dir) != self.dev(dst_dir) or self.mount(src_dir) != self.mount(dst_dir)

    def free_now(self, path):
        p = path
        while not os.path.isdir(p) and os.path.dirname(p) != p:
            p = os.path.dirname(p)
        return shutil.disk_usage(p).free

    def forget(self):
        self._near.clear()
        self._info.clear()


# ── Journal ───────────────────────────────────────────────────────────────────

class Journal:
    """One JSON object per line, flushed to disk before the next step happens."""

    def __init__(self, path):
        self.path = path

    def add(self, ev, **data):
        line = json.dumps({"t": round(time.time(), 2), "ev": ev, **data})
        torn = False
        try:
            with open(self.path, "rb") as f:
                f.seek(-1, os.SEEK_END)
                torn = f.read(1) != b"\n"
        except OSError:
            pass
        with open(self.path, "a", encoding="utf-8") as f:
            f.write(("\n" if torn else "") + line + "\n")
            f.flush()
            os.fsync(f.fileno())

    def read(self):
        out = []
        try:
            with open(self.path, encoding="utf-8") as f:
                for line in f:
                    try:
                        out.append(json.loads(line))
                    except ValueError:
                        pass            # the line being written when the run was killed
        except FileNotFoundError:
            pass
        return out


def open_moves(events):
    """Moves that were started but have neither finished nor failed."""
    pending = {}
    for e in events:
        if e["ev"] == "start":
            pending[(e["old"], e["new"])] = dict(e)
        elif e["ev"] == "copied" and (e["old"], e["new"]) in pending:
            pending[(e["old"], e["new"])]["sha"] = e["sha"]
        elif e["ev"] in ("done", "failed", "stuck"):
            pending.pop((e["old"], e["new"]), None)
    return list(pending.values())


def net_moves(events):
    """[{row, file_id, kind, old, new}]: where the run's files came from and where they ended up, in order."""
    at = {}
    for e in events:
        if e["ev"] != "done":
            continue
        prev = at.pop(e["old"], None)
        origin = prev["old"] if prev else e["old"]
        if origin != e["new"]:
            at[e["new"]] = {"row": e.get("row"), "file_id": e.get("file_id"), "kind": e["kind"],
                            "old": origin, "new": e["new"]}
    return list(at.values())


def row_results(events):
    """{row id: last result event}"""
    return {e["row"]: e for e in events if e["ev"] == "row"}


# ── Copying ───────────────────────────────────────────────────────────────────

def _fsync_dir(folder):
    try:
        fd = os.open(folder, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def sha_of(path, tick=None):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        if hasattr(os, "posix_fadvise"):
            os.posix_fadvise(f.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)   # read the disk, not the cache
        while chunk := f.read(CHUNK):
            h.update(chunk)
            if tick:
                tick(0)
    return h.hexdigest()


def verified_copy(src, part, tick=None):
    """Copy src to part, flush it, read it back. Returns the SHA-256. On any problem part is removed."""
    before = os.stat(src)
    try:
        h = hashlib.sha256()
        with open(src, "rb") as r, open(part, "xb") as w:
            while chunk := r.read(CHUNK):
                h.update(chunk)
                w.write(chunk)
                if tick:
                    tick(len(chunk))
            w.flush()
            os.fsync(w.fileno())
        after = os.stat(src)
        if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
            raise MoveError("The file changed while it was being copied. Try again when nothing is writing to it.")
        try:
            os.chmod(part, stat.S_IMODE(before.st_mode))
        except OSError:
            pass                        # some network and USB drives have no permissions to set
        os.utime(part, ns=(before.st_atime_ns, before.st_mtime_ns))
        if os.path.getsize(part) != before.st_size or sha_of(part, tick) != h.hexdigest():
            raise MoveError("The copy doesn't match the original (checksum). The original is untouched; check the destination drive.")
        return h.hexdigest()
    except BaseException as e:
        _unlink(part)
        if isinstance(e, OSError):
            if e.errno in (errno.ENOSPC, errno.EDQUOT):
                raise NoSpace("The destination drive filled up during the copy. The original is untouched.")
            raise MoveError(f"Copy failed: {e.strerror or e}")
        raise


def _unlink(path):
    try:
        os.unlink(path)
    except FileNotFoundError:
        pass


def _size(path):
    """Size of a file, or None if nothing is there."""
    try:
        return os.lstat(path).st_size
    except FileNotFoundError:
        return None


# ── Moving ────────────────────────────────────────────────────────────────────

class Mover:
    """stash needs move_file(file_id, folder, name), which raises MoveError when Stash refuses and StashGone when it
    doesn't answer, and file_path(file_id), the path in Stash's record."""

    def __init__(self, stash, volumes, journal, roots, reserve=None, tick=None):
        self.stash, self.volumes, self.journal = stash, volumes, journal
        self.roots, self.reserve, self.tick = [os.path.normpath(r) for r in roots], reserve, tick
        self._renames = {}

    def _inside(self, path):
        real = os.path.join(self.volumes.existing(os.path.dirname(path)), "x")
        return any(path.startswith(r.rstrip("/\\") + os.sep) for r in self.roots) and \
            any(real.startswith(os.path.realpath(r).rstrip("/\\") + os.sep) for r in self.roots)

    def can_rename(self, src_dir, dst_dir):
        """Try it with an empty file: some setups (bind mounts, merged drives) refuse although the drive is the same."""
        near = self.volumes.existing(dst_dir)
        key = (src_dir, near)
        if key not in self._renames:
            name = f".mrstash-probe-{os.getpid()}"
            a, b = os.path.join(src_dir, name), os.path.join(near, name)
            try:
                if os.path.realpath(src_dir) == near:
                    self._renames[key] = True
                    return True
                with open(a, "xb"):
                    pass
                os.rename(a, b)
                self._renames[key] = True
            except OSError as e:
                if e.errno != errno.EXDEV:
                    raise MoveError(f"Stash can't write here ({e.strerror}): {src_dir if not os.path.exists(a) else near}")
                self._renames[key] = False
            finally:
                _unlink(a)
                _unlink(b)
        return self._renames[key]

    def check_space(self, new, size):
        from organize_plan import default_reserve
        folder = os.path.dirname(new)
        keep = default_reserve(self.volumes.info(folder)["total"]) if self.reserve is None else self.reserve
        free = self.volumes.free_now(folder)
        if free - size < keep:
            raise NoSpace(f"Not enough space on the destination drive: {free // 2**20} MB free, {size // 2**20} MB to copy, "
                          f"{keep // 2**20} MB to keep free.")

    def move(self, old, new, row=None, file_id=None, kind="video"):
        """Move one file; file_id is Stash's file id, or None for a file Stash has no record of."""
        ids = {"old": old, "new": new, "row": row, "file_id": file_id, "kind": kind}
        if not self._inside(new):
            raise MoveError("The destination is outside Stash's library folders.")
        if os.path.lexists(new):
            raise MoveError("A file with that name is already there.")
        if not os.path.isfile(old) or os.path.islink(old):
            raise MoveError("The file isn't there any more.")
        src_dir, dst_dir = os.path.split(old)[0], os.path.split(new)[0]
        copy = not self.can_rename(src_dir, dst_dir)
        size = os.path.getsize(old)
        if copy:
            self.check_space(new, size)
        self.journal.add("start", mode="copy" if copy else "rename", size=size, **ids)
        made = []
        try:
            if copy or not file_id:
                made = self._mkdirs(dst_dir)
            if copy:
                self._copy_move(ids, old, new, size)
            elif file_id:
                self.stash.move_file(file_id, dst_dir, os.path.basename(new))
            else:
                _rename_new(old, new)
            if _size(new) != size or os.path.lexists(old):
                raise Unclear(f"{new} isn't what it should be after the move")
        except Unclear as e:
            self.journal.add("stuck", error=str(e), **ids)
            raise
        except (MoveError, Cancelled, OSError) as e:
            for d in reversed(made):
                try:
                    os.rmdir(d)
                except OSError:
                    break
            msg = str(e) if isinstance(e, MoveError) else "Stopped" if isinstance(e, Cancelled) else (e.strerror or str(e))
            self.journal.add("failed", error=msg, **ids)
            raise e if not isinstance(e, OSError) else MoveError(msg)
        self.journal.add("done", mode="copy" if copy else "rename", **ids)
        return "copy" if copy else "rename"

    def _mkdirs(self, folder):
        made, cur = [], folder
        while not os.path.isdir(cur):
            made.insert(0, cur)
            cur = os.path.dirname(cur)
        for d in made:
            os.mkdir(d, 0o755)
        return made

    def _names(self, file_id, old, new):
        tag = str(file_id) if file_id else hashlib.sha1(old.encode("utf-8", "surrogateescape")).hexdigest()[:12]
        return (os.path.join(os.path.dirname(new), f".mrstash-{tag}.part"),
                os.path.join(os.path.dirname(old), f".mrstash-keep-{tag}"))

    def _copy_move(self, ids, old, new, size):
        part, keep = self._names(ids["file_id"], old, new)
        if os.path.lexists(keep):
            raise MoveError(f"An earlier move left {keep}. Resume that run first.")
        _unlink(part)
        sha = verified_copy(old, part, self.tick)
        self.journal.add("copied", sha=sha, **ids)
        if not ids["file_id"]:
            _rename_new(part, new)
            _fsync_dir(os.path.dirname(new))
            os.unlink(old)
            return
        os.rename(old, keep)
        try:
            with open(old, "xb"):
                pass
            self.stash.move_file(ids["file_id"], os.path.dirname(new), os.path.basename(new))
        except (MoveError, OSError):
            self._put_back(old, new, part, keep)
            raise
        self._finish(new, part, keep, size)

    def _put_back(self, old, new, part, keep):
        if _size(old) == 0:
            os.unlink(old)
        if os.path.lexists(old):
            raise Unclear(f"{old} and {keep} both exist; nothing was deleted. Look at them before going on.")
        os.rename(keep, old)
        if _size(new) == 0:
            os.unlink(new)              # the empty placeholder, never a real file
        _unlink(part)

    def _finish(self, new, part, keep, size):
        if _size(new) not in (0, None):
            raise Unclear(f"{new} was filled by something else; the original is kept as {keep}.")
        os.replace(part, new)
        _fsync_dir(os.path.dirname(new))
        if _size(new) != size:
            raise Unclear(f"{new} has the wrong size; the original is kept as {keep}.")
        os.unlink(keep)

    def recover(self, e):
        """Finish or take back a move whose run was killed. Returns "done", "failed" (= back where it was) or "stuck"."""
        try:
            return self._recover(e)
        except (MoveError, OSError) as err:
            self.journal.add("stuck", error=str(err), **{k: e.get(k) for k in ("old", "new", "row", "file_id", "kind")})
            return "stuck"

    def _recover(self, e):
        old, new, fid = e["old"], e["new"], e.get("file_id")
        ids = {k: e.get(k) for k in ("old", "new", "row", "file_id", "kind")}
        part, keep = self._names(fid, old, new)
        record = self.stash.file_path(fid) if fid else None

        def end(ev, **kw):
            self.journal.add(ev, recovered=True, **kw, **ids)
            return ev

        def stuck(why):
            raise Unclear(f"{why} Nothing was deleted. Look at {old} and {new}.")

        if e.get("mode") == "copy" and fid:
            if os.path.lexists(keep):
                if record == new:
                    if os.path.lexists(part):
                        self._finish(new, part, keep, e["size"])
                    elif _size(new) == e["size"] and e.get("sha") and sha_of(new) == e["sha"]:
                        os.unlink(keep)
                    else:
                        stuck(f"The moved file can't be confirmed; the original is {keep}.")
                    return end("done", mode="copy")
                if record == old:
                    self._put_back(old, new, part, keep)
                    return end("failed", error="Interrupted; the file is back where it was")
                stuck(f"Stash has another path for this file; the original is {keep}.")
            if record == new and _size(new) == e["size"] and not os.path.lexists(old):
                return end("done", mode="copy")
            if record == old and os.path.lexists(old):
                _unlink(part)
                return end("failed", error="Interrupted before the file was moved")
            stuck("This move was interrupted and can't be sorted out automatically.")
        if fid:
            there, here = os.path.lexists(new), os.path.lexists(old)
            if record == new and there and not here:
                return end("done", mode="rename")
            if record == old and here:
                return end("failed", error="Interrupted before the file was moved")
            if record == old and there and not here and _size(new) == e["size"]:
                _rename_new(new, old)   # killed between the rename and Stash saving the record
                return end("failed", error="Interrupted; the file is back where it was")
            stuck("This move was interrupted and can't be sorted out automatically.")
        if e.get("mode") == "copy":
            _unlink(part)
            if os.path.lexists(new) and os.path.lexists(old):
                if not e.get("sha") or sha_of(new) != e["sha"] or sha_of(old) != e["sha"]:
                    stuck("Two different files are left from an interrupted copy.")
                os.unlink(old)
        if os.path.lexists(new) and os.path.lexists(old):
            if not os.path.samefile(new, old):
                stuck("Both the old and the new file exist.")
            os.unlink(old)              # killed between linking the new name and removing the old one
        return end("done", mode=e.get("mode")) if os.path.lexists(new) else end("failed", error="Interrupted before the file was moved")


def _rename_new(old, new):
    """Rename that never replaces a file, also if one appears at the last moment."""
    try:
        os.link(old, new)
    except FileExistsError:
        raise MoveError("A file with that name is already there.")
    except OSError:
        if os.path.lexists(new):        # no hard links on this drive
            raise MoveError("A file with that name is already there.")
        os.rename(old, new)
        return
    os.unlink(old)


# ── Empty folders ─────────────────────────────────────────────────────────────

def empty_folders(starts, roots, limit=20000):
    """Folders at or below starts that hold no file at all, parents after their children. Library folders are never listed."""
    keep = {os.path.realpath(r) for r in roots}
    found, seen = [], set()

    def scan(d):
        seen.add(d)
        try:
            entries = list(os.scandir(d))
        except OSError:
            return False
        empty = len(seen) < limit
        for e in entries:
            if e.is_symlink() or not e.is_dir(follow_symlinks=False) or not scan(e.path):
                empty = False
        real = os.path.realpath(d)
        if empty and not os.path.ismount(d) and not any(k == real or k.startswith(real + os.sep) for k in keep):
            found.append(d)
            return True
        return False

    for s in sorted(set(starts), key=len):
        if s not in seen and os.path.isdir(s) and not os.path.islink(s):
            scan(s)
    return found


def remove_folders(folders, roots):
    """Remove the given folders if they are really empty (rmdir only). Returns (removed, [(folder, reason)])."""
    keep = {os.path.realpath(r) for r in roots}
    removed, kept = [], []
    for d in sorted(set(folders), key=lambda p: (-p.count(os.sep), p)):
        real = os.path.realpath(d)
        if not any(real.startswith(k.rstrip(os.sep) + os.sep) for k in keep) or any(k == real or k.startswith(real + os.sep) for k in keep):
            kept.append((d, "not a folder inside a library"))
            continue
        try:
            os.rmdir(d)
            removed.append(d)
        except OSError as e:
            kept.append((d, "not empty" if e.errno in (errno.ENOTEMPTY, errno.EEXIST) else e.strerror or str(e)))
    return removed, kept

"""Bounded durable controller snapshots (Linux)."""
import copy
import hashlib
import json
import os
import stat

import controller

MAX_STATE = 1024 * 1024
STATE_NAME = "controller-state.json"


class StateStoreError(ValueError):
    pass


class StateStore:
    """Store snapshots under a pre-created private directory; guard is checked on every operation."""
    def __init__(self, root, plan, guard, *, resume=False):
        if not os.path.isabs(root) or type(root) is not str:
            raise StateStoreError("absolute root required")
        if not callable(guard) or type(resume) is not bool:
            raise StateStoreError("guard and explicit resume required")
        controller.validate_plan(plan)
        self.plan = copy.deepcopy(plan)
        self.guard = guard
        self.poisoned = False
        self.root = os.path.abspath(root)
        cur = os.path.sep
        for part in self.root.split(os.path.sep)[1:]:
            cur = os.path.join(cur, part)
            if os.path.islink(cur):
                raise StateStoreError("symlink root ancestor refused")
        self.dfd = os.open(self.root, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0))
        st = os.fstat(self.dfd)
        if not stat.S_ISDIR(st.st_mode) or st.st_mode & 0o077:
            os.close(self.dfd)
            raise StateStoreError("root must be a private directory")
        self.root_identity = (st.st_dev, st.st_ino)
        self.expected_sha256 = None
        try:
            self._guard_pin()
            raw = self._read_raw()
        except FileNotFoundError:
            if resume:
                self.close(); raise StateStoreError("resume requires existing state")
            return
        except Exception as exc:
            self.close()
            if isinstance(exc, StateStoreError): raise
            raise StateStoreError("unsafe existing state") from exc
        if not resume:
            self.close()
            raise StateStoreError("existing state requires explicit resume")
        try:
            self._decode(raw)
        except Exception:
            self.close()
            raise
        self.expected_sha256 = hashlib.sha256(raw).hexdigest()
        if resume:
            try:
                self._guard_pin()
                fd = self._open_state(os.O_RDONLY)
                try:
                    os.fsync(fd)
                finally:
                    os.close(fd)
                self._guard_pin()
                os.fsync(self.dfd)
                self._guard_pin()
                if hashlib.sha256(self._read_raw()).hexdigest() != self.expected_sha256:
                    raise OSError("state changed during resume sync")
            except Exception as exc:
                self.poisoned = True
                self.close()
                raise StateStoreError("resume durability confirmation failed") from exc

    def _guard_pin(self):
        if self.poisoned:
            raise StateStoreError("store is poisoned")
        try:
            if self.guard() is not True:
                raise StateStoreError("held guard required")
            st = os.stat(self.root, follow_symlinks=False)
            if (st.st_dev, st.st_ino) != self.root_identity or not stat.S_ISDIR(st.st_mode):
                raise StateStoreError("root identity changed")
        except Exception as exc:
            raise StateStoreError("guard or root pin failed") from exc

    def _open_state(self, flags):
        return os.open(STATE_NAME, flags | getattr(os, "O_NOFOLLOW", 0), dir_fd=self.dfd)

    def _read_raw(self):
        self._guard_pin()
        fd = self._open_state(os.O_RDONLY)
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or st.st_size > MAX_STATE:
                raise StateStoreError("unsafe or oversized state")
            raw = bytearray()
            while len(raw) <= MAX_STATE:
                chunk = os.read(fd, min(65536, MAX_STATE + 1 - len(raw)))
                if not chunk: break
                raw.extend(chunk)
            if len(raw) > MAX_STATE:
                raise StateStoreError("oversized state")
            after = os.fstat(fd)
            self._guard_pin()
            now = os.stat(STATE_NAME, dir_fd=self.dfd, follow_symlinks=False)
            identity = lambda x: (x.st_dev, x.st_ino, x.st_size, x.st_mtime_ns, x.st_ctime_ns, x.st_nlink)
            if (identity(after) != identity(st) or len(raw) != st.st_size or
                    identity(now) != identity(st)):
                raise StateStoreError("state identity changed")
            return bytes(raw)
        finally:
            os.close(fd)

    def _decode(self, raw):
        try:
            state = json.loads(raw.decode("utf-8"))
            if controller.canonical(state) != raw:
                raise ValueError("noncanonical JSON")
            controller._check_state(self.plan, state)
            return state
        except Exception as exc:
            raise StateStoreError("invalid controller state") from exc

    def load(self):
        raw = self._read_raw()
        state = self._decode(raw)
        digest = hashlib.sha256(raw).hexdigest()
        self.expected_sha256 = digest
        return copy.deepcopy(state), digest

    def save(self, state, expected_sha256):
        self._guard_pin()
        candidate = copy.deepcopy(state)
        controller._check_state(self.plan, candidate)
        raw = controller.canonical(candidate)
        if len(raw) > MAX_STATE:
            raise StateStoreError("state exceeds 1 MiB")
        if expected_sha256 != self.expected_sha256:
            raise StateStoreError("predecessor expectation mismatch")
        current = None
        try:
            current = self._read_raw()
        except FileNotFoundError:
            pass
        actual = hashlib.sha256(current).hexdigest() if current is not None else None
        if actual != expected_sha256:
            raise StateStoreError("stale predecessor")
        temp = ".controller-state.tmp"
        try:
            self._guard_pin()
            tfd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600, dir_fd=self.dfd)
            try:
                view = memoryview(raw)
                while view:
                    n = os.write(tfd, view)
                    if n <= 0: raise OSError("short write")
                    view = view[n:]
                self._guard_pin(); os.fsync(tfd)
            finally:
                os.close(tfd)
            self._guard_pin()
            latest = None
            try:
                latest = self._read_raw()
            except FileNotFoundError:
                pass
            if latest != current or (hashlib.sha256(latest).hexdigest() if latest is not None else None) != expected_sha256:
                raise OSError("predecessor changed before replacement")
            self._guard_pin()
            if actual is None:
                os.link(temp, STATE_NAME, src_dir_fd=self.dfd, dst_dir_fd=self.dfd, follow_symlinks=False)
                os.unlink(temp, dir_fd=self.dfd)
            else:
                os.replace(temp, STATE_NAME, src_dir_fd=self.dfd, dst_dir_fd=self.dfd)
            self._guard_pin(); os.fsync(self.dfd)
            readback = self._read_raw()
            if readback != raw: raise OSError("state readback mismatch")
            digest = hashlib.sha256(readback).hexdigest()
            self.expected_sha256 = digest
            return digest
        except Exception as exc:
            self.poisoned = True
            raise StateStoreError("snapshot outcome unknown; store poisoned") from exc

    def close(self):
        if getattr(self, "dfd", None) is not None:
            os.close(self.dfd)
            self.dfd = None

    def __enter__(self): return self
    def __exit__(self, *exc): self.close()

"""Persistent cross-job intent fence for the owned writer candidate."""
import copy
import hashlib
import json
import os
import secrets
import stat

from atomic_metadata import publish_noreplace
import controller

MARKER = "active-job.json"
REGISTRY_MARKERS = ("active-session.json", "pending-job.json", "failure.json")
MAX_MARKER = 16384
SAFE_FINAL = {"ready", "waiting", "migration_finished_post_backup_required"}


class GlobalWriterFenceError(ValueError):
    pass


def _pin_dir(path):
    try: path = os.fspath(path)
    except TypeError as exc: raise GlobalWriterFenceError("absolute directory required") from exc
    if type(path) is not str or not os.path.isabs(path) or os.path.realpath(path) != path:
        raise GlobalWriterFenceError("absolute directory required")
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    st = os.fstat(fd)
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.geteuid() or st.st_mode & 0o077:
        os.close(fd)
        raise GlobalWriterFenceError("rootowned_private_directory_required")
    return fd, (st.st_dev, st.st_ino)


def _read_file(dfd, name, limit):
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dfd)
    try:
        st = os.fstat(fd)
        if (not stat.S_ISREG(st.st_mode) or st.st_uid != os.geteuid()
                or st.st_nlink != 1 or st.st_size > limit):
            raise GlobalWriterFenceError("unsafe_bounded_file")
        raw = os.read(fd, limit + 1)
        if len(raw) != st.st_size or len(raw) > limit:
            raise GlobalWriterFenceError("file_size_changed")
        return raw, (st.st_dev, st.st_ino)
    finally:
        os.close(fd)


def _lexists(dfd, name):
    try:
        os.stat(name, dir_fd=dfd, follow_symlinks=False)
        return True
    except FileNotFoundError:
        return False


class GlobalWriterFence:
    def __init__(self, namespace_root, plan, guard):
        controller.validate_plan(plan)
        if not callable(guard):
            raise GlobalWriterFenceError("guard_required")
        self.plan = copy.deepcopy(plan)
        self.plan_hash = controller.plan_sha256(self.plan)
        self.guard = guard
        self.root = namespace_root
        self.dfd, self.root_identity = _pin_dir(namespace_root)
        self.nonce = secrets.token_hex(16)
        self.raw = None
        self.marker_identity = None

    def acquire(self):
        if self.raw is not None:
            raise GlobalWriterFenceError("already_acquired")
        if self.guard() is not True:
            raise GlobalWriterFenceError("guard_lost")
        if _lexists(self.dfd, MARKER):
            raise GlobalWriterFenceError("global_writer_already_active")
        obj = {"format": "global-writer-intent.v1", "plan_sha256": self.plan_hash,
               "nonce": self.nonce}
        self.raw = json.dumps(obj, sort_keys=True, separators=(",", ":")).encode()
        try:
            publish_noreplace(self.dfd, MARKER, self.raw, self.guard, max_bytes=MAX_MARKER)
            raw, identity = _read_file(self.dfd, MARKER, MAX_MARKER)
            if raw != self.raw:
                raise GlobalWriterFenceError("marker_readback_mismatch")
            self.marker_identity = identity
            return True
        except Exception:
            # Ambiguous publication is intentionally retained as a fence.
            raise

    def release_clean(self, result, state_root, native_registry, target_registry):
        if self.raw is None or self.marker_identity is None:
            return False
        try:
            controller._check_state(self.plan, result)
            if result.get("inflight") is not None or result.get("status") not in SAFE_FINAL:
                return False
            opened = []
            try:
                sfd, sid = _pin_dir(state_root); opened.append(sfd)
                nfd, nid = _pin_dir(native_registry); opened.append(nfd)
                tfd, tid = _pin_dir(target_registry); opened.append(tfd)
                state_raw, _ = _read_file(sfd, "controller-state.json", 1024 * 1024)
                if state_raw != controller.canonical(result):
                    return False
                if any(_lexists(fd, marker) for fd in (nfd, tfd) for marker in REGISTRY_MARKERS):
                    return False
                if self.guard() is not True:
                    return False
                for path, identity in ((self.root, self.root_identity), (state_root, sid), (native_registry, nid), (target_registry, tid)):
                    current = os.stat(path, follow_symlinks=False)
                    if not stat.S_ISDIR(current.st_mode) or (current.st_dev, current.st_ino) != identity:
                        return False
                raw, identity = _read_file(self.dfd, MARKER, MAX_MARKER)
                if raw != self.raw or identity != self.marker_identity:
                    return False
                path_st = os.stat(MARKER, dir_fd=self.dfd, follow_symlinks=False)
                if (path_st.st_dev, path_st.st_ino) != self.marker_identity:
                    return False
                os.unlink(MARKER, dir_fd=self.dfd)
                os.fsync(self.dfd)
                return not _lexists(self.dfd, MARKER)
            finally:
                for fd in reversed(opened): os.close(fd)
        except Exception:
            return False

    def close(self):
        if self.dfd is not None:
            os.close(self.dfd)
            self.dfd = None

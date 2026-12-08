"""Nonblocking host locks used while one history segment is running."""
import errno
import fcntl
import os
import stat

PATHS = ('/var/lock/dfcy-production-deploy.lock',
         '/opt/saas-collab/production/.paired-daily-v1/controller.lock')


class LockBusy(RuntimeError):
    def __init__(self, which):
        self.which = which
        super().__init__(which)


def _owned_identities(pid):
    with open('/proc/locks', 'rb', buffering=0) as stream:
        raw = stream.read(4*1024*1024+1)
    if len(raw) > 4*1024*1024:
        raise ValueError('lock_inventory_bound')
    seen = set()
    for line in raw.decode('ascii', errors='strict').splitlines():
        fields = line.split()
        if len(fields) < 6 or fields[1:4] != ['FLOCK','ADVISORY','WRITE'] or fields[4] != str(pid):
            continue
        try:
            major, minor, inode = fields[5].split(':')
            seen.add((int(major,16),int(minor,16),int(inode)))
        except ValueError:
            continue
    return seen


def owns_flock(fd):
    """Observe current process ownership without changing the lock state."""
    try:
        info = os.fstat(fd)
        return (stat.S_ISREG(info.st_mode) and info.st_nlink == 1
                and (os.major(info.st_dev),os.minor(info.st_dev),info.st_ino)
                in _owned_identities(os.getpid()))
    except (OSError,ValueError,UnicodeError):
        return False


class SegmentLocks:
    def __init__(self, paths=PATHS):
        if len(paths) != 2 or paths[0] == paths[1]:
            raise ValueError('two_distinct_locks_required')
        self._paths = tuple(os.fspath(p) for p in paths)
        self._fds = ()
        self._pid = None
        self._active = False

    @property
    def paths(self):
        return self._paths

    @property
    def fds(self):
        return self._fds

    def __enter__(self):
        if self._active or self._fds:
            raise RuntimeError('locks_already_entered')
        self._pid = os.getpid()
        acquired = []
        try:
            for which, path in zip(('deployment', 'backup'), self._paths):
                fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
                acquired.append(fd)
                if not stat.S_ISREG(os.fstat(fd).st_mode):
                    raise RuntimeError('lock_not_regular_file')
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except OSError as exc:
                    if exc.errno in (errno.EACCES, errno.EAGAIN):
                        raise LockBusy(which) from exc
                    raise
            self._fds = tuple(acquired)
            self._active = True
            if not self.held():
                raise RuntimeError('lock_path_changed')
            return self
        except BaseException:
            for fd in reversed(acquired):
                try:
                    os.close(fd)
                except OSError:
                    pass
            self._fds = ()
            self._pid = None
            self._active = False
            raise

    def held(self):
        if not self._active or self._pid != os.getpid() or len(self._fds) != 2:
            return False
        try:
            expected = set()
            for path, fd in zip(self._paths, self._fds):
                pinned = os.fstat(fd)
                current = os.stat(path, follow_symlinks=False)
                if (not stat.S_ISREG(pinned.st_mode) or not stat.S_ISREG(current.st_mode)
                        or (pinned.st_dev, pinned.st_ino) != (current.st_dev, current.st_ino)):
                    return False
                expected.add((os.major(pinned.st_dev), os.minor(pinned.st_dev), pinned.st_ino))
            # Linux reports each live flock owner in /proc/locks. Do not probe by
            # reacquiring: a guard must never change lock state.
            return expected <= _owned_identities(self._pid)
        except (OSError,ValueError,UnicodeError):
            return False

    def close(self):
        fds, self._fds = self._fds, ()
        self._active = False
        self._pid = None
        for fd in reversed(fds):
            try:
                os.close(fd)
            except OSError:
                pass

    def __exit__(self, *exc):
        self.close()

"""Existing deployment locks, held in fixed order for a host operation's lifetime."""
import fcntl
import os
import stat

PATHS = ('/var/lock/dfcy-production-deploy.lock',
         '/opt/saas-collab/production/.paired-daily-v1/controller.lock')


class HostLocks:
    def __init__(self, paths=PATHS):
        if len(paths) != 2 or paths[0] == paths[1]:
            raise ValueError('two_distinct_locks_required')
        self.paths = tuple(paths)
        self.fds = []
        self.pid = None

    def __enter__(self):
        if self.fds:
            raise RuntimeError('locks_already_entered')
        self.pid = os.getpid()
        try:
            for path in self.paths:
                fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
                self.fds.append(fd)
                if not stat.S_ISREG(os.fstat(fd).st_mode):
                    raise RuntimeError('lock_not_regular_file')
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if not self.held():
                raise RuntimeError('lock_path_changed')
            return self
        except BaseException:
            self.close()
            raise

    def held(self):
        if self.pid != os.getpid() or len(self.fds) != 2:
            return False
        try:
            for path, fd in zip(self.paths, self.fds):
                current = os.stat(path, follow_symlinks=False)
                pinned = os.fstat(fd)
                if (not stat.S_ISREG(current.st_mode)
                        or (current.st_dev,current.st_ino) != (pinned.st_dev,pinned.st_ino)):
                    return False
            return True
        except OSError:
            return False

    def close(self):
        for fd in reversed(self.fds):
            try:
                os.close(fd)
            except OSError:
                pass
        self.fds = []
        self.pid = None

    def __exit__(self, *exc):
        self.close()

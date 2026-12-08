"""Read-only, hash-pinned local inputs for history backup admission."""
import hashlib
import json
import os
import re
import stat


FILES = {
    'pair_raw': 'data/pair.json',
    'success_raw': 'data/success.json',
    'dump_checkpoint': 'data/dump-complete.json',
    'typed_result': 'data/typed-accounting-proof.json',
    'completion_proof': 'data/completion-proof.json',
}
MAX_BYTES = 4 * 1024 * 1024


def _strict_document(raw):
    def pairs(items):
        out = {}
        for key, value in items:
            if key in out:
                raise ValueError('duplicate_json_key')
            out[key] = value
        return out
    value = json.loads(raw.decode('utf-8'), object_pairs_hook=pairs,
                       parse_constant=lambda _: (_ for _ in ()).throw(ValueError('nonfinite_json')))
    if type(value) is not dict:
        raise ValueError('local_document_invalid')
    return value


def _open_dir_chain(path):
    """Open an absolute directory path component-wise, refusing symlink ancestors."""
    path = os.fspath(path)
    if not os.path.isabs(path):
        raise ValueError('runs_root_invalid')
    path = os.path.abspath(path)
    fd = os.open(os.path.sep, os.O_RDONLY | os.O_DIRECTORY)
    try:
        for part in path.split(os.path.sep):
            if not part:
                continue
            nxt = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = nxt
        return fd
    except BaseException:
        os.close(fd)
        raise


class LocalBackupSupplier:
    """Read five exact files for one caller-selected run and pinned SHA256 map."""
    def __init__(self, run_id, expected_sha256, *, guard, runs_root='/opt/saas-collab/production/.paired-daily-v1/runs'):
        if not isinstance(run_id, str) or not re.fullmatch(r'(?=.{8,60}\Z)[a-z0-9]+(?:-[a-z0-9]+)*', run_id):
            raise ValueError('local_binding_invalid')
        if type(expected_sha256) is not dict or set(expected_sha256) != set(FILES):
            raise ValueError('local_hash_map_invalid')
        if any(type(v) is not str or not re.fullmatch(r'[0-9a-f]{64}', v) for v in expected_sha256.values()):
            raise ValueError('local_hash_map_invalid')
        if not callable(guard):
            raise ValueError('local_guard_required')
        if not os.path.isabs(os.fspath(runs_root)):
            raise ValueError('runs_root_invalid')
        self.run_id = run_id
        self.hashes = dict(expected_sha256)
        self.guard = guard
        self.root = os.path.join(os.fspath(runs_root), run_id)

    def _held(self):
        if self.guard() is not True:
            raise ValueError('local_guard_lost')

    def _read(self, rootfd, relative):
        parentfd = os.dup(rootfd)
        try:
            for part in relative.split('/')[:-1]:
                nfd = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parentfd)
                os.close(parentfd)
                parentfd = nfd
            self._held()
            fd = os.open(relative.split('/')[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parentfd)
            try:
                before = os.fstat(fd)
                if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1 or before.st_size > MAX_BYTES:
                    raise ValueError('local_file_invalid')
                chunks = []
                remaining = MAX_BYTES + 1
                while remaining:
                    part = os.read(fd, min(65536, remaining))
                    if not part:
                        break
                    chunks.append(part)
                    remaining -= len(part)
                raw = b''.join(chunks)
                after = os.fstat(fd)
                if (len(raw) > MAX_BYTES or (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns) !=
                        (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns) or len(raw) != after.st_size):
                    raise ValueError('local_file_changed')
            finally:
                os.close(fd)
            self._held()
            return raw
        finally:
            os.close(parentfd)

    def __call__(self):
        self._held()
        rootfd = _open_dir_chain(self.root)
        try:
            raw = {}
            for key, path in FILES.items():
                raw[key] = self._read(rootfd, path)
                if hashlib.sha256(raw[key]).hexdigest() != self.hashes[key]:
                    raise ValueError('local_pinned_hash_mismatch')
            # Reread every pinned file after the set is collected to reject replacement or mutation.
            for key, path in FILES.items():
                if self._read(rootfd, path) != raw[key]:
                    raise ValueError('local_file_changed')
            self._held()
        finally:
            os.close(rootfd)
        return {'pair_raw': raw['pair_raw'], 'success_raw': raw['success_raw'],
                'dump_checkpoint': raw['dump_checkpoint'],
                'typed_result': _strict_document(raw['typed_result']),
                'completion_proof': _strict_document(raw['completion_proof'])}

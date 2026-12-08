"""Read-only local receipt and exact-object HEAD suppliers for simplified SQL backup admission."""
import base64
import copy
import hashlib
import json
import os
import re
import stat
import subprocess
import time
from datetime import datetime, timezone

from history_backup_local_provider import _open_dir_chain, _strict_document
from simple_history_backup_admission import SimpleSQLBackupAdmission


RUN_RE = re.compile(r'[0-9]{8}t[0-9]{6}z-[0-9a-f]{16}\Z')
HEX_RE = re.compile(r'[0-9a-f]{64}\Z')
FACTORY_PATH = '/opt/saas-collab/production/operations/simple-sql-backup-v1/existing_oss.py'
FACTORY_SHA256 = '64014d51f46b2f8d697f319d8c9a22218d91694d705eedf538268010f4c058a6'
MAX_LOCAL = 16 * 1024


def _strict_json(raw):
    return _strict_document(raw)


def _read_file(rootfd, name, expected_hash):
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=rootfd)
    try:
        before = os.fstat(fd)
        if (not stat.S_ISREG(before.st_mode) or before.st_uid != 0 or before.st_nlink != 1
                or before.st_mode & 0o022 or before.st_size > MAX_LOCAL):
            raise ValueError('local_file_invalid')
        chunks = []
        while True:
            part = os.read(fd, MAX_LOCAL + 1 - sum(map(len, chunks)))
            if not part:
                break
            chunks.append(part)
            if sum(map(len, chunks)) > MAX_LOCAL:
                raise ValueError('local_file_invalid')
        raw = b''.join(chunks)
        after = os.fstat(fd)
        path_stat = os.stat(name, dir_fd=rootfd, follow_symlinks=False)
        sig = lambda s: (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns)
        if sig(before) != sig(after) or sig(after) != sig(path_stat) or len(raw) != after.st_size:
            raise ValueError('local_file_changed')
        if hashlib.sha256(raw).hexdigest() != expected_hash:
            raise ValueError('local_pinned_hash_mismatch')
        return raw
    finally:
        os.close(fd)


class _LocalSupplier:
    def __init__(self, run_id, hashes, guard):
        self.run_id, self.hashes, self.guard = run_id, hashes, guard
        self.path = '/opt/saas-collab/production/.simple-sql-backup/runs/' + run_id

    def __call__(self):
        if self.guard() is not True:
            raise ValueError('admission_lock_or_window_lost')
        rootfd = _open_dir_chain(self.path)
        try:
            data = {}
            for name in ('success.json', 'source-result.json', 'cleanup.json'):
                data[name] = _read_file(rootfd, name, self.hashes[name])
            # Reject replacement after collection; pins cover exact raw bytes.
            for name in data:
                if _read_file(rootfd, name, self.hashes[name]) != data[name]:
                    raise ValueError('local_file_changed')
        finally:
            os.close(rootfd)
        if self.guard() is not True:
            raise ValueError('admission_lock_or_window_lost')
        return {'success_raw': data['success.json'],
                'source_result': _strict_json(data['source-result.json']),
                'cleanup': _strict_json(data['cleanup.json'])}


def _identity(cid):
    p = subprocess.run(['docker', 'inspect', '--format', '{{.Id}} {{.Image}} {{.State.StartedAt}} {{.State.Pid}} {{.RestartCount}}', cid],
                       stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                       text=True, timeout=8, check=True)
    parts = p.stdout.strip().split()
    if len(parts) != 5:
        raise ValueError('backend_identity_unavailable')
    return {'cid': parts[0], 'image': parts[1], 'started': parts[2],
            'pid': int(parts[3]), 'restarts': int(parts[4])}


_CHILD = r'''import base64,json,sys,signal
from datetime import datetime,timezone
signal.alarm(30)
import alibabacloud_oss_v2 as oss
data=json.load(sys.stdin)
scope={}
exec(compile(base64.b64decode(data['factory']),'<verified-existing_oss.py>','exec'),scope)
store=scope['pinned_factory']()(**scope['CFG'],bucket=scope['BUCKET'])
client,http=store.storage._client()
try:
 h=client.head_object(oss.HeadObjectRequest(bucket=data['bucket'],key=data['key']))
 out={'bucket':data['bucket'],'key':data['key'],'status_code':int(h.status_code),'content_length':int(h.content_length),'etag':h.etag,'last_modified':h.last_modified.isoformat()}
 print(json.dumps(out,separators=(',',':')))
finally:
 http.close()
'''


class _HeadSupplier:
    CACHE_SECONDS = 30

    def __init__(self, backend, image, guard, clock=lambda: datetime.now(timezone.utc),
                 monotonic=time.monotonic):
        self.backend, self.image, self.guard = backend, image, guard
        self.clock = clock
        self.monotonic = monotonic
        self._cache = None
        self._pending = None
        self.observed_at = None

    def _matches(self):
        actual = _identity(self.backend['cid'])
        return (actual['cid'] == self.backend['cid'] and actual['image'] == self.image
                and actual['started'] == self.backend['started']
                and actual['pid'] == self.backend['pid']
                and actual['restarts'] == self.backend['restarts'])

    def __call__(self, receipt):
        self.observed_at = None
        self._pending = None
        if self.guard() is not True:
            self._cache = None
            raise ValueError('admission_lock_or_window_lost')
        if not self._matches():
            self._cache = None
            raise ValueError('backend_identity_changed')
        if self.guard() is not True:
            self._cache = None
            raise ValueError('admission_lock_or_window_lost')
        try:
            fd = os.open(FACTORY_PATH, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            try:
                before = os.fstat(fd)
                if not stat.S_ISREG(before.st_mode) or before.st_uid != 0 or before.st_size > MAX_LOCAL:
                    raise ValueError('transport_factory_invalid')
                factory = os.read(fd, MAX_LOCAL + 1)
                after = os.fstat(fd)
                sig = lambda s: (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns)
                if sig(before) != sig(after) or len(factory) != before.st_size or hashlib.sha256(factory).hexdigest() != FACTORY_SHA256:
                    raise ValueError('transport_factory_pin_mismatch')
            finally:
                os.close(fd)
        except Exception:
            self._cache = self._pending = None
            self.observed_at = None
            raise
        request_mono = self.monotonic()
        now = self.clock()
        if now.tzinfo is None or now.utcoffset() is None:
            self._cache = None
            raise ValueError('clock_must_be_aware')
        now = now.astimezone(timezone.utc)
        cache_key = (receipt.get('bucket'), receipt.get('key'),
                     receipt.get('compressed_bytes'), receipt.get('etag'))
        cached = self._cache
        if cached is not None:
            cached_at, cached_mono, old_key, old_result = cached
            age = (now - cached_at).total_seconds()
            elapsed = request_mono - cached_mono
            if (age < 0 or elapsed < 0 or elapsed >= self.CACHE_SECONDS
                    or old_key != cache_key):
                self._cache = None
            else:
                if self.guard() is not True or not self._matches():
                    self._cache = None
                    raise ValueError('backend_identity_changed')
                elapsed_after_guard = self.monotonic() - cached_mono
                wall_after_guard = self.clock()
                if (0 <= elapsed_after_guard < self.CACHE_SECONDS
                        and wall_after_guard.tzinfo is not None
                        and wall_after_guard.utcoffset() is not None
                        and wall_after_guard.astimezone(timezone.utc) >= cached_at):
                    self.observed_at = cached_at
                    self._pending = (cached_at, cached_mono, cache_key, copy.deepcopy(old_result))
                    return copy.deepcopy(old_result)
                self._cache = None
        payload = {'factory': base64.b64encode(factory).decode('ascii'),
                   'bucket': receipt['bucket'], 'key': receipt['key']}
        if self.guard() is not True:
            raise ValueError('admission_lock_or_window_lost')
        # The conservative TTL starts before the actual request, not after
        # potentially slow postflight identity/guard checks.
        request_started = self.monotonic()
        try:
            p = subprocess.run(['docker', 'exec', '-i', '--user', '0:0', self.backend['cid'],
                                'python', '-I', '-B', '-c', _CHILD],
                               input=json.dumps(payload, separators=(',', ':')), text=True,
                               stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                               timeout=45, check=True)
            observed = self.clock()
            result = _strict_json(p.stdout.encode('utf-8'))
        except Exception:
            raise ValueError('object_head_failed') from None
        if self.guard() is not True or not self._matches():
            self._cache = None
            raise ValueError('backend_identity_changed')
        if observed.tzinfo is None or observed.utcoffset() is None:
            self._cache = None
            raise ValueError('clock_must_be_aware')
        observed = observed.astimezone(timezone.utc)
        self._pending = (observed, request_started, cache_key, copy.deepcopy(result))
        self.observed_at = observed
        return result

    def mark_validated(self):
        if self._pending is not None:
            self._cache = self._pending
            self._pending = None


def build_simple_admission(manifest, *, guard, clock=lambda: datetime.now(timezone.utc)):
    if not callable(guard) or not callable(clock):
        raise ValueError('guard_and_clock_required')
    if guard() is not True:
        raise ValueError('admission_lock_or_window_lost')
    manifest = copy.deepcopy(manifest)
    fields = {'format', 'run_id', 'application_image', 'backend', 'local_sha256', 'code_sha256'}
    if type(manifest) is not dict or set(manifest) != fields or manifest.get('format') != 'simple-history-backup-admission.v1':
        raise ValueError('manifest_invalid')
    run = manifest['run_id']
    image = manifest['application_image']
    backend = manifest['backend']
    hashes = manifest['local_sha256']
    code = manifest['code_sha256']
    if type(run) is not str or not RUN_RE.fullmatch(run) or type(image) is not str or not re.fullmatch(r'sha256:[0-9a-f]{64}', image):
        raise ValueError('manifest_identity_invalid')
    if type(backend) is not dict or set(backend) != {'cid', 'started', 'pid', 'restarts'} or type(backend.get('cid')) is not str or not HEX_RE.fullmatch(backend['cid']):
        raise ValueError('backend_manifest_invalid')
    if type(backend.get('started')) is not str or type(backend.get('pid')) is not int or backend['pid'] <= 0 or type(backend.get('restarts')) is not int or backend['restarts'] < 0:
        raise ValueError('backend_manifest_invalid')
    try:
        if datetime.fromisoformat(backend['started'].replace('Z', '+00:00')).tzinfo is None:
            raise ValueError()
    except ValueError:
        raise ValueError('backend_manifest_invalid') from None
    if type(hashes) is not dict or set(hashes) != {'success.json', 'source-result.json', 'cleanup.json'} or any(type(v) is not str or not HEX_RE.fullmatch(v) for v in hashes.values()):
        raise ValueError('local_hash_map_invalid')
    if type(code) is not dict or set(code) != {'simple_history_backup_runtime.py', 'simple_history_backup_admission.py'} or any(type(v) is not str or not HEX_RE.fullmatch(v) for v in code.values()):
        raise ValueError('code_hash_map_invalid')
    for name, path in code.items():
        with open(os.path.join(os.path.dirname(__file__), name), 'rb') as f:
            if hashlib.sha256(f.read()).hexdigest() != path:
                raise ValueError('code_hash_mismatch')
    actual = _identity(backend['cid'])
    if (actual['cid'] != backend['cid'] or actual['image'] != image or
            actual['started'] != backend['started'] or actual['pid'] != backend['pid'] or
            actual['restarts'] != backend['restarts']):
        raise ValueError('backend_identity_changed')
    if guard() is not True:
        raise ValueError('admission_lock_or_window_lost')
    return SimpleSQLBackupAdmission(image,
        local_supplier=_LocalSupplier(run, hashes, guard),
        head_supplier=_HeadSupplier(backend, image, guard, clock), guard=guard, clock=clock)

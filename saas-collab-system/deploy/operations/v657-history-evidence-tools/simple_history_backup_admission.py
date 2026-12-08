"""Metadata-only admission for the simplified SQL backup receipt.

This does not prove a database hash, full object readback, restore, or pairing.
Suppliers perform the actual local reads and object HEAD; callers persist anchors.
"""
import copy
import hashlib
import json
import re
from datetime import datetime, timedelta, timezone


BUCKET = 'dfcy-saas-backup-prod-usw1'
PREFIX = 'raw-backups/database-snapshots/paired-daily/'
MAX_SUCCESS_BYTES = 16 * 1024
MAX_COMPRESSED_BYTES = 9999 * 8 * 1024 * 1024
RUN_RE = re.compile(r'[0-9]{8}t[0-9]{6}z-[0-9a-f]{16}\Z')


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'),
                      ensure_ascii=False, allow_nan=False).encode()


def _time(value, field):
    if type(value) is not str:
        raise ValueError(field + '_invalid')
    try:
        parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
    except ValueError as error:
        raise ValueError(field + '_invalid') from error
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError(field + '_must_be_aware')
    return parsed.astimezone(timezone.utc)


class SimpleSQLBackupAdmission:
    def __init__(self, current_image, *, local_supplier, head_supplier,
                 guard, clock=lambda: datetime.now(timezone.utc)):
        if (type(current_image) is not str or not re.fullmatch(r'sha256:[0-9a-f]{64}', current_image)
                or not all(callable(x) for x in
                                         (local_supplier, head_supplier, guard, clock))):
            raise ValueError('actual_read_providers_and_guard_required')
        self.image = current_image
        self.local = local_supplier
        self.head = head_supplier
        self.guard = guard
        self.clock = clock

    def _held(self):
        if self.guard() is not True:
            raise ValueError('admission_lock_or_window_lost')

    def admit(self, previous_anchor=None):
        self._held()
        local = self.local()
        self._held()
        if type(local) is not dict or set(local) != {'success_raw', 'source_result', 'cleanup'}:
            raise ValueError('actual_simple_backup_inputs_required')
        raw = local['success_raw']
        if type(raw) is not bytes or not raw or len(raw) > MAX_SUCCESS_BYTES:
            raise ValueError('success_receipt_size_invalid')
        try:
            receipt = json.loads(raw)
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise ValueError('success_receipt_invalid') from error
        expected = {'format', 'run_id', 'started_at', 'completed_at', 'bucket', 'key',
                    'compressed_bytes', 'etag', 'export_exit_code',
                    'remote_size_confirmed', 'restore_verified',
                    'full_readback_performed', 'raw_backup'}
        if type(receipt) is not dict or set(receipt) != expected:
            raise ValueError('success_receipt_schema_invalid')
        run = receipt['run_id']
        if receipt['format'] != 'simple-sql-backup.v1' or type(run) is not str or not RUN_RE.fullmatch(run):
            raise ValueError('success_receipt_identity_invalid')
        key = PREFIX + run + '/database.sql.gz'
        size = receipt['compressed_bytes']
        if (receipt['bucket'] != BUCKET or receipt['key'] != key or
                type(size) is not int or not 0 < size <= MAX_COMPRESSED_BYTES or
                type(receipt['export_exit_code']) is not int or
                receipt['export_exit_code'] != 0 or
                receipt['remote_size_confirmed'] is not True or
                receipt['restore_verified'] is not False or
                receipt['full_readback_performed'] is not False or
                receipt['raw_backup'] != 'independent-native-hbr-plan' or
                type(receipt['etag']) is not str or not receipt['etag']):
            raise ValueError('success_receipt_claim_invalid')
        started = _time(receipt['started_at'], 'started_at')
        completed = _time(receipt['completed_at'], 'completed_at')
        now = self.clock()
        if now.tzinfo is None or now.utcoffset() is None:
            raise ValueError('clock_must_be_aware')
        now = now.astimezone(timezone.utc)
        if started > completed or completed > now:
            raise ValueError('success_receipt_time_invalid')

        for name in ('source_result', 'cleanup'):
            record = local[name]
            if type(record) is not dict or record.get('run_id') != run:
                raise ValueError(name + '_identity_invalid')
        source = local['source_result']
        if (type(source.get('exit_code')) is not int or
                source['exit_code'] != 0 or source.get('oom_killed') is not False):
            raise ValueError('source_result_invalid')
        cleanup = local['cleanup']
        if cleanup.get('containers_removed') is not True or cleanup.get('credential_temp_removed') is not True:
            raise ValueError('cleanup_incomplete')

        self._held()
        head = self.head(copy.deepcopy(receipt))
        head_checked_at = getattr(self.head, 'observed_at', None)
        self._held()
        now = self.clock()
        if now.tzinfo is None or now.utcoffset() is None:
            raise ValueError('clock_must_be_aware')
        now = now.astimezone(timezone.utc)
        if completed > now:
            raise ValueError('success_receipt_time_invalid')
        head_fields = {'bucket', 'key', 'status_code', 'content_length', 'etag', 'last_modified'}
        if type(head) is not dict or set(head) != head_fields:
            raise ValueError('actual_head_metadata_required')
        modified = _time(head['last_modified'], 'last_modified')
        if (head['status_code'] != 200 or head['bucket'] != BUCKET or head['key'] != key or
                type(head['content_length']) is not int or head['content_length'] != size or
                head['etag'] != receipt['etag'] or modified > now + timedelta(seconds=60) or
                modified + timedelta(days=3) < now + timedelta(minutes=30)):
            raise ValueError('head_metadata_invalid_or_expiring')

        anchor = {
            'format': 'simple-sql-prior-backup-anchor.v1',
            'success_raw_sha256': hashlib.sha256(raw).hexdigest(),
            'run_id': run, 'bucket': BUCKET, 'key': key,
            'compressed_bytes': size, 'etag': receipt['etag'],
            'consumer_image': self.image,
        }
        if previous_anchor is not None and canonical(previous_anchor) != canonical(anchor):
            raise ValueError('prior_backup_identity_changed')
        proof = {
            'format': 'simple-sql-backup-metadata-proof.v1',
            'metadata_only': True, 'export_exit_code': 0,
            'upload_complete_claimed': True, 'head_size_confirmed': True,
            'restore_verified': False, 'full_readback_performed': False,
            'raw_database_sha256': None, 'reference_scan_performed': False,
            'head_checked_at': (head_checked_at.astimezone(timezone.utc).isoformat()
                                if isinstance(head_checked_at, datetime) and
                                head_checked_at.tzinfo is not None and
                                head_checked_at.utcoffset() is not None
                                else now.isoformat()),
            'object_last_modified': modified.isoformat(),
            'run_id': run, 'bucket': BUCKET, 'key': key,
            'compressed_bytes': size, 'etag': receipt['etag'],
            'consumer_image': self.image,
        }
        self._held()
        mark_validated = getattr(self.head, 'mark_validated', None)
        if callable(mark_validated):
            mark_validated()
        return {'anchor': anchor, 'proof': proof,
                'requires_durable_anchor_before_mutation': True}

"""Choose a completed daily SQL receipt for a new immutable job only.

This reads small local receipts. The existing provider must still perform its
exact-object HEAD and freshness checks before any mutation is admitted.
"""
import hashlib,re
from pathlib import Path
from owned_source_inputs import read_private
from owned_worker_contract import validate_spec
from history_backup_local_provider import _strict_document
ROOT=Path('/opt/saas-collab/production/.simple-sql-backup')
CODE_FILES=('simple_history_backup_runtime.py','simple_history_backup_admission.py')

def latest_backup_manifest(owned_spec,code_sha256,guard):
    validate_spec(owned_spec)
    if not callable(guard)or guard()is not True:raise ValueError('BACKUP_SELECTION_GUARD_REQUIRED')
    raw=read_private(ROOT/'latest.json',16384);latest=_strict_document(raw)
    if type(latest)is not dict:raise ValueError('LATEST_BACKUP_METADATA_SHAPE')
    run=latest.get('run_id')
    if latest.get('status')!='success'or type(run)is not str or re.fullmatch('[0-9]{8}t[0-9]{6}z-[0-9a-f]{16}',run)is None:raise ValueError('LATEST_DAILY_BACKUP_NOT_SUCCESSFUL')
    path=ROOT/'runs'/run;data={n:read_private(path/n,16384)for n in ('success.json','source-result.json','cleanup.json')}
    success=_strict_document(data['success.json'])
    if type(success)is not dict or set(latest)!=set(success)|{'status'}or any(latest.get(k)!=v for k,v in success.items())or success.get('run_id')!=run:raise ValueError('LATEST_SUCCESS_RECEIPT_MISMATCH')
    for n in ('source-result.json','cleanup.json'):
        if _strict_document(data[n]).get('run_id')!=run:raise ValueError('BACKUP_RUN_RECEIPT_MISMATCH')
    if guard()is not True or read_private(ROOT/'latest.json',16384)!=raw:raise ValueError('LATEST_BACKUP_CHANGED_DURING_SELECTION')
    mapping={n:code_sha256.get(n)for n in CODE_FILES}
    if any(type(v)is not str or re.fullmatch('[0-9a-f]{64}',v)is None or owned_spec['code_sha256'].get(n)!=v for n,v in mapping.items()):raise ValueError('BACKUP_PROVIDER_CODE_PINS_REQUIRED')
    manifest=dict(format='simple-history-backup-admission.v1',run_id=run,application_image=owned_spec['image'],backend=dict(cid=owned_spec['container_id'],started=owned_spec['generation'][0],pid=owned_spec['generation'][1],restarts=owned_spec['generation'][2]),local_sha256={n:hashlib.sha256(v).hexdigest()for n,v in data.items()},code_sha256=mapping)
    return manifest,manifest['local_sha256']['success.json']

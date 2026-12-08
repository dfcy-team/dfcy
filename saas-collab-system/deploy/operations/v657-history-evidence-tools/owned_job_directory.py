"""Immutable, metadata-only pointers for owned single-job plans."""
import hashlib
import json
import os
import re
import stat
from pathlib import Path

import atomic_metadata
from controller import plan_sha256
from owned_job_plan import lineage
from owned_source_inputs import read_private

ROOT = Path('/opt/saas-collab/production/.replenishment-owned-migration-v1/jobs')
_FILES = ('plan.json', 'template.json', 'sql-admission.json', 'lineage.json', 'authorization.json')
_HEX = re.compile(r'[0-9a-f]{64}\Z')


def _canonical(value):
    return (json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True,
                       separators=(',', ':')) + '\n').encode('utf-8')


def _strict_document(raw):
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError('DUPLICATE_JSON_KEY')
            result[key] = value
        return result
    doc = json.loads(raw.decode('utf-8'), object_pairs_hook=pairs,
                     parse_constant=lambda _: (_ for _ in ()).throw(ValueError('NONFINITE_JSON')))
    if _canonical(doc) != raw:
        raise ValueError('NONCANONICAL_JSON')
    return doc


def _guard(guard):
    if not callable(guard) or guard() is not True:
        raise ValueError('JOB_GUARD_LOST')


def _private_dir(path, parent):
    st = path.lstat()
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.geteuid() or st.st_mode & 0o077:
        raise ValueError('JOB_DIRECTORY_PERMISSIONS')
    if path.resolve(strict=True) != path or path.parent != parent:
        raise ValueError('JOB_DIRECTORY_PATH')


def _read_files(state_root):
    docs, hashes = {}, {}
    for name in _FILES:
        raw = read_private(state_root / name)
        docs[name[:-5]] = _strict_document(raw)
        hashes[name] = hashlib.sha256(raw).hexdigest()
    return docs, hashes


def _load(job_id, guard):
    if type(job_id) is not str or re.fullmatch(r'[0-9a-f]{32}', job_id) is None:
        raise ValueError('JOB_ID_REQUIRED')
    _guard(guard)
    _private_dir(ROOT, ROOT.parent)
    pointer_path = ROOT / ('job-' + job_id + '.json')
    try:
        raw = read_private(pointer_path)
    except FileNotFoundError:
        return None
    pointer = _strict_document(raw)
    if set(pointer) != {'format', 'job_id', 'plan_sha256', 'files_sha256'} or pointer['format'] != 'owned-job-pointer.v1' or pointer['job_id'] != job_id or not isinstance(pointer['files_sha256'], dict) or set(pointer['files_sha256']) != set(_FILES) or not all(type(v) is str and _HEX.fullmatch(v) for v in pointer['files_sha256'].values()) or type(pointer['plan_sha256']) is not str or not _HEX.fullmatch(pointer['plan_sha256']):
        raise ValueError('JOB_POINTER_INVALID')
    state_root = ROOT / pointer['plan_sha256']
    try:
        _private_dir(state_root, ROOT)
        docs, hashes = _read_files(state_root)
    except FileNotFoundError:
        raise ValueError('JOB_POINTER_TARGET_METADATA_MISSING')from None
    if hashes != pointer['files_sha256'] or plan_sha256(docs['plan']) != pointer['plan_sha256']:
        raise ValueError('JOB_POINTER_HASH_MISMATCH')
    if docs['plan']['jobs'][0]['scope']['job_id'] != job_id or docs['lineage'] != lineage(docs['template'], docs['plan']):
        raise ValueError('JOB_LINEAGE_MISMATCH')
    _guard(guard)
    return dict(bundle=docs, pointer=pointer, state_root=state_root)


def load_job(job_id, guard):
    return _load(job_id, guard)


def publish_job(bundle, guard):
    if not isinstance(bundle, dict) or set(bundle) != {'plan', 'template', 'sql-admission', 'lineage', 'authorization'}:
        raise ValueError('JOB_BUNDLE_REQUIRED')
    plan, template = bundle['plan'], bundle['template']
    if len(plan.get('jobs', [])) != 1 or bundle['lineage'] != lineage(template, plan):
        raise ValueError('JOB_PLAN_LINEAGE_REQUIRED')
    job_id = plan['jobs'][0]['scope']['job_id']
    existing = _load(job_id, guard)
    if existing is not None:
        return existing
    psha = plan_sha256(plan)
    docs = dict(bundle)
    raws = {name + '.json': _canonical(docs[name]) for name in ('plan', 'template', 'sql-admission', 'lineage', 'authorization')}
    hashes = {name: hashlib.sha256(raw).hexdigest() for name, raw in raws.items()}
    state_root = ROOT / psha
    _guard(guard)
    try:
        state_root.mkdir(mode=0o700)
    except FileExistsError:
        raise ValueError('JOB_DIRECTORY_RECONCILIATION_REQUIRED')
    _private_dir(state_root, ROOT)
    state_fd = os.open(state_root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        for name in _FILES:
            _guard(guard)
            atomic_metadata.publish_noreplace(state_fd, name, raws[name], guard, max_bytes=1048576)
    finally:
        os.close(state_fd)
    readback, actual_hashes = _read_files(state_root)
    if readback != docs or actual_hashes != hashes:
        raise ValueError('JOB_DIRECTORY_READBACK_MISMATCH')
    _guard(guard)
    pointer = dict(format='owned-job-pointer.v1', job_id=job_id, plan_sha256=psha, files_sha256=hashes)
    root_fd = os.open(ROOT, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        atomic_metadata.publish_noreplace(root_fd, 'job-' + job_id + '.json', _canonical(pointer), guard)
    finally:
        os.close(root_fd)
    result = _load(job_id, guard)
    if result is None:
        raise ValueError('JOB_POINTER_READBACK_MISSING')
    return result

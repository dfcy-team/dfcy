"""Server entry for retained baselines and one guarded history migration.

The host manifest pins this file and every packaged dependency before imports.
The existing native baseline driver owns the read-only child and its guardian.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import stat
import sys

CODE = Path('/opt/saas-collab/production/operations/replenishment-history-generation2-v1')
ROOT = Path('/opt/saas-collab/production/.replenishment-history-generation2-v1')
LIMIT = 1024 * 1024
MIGRATION_FORMAT = 'replenishment-history-migration-host.v1'
LINEAGE_ACTIVATION = Path('/opt/saas-collab/production/operations/replenishment-generation2-continuation/backend-lineage-transition-20261203-evening-v1')


def private_directory(path):
    if path.resolve(strict=True) != path:
        raise ValueError('SYMLINK_DIRECTORY')
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o077:
        raise ValueError('ROOT_PRIVATE_DIRECTORY_REQUIRED')


def read_raw(path, *, limit=LIMIT):
    private_directory(path.parent)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        before = os.fstat(fd)
        if (not stat.S_ISREG(before.st_mode) or before.st_uid != 0 or
                before.st_nlink != 1 or before.st_mode & 0o077 or
                not 0 < before.st_size <= limit):
            raise ValueError('BOUNDED_PRIVATE_FILE_REQUIRED')
        raw = os.read(fd, limit + 1)
        after = os.fstat(fd)
        named = path.lstat()
        identity = lambda value: (value.st_dev, value.st_ino, value.st_size,
                                  value.st_mtime_ns, value.st_ctime_ns, value.st_nlink)
        if len(raw) != before.st_size or identity(before) != identity(after) or identity(after) != identity(named):
            raise ValueError('INPUT_CHANGED')
        return raw
    finally:
        os.close(fd)


def require_lineage_activation(lineage_pin):
    if lineage_pin is None:return True
    if (LINEAGE_ACTIVATION/'partial.json').exists():raise ValueError('LINEAGE_INSTALL_REQUIRES_RECONCILIATION')
    result=json.loads(read_raw(LINEAGE_ACTIVATION/'result.json'))
    intent=json.loads(read_raw(LINEAGE_ACTIVATION/'intent.json'))
    items=intent.get('items')
    if (result.get('status')!='installed_and_states_archived' or type(items)is not list
        or set(result.get('changed',[]))!={i['target']for i in items}
        or type(intent.get('states'))is not list or len(intent['states'])>3
        or len(result.get('archived_states',[]))!=len(intent['states'])
        or intent.get('context',{}).get('capture_lineage_sha256')!=lineage_pin):
        raise ValueError('LINEAGE_ACTIVATION_NOT_COMPLETE')
    return True


def load_bundle(expected_sha):
    private_directory(ROOT)
    private_directory(CODE)
    if Path(__file__).resolve() != CODE / 'host_entry.py' or (CODE / '__pycache__').exists():
        raise ValueError('REVIEWED_SOURCE_DIRECTORY_REQUIRED')
    raw = read_raw(ROOT / 'host-manifest.json')
    if hashlib.sha256(raw).hexdigest() != expected_sha:
        raise ValueError('HOST_MANIFEST_CHANGED')
    manifest = json.loads(raw)
    baseline_fields = {'format', 'baseline_manifest_sha256', 'code_sha256'}
    migration_fields = baseline_fields | {'plan_sha256', 'sql_admission_sha256',
                                           'authorization_sha256', 'role_bindings'}
    if type(manifest)is not dict:raise ValueError('HOST_MANIFEST_FORMAT')
    lineage_pin=manifest.get('capture_lineage_sha256')
    fields=set(manifest)-{'capture_lineage_sha256'}
    if fields not in (baseline_fields,migration_fields):raise ValueError('HOST_MANIFEST_FORMAT')
    if 'capture_lineage_sha256'in manifest and(type(lineage_pin)is not str or not re.fullmatch('[0-9a-f]{64}',lineage_pin)):raise ValueError('LINEAGE_PIN_REQUIRED')
    action='capture-baseline'if fields==baseline_fields else'migrate-once'
    expected_format=('replenishment-history-baseline-host.v1'if action=='capture-baseline'else MIGRATION_FORMAT)
    if lineage_pin is not None:expected_format=expected_format.replace('.v1','.v2')
    if manifest['format']!=expected_format:raise ValueError('HOST_MANIFEST_FORMAT')
    require_lineage_activation(lineage_pin)
    mapping = manifest['code_sha256']
    if (type(mapping) is not dict or not 1 <= len(mapping) <= 64 or
            not {'host_entry.py', 'baseline_driver.py', 'engine_client.py',
                 'history_segment_locks.py'} <= set(mapping) or
            set(mapping) != {path.name for path in CODE.glob('*.py')}):
        raise ValueError('EXACT_PACKAGE_CODE_MAP_REQUIRED')
    for name, sha in mapping.items():
        if not re.fullmatch(r'[a-z][a-z0-9_]*\.py', name) or not re.fullmatch('[0-9a-f]{64}', sha):
            raise ValueError('CODE_MAP_FIELD')
        if hashlib.sha256(read_raw(CODE / name, limit=65536)).hexdigest() != sha:
            raise ValueError('PACKAGE_SOURCE_CHANGED')
    if not re.fullmatch('[0-9a-f]{64}', manifest['baseline_manifest_sha256']):
        raise ValueError('BASELINE_MANIFEST_PIN_REQUIRED')
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(CODE))
    manifest['_action'] = action
    return manifest


def resources():
    values = dict(line.split(':', 1) for line in Path('/proc/meminfo').read_text().splitlines())
    available = int(values['MemAvailable'].split()[0]) * 1024
    free = shutil.disk_usage('/').free
    if available < 512 * 1024 ** 2 or free < 20 * 1024 ** 3:
        return False
    return True


def database_capacity_ready(backend_id):
    """One read-only probe before a native segment; writers recheck each batch."""
    import base64
    import subprocess
    from child_runtime import CAPACITY_PROBE_SOURCE
    source=base64.b64encode(CAPACITY_PROBE_SOURCE.encode()).decode()
    program=('import base64,json,os,signal,sys\n'
        'signal.alarm(12);sys.path.insert(0,"/app");os.environ.setdefault("DJANGO_SETTINGS_MODULE","cloud_prod_settings")\n'
        'import django;django.setup()\nfrom django.db import connection\n'
        'scope={};exec(compile(base64.b64decode('+repr(source)+'),"<pinned-capacity-policy>","exec"),scope)\n'
        'try:print(json.dumps({"capacity_ready":scope["capacity_available"](connection)}))\n'
        'finally:connection.close()\n')
    try:
        p=subprocess.run(['docker','exec',backend_id,'python','-I','-B','-c',program],
            capture_output=True,text=True,timeout=18)
        return p.returncode==0 and json.loads(p.stdout)=={'capacity_ready':True}
    except Exception:
        return False


def capture_one(manifest):
    # Imports occur only after all actual package sources have matched the pin.
    from baseline_driver import load_inputs, execute_one
    from database_guard import baseline_prepare_window
    from engine_client import EngineClient
    from history_segment_locks import SegmentLocks, LockBusy

    input_root = ROOT / 'baseline-input'
    capture, inventory, sources = load_inputs(input_root, manifest['baseline_manifest_sha256'],lineage_sha256=manifest.get('capture_lineage_sha256'))
    if any(manifest['code_sha256'].get(name) != sha
           for name, sha in capture['code_sha256'].items()):
        raise ValueError('BASELINE_CHILD_AND_HOST_SOURCE_MISMATCH')
    if not baseline_prepare_window() or not resources():
        return {'status': 'waiting_for_window_or_resources', 'exec_started': False,
                'migration_started': False}
    locks = SegmentLocks()
    try:
        locks.__enter__()
    except LockBusy:
        return {'status': 'waiting_for_existing_locks', 'exec_started': False,
                'migration_started': False}
    try:
        if not resources():
            return {'status': 'waiting_for_resources', 'exec_started': False,
                    'migration_started': False}
        return execute_one(input_root, capture, inventory, sources, locks,
                           EngineClient(), nonce=secrets.token_hex(32),
                           qualifier_only=False,lineage_sha256=manifest.get('capture_lineage_sha256'))
    finally:
        # Started unknown native outcomes retain their guardian's duplicate OFDs.
        locks.close()


def _migration_json(name, expected_sha):
    raw = read_raw(ROOT / name)
    if hashlib.sha256(raw).hexdigest() != expected_sha:
        raise ValueError('MIGRATION_INPUT_PIN_MISMATCH')
    value = json.loads(raw)
    if type(value) is not dict or json.dumps(value, sort_keys=True, separators=(',', ':'),
                                             ensure_ascii=False, allow_nan=False).encode() != raw:
        raise ValueError('MIGRATION_INPUT_NOT_CANONICAL')
    return value


def migrate_once(manifest):
    """Construct the real provider, source proof chain and native migration callbacks."""
    import copy
    import subprocess
    from baseline_driver import load_inputs, verify_live
    from baseline_store import BaselineStore
    from controller import plan_sha256, validate_plan
    from database_guard import admission_window, night_window
    from engine_client import EngineClient
    from history_segment_locks import SegmentLocks, LockBusy
    from materials import digest, make_plan
    from simple_admission import ReplenishmentSimpleAdmission
    from simple_history_backup_runtime import build_simple_admission
    from target_verifier import TargetVerifier, REGISTRY as TARGET_REGISTRY
    from native_session import NativeSession
    from audit_segment import Segment
    from state_store import StateStore
    from host_runtime import HostRuntime
    from role_binding_v2 import ROLES, validate_manifest, validate_runtime

    plan = _migration_json('plan.json', manifest['plan_sha256'])
    sql = _migration_json('sql-admission.json', manifest['sql_admission_sha256'])
    authorization = _migration_json('authorization.json', manifest['authorization_sha256'])
    validate_plan(plan)
    psha = plan_sha256(plan)
    if (authorization != {'format': 'replenishment-history-authorization.v1',
                          'status': 'approved', 'plan_sha256': psha} or
            plan['code_sha256'] != manifest['code_sha256'] or
            sql.get('local_sha256', {}).get('success.json') != plan['backup_success_sha256']):
        raise ValueError('MIGRATION_PLAN_OR_AUTHORIZATION_BINDING')
    role_manifest = manifest['role_bindings']
    validate_manifest(role_manifest)
    if not resources() or not admission_window():
        return {'status': 'waiting_for_window_or_resources', 'migration_started': False}
    locks = SegmentLocks()
    try:
        locks.__enter__()
    except LockBusy:
        return {'status': 'waiting_for_existing_locks', 'migration_started': False}
    store = segment = baseline_store = None
    admission_fd = None
    try:
        engine = EngineClient()
        if not locks.held() or not resources() or not admission_window():
            return {'status': 'waiting_for_guard', 'migration_started': False}
        capture, inventory, baseline_sources = load_inputs(
            ROOT / 'baseline-input', manifest['baseline_manifest_sha256'],lineage_sha256=manifest.get('capture_lineage_sha256'))
        if any(manifest['code_sha256'].get(n) != h for n, h in capture['code_sha256'].items()):
            raise ValueError('BASELINE_AND_HOST_CODE_MAP_MISMATCH')
        def control_guard():
            try:
                if not (locks.held() is True and resources() and night_window()):
                    return False
                live = engine.inspect_container(capture['backend']['id'])
                return (live['Id'] == capture['backend']['id'] and
                        live['Image'] == capture['backend']['image'] and
                        live['State']['Running'] is True and
                        live['State'].get('Health', {}).get('Status') == 'healthy' and
                        [live['State']['StartedAt'], live['State']['Pid'], live['RestartCount']]
                        == capture['backend']['generation'])
            except Exception:
                return False
        baseline_path = ROOT / 'baseline-input' / 'results' / 'source-baselines.json'
        def baseline_guard(_plan=None):
            try:
                from controller import plan_sha256 as actual_plan_sha
                return (control_guard() and
                        actual_plan_sha(plan if _plan is None else _plan) == psha and
                        hashlib.sha256(read_raw(baseline_path)).hexdigest() == plan['baseline_sha256'] and
                        baseline_store is not None and baseline_store.pin() is True)
            except (OSError, ValueError, RuntimeError):
                return False
        if not control_guard() or verify_live(capture, engine, probe_code=True) is not True:
            raise ValueError('LIVE_BASELINE_GUARD_FAILED')
        role_snapshots = []
        backend_labels = engine.inspect_container(capture['backend']['id'])['Config'].get('Labels', {})
        project = backend_labels.get('com.docker.compose.project')
        if type(project) is not str or not re.fullmatch(r'[A-Za-z0-9_-]{1,64}', project):
            raise ValueError('PRODUCTION_PROJECT_LABEL_REQUIRED')
        ids = subprocess.check_output(['docker', 'ps', '-q', '--filter',
            'label=com.docker.compose.project=' + project], text=True, timeout=8).splitlines()
        for cid in ids:
            snapshot = json.loads(subprocess.check_output(
                ['docker', 'inspect', cid], text=True, timeout=8))[0]
            labels = snapshot['Config'].get('Labels', {})
            if (labels.get('com.docker.compose.project') == project and
                    labels.get('com.docker.compose.service') in ROLES):
                role_snapshots.append(snapshot)
        validate_runtime(role_manifest, role_snapshots)
        baseline_store = BaselineStore(ROOT / 'baseline-input' / 'results', inventory,
            capture['inventory_sha256'], control_guard, manifest=capture,
            execution_root=capture['registry_root'], allow_cancelled=False,lineage_sha256=manifest.get('capture_lineage_sha256'))
        document = baseline_store.collect()
        document_sha = digest(document)
        if document_sha != plan['baseline_sha256']:
            raise ValueError('RETAINED_BASELINE_DOCUMENT_MISMATCH')
        if hashlib.sha256(read_raw(baseline_path)).hexdigest() != document_sha:
            raise ValueError('FINALIZED_BASELINE_FILE_MISMATCH')
        rebuilt = make_plan(inventory, capture['inventory_sha256'], document, document_sha,
            plan['backup_success_sha256'], manifest['code_sha256'], allow_cancelled=False,execution_backend=capture['backend']if manifest.get('capture_lineage_sha256')else None)
        if rebuilt != plan:
            raise ValueError('IMMUTABLE_PLAN_REBUILD_MISMATCH')
        # No migration execution is admitted until the actual SQL provider returns its pinned success bytes.
        provider = build_simple_admission(sql, guard=control_guard)
        if hashlib.sha256(read_raw(ROOT / 'sql-admission.json')).hexdigest() != manifest['sql_admission_sha256']:
            raise ValueError('SQL_ADMISSION_CHANGED')
        admission_fd = os.open(ROOT, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        admission = ReplenishmentSimpleAdmission(plan, provider, admission_fd, guard=control_guard,
                                                  baseline_guard=baseline_guard)
        # Validate admission before creating mutable migration state; HostRuntime invokes it at each gate.
        admission(plan)
        def authorized(value):
            return value == psha and _migration_json('authorization.json',
                manifest['authorization_sha256']) == authorization
        target_manifest = copy.deepcopy(capture)
        target_manifest['registry_root'] = TARGET_REGISTRY
        from baseline_bootstrap import ORDER
        from target_verifier import GUARDIAN
        target_names = {n + '.py' for n in (*ORDER, *GUARDIAN)}
        target_manifest['code_sha256'] = {n: capture['code_sha256'][n] for n in target_names}
        target_sources = {n: baseline_sources[n] for n in target_names}
        for path in (Path(TARGET_REGISTRY), ROOT / 'migration-sessions'):
            path.mkdir(mode=0o700, exist_ok=True)
            private_directory(path)
        verifier = TargetVerifier(plan, target_manifest, target_sources, locks, engine,
                                  guard=control_guard)
        nonce = secrets.token_hex(32)
        segment = Segment(str(ROOT / ('audit-' + nonce + '.jsonl')), psha, control_guard,
                               max_bytes=64 * 1024 * 1024)
        state_path = ROOT / 'controller-state.json'
        store = StateStore(str(ROOT), plan, control_guard, resume=state_path.exists())
        from child_bootstrap import ORDER as MIGRATION_ORDER
        child_sources = {n + '.py': read_raw(CODE / (n + '.py'), limit=65536) for n in MIGRATION_ORDER}
        guardian_sources = {n: read_raw(CODE / (n + '.py'), limit=65536)
                            for n in ('atomic_metadata','engine_client','exec_guardian','guardian_runtime')}
        runtime = HostRuntime(plan, store, segment,
            lambda n: NativeSession(plan, n, ROOT / 'migration-sessions', locks,
                child_sources, guardian_sources,
                guard=control_guard, engine=engine),
            authorized=authorized, admission=admission, window_open=admission_window,
            control_guard=control_guard, independent_verify=verifier,
            prewrite_verify=verifier if manifest.get('capture_lineage_sha256') else None)
        result = runtime.run()
        verified_rows = sum(item.get('verified_rows', 0) for item in result.get('jobs', {}).values())
        changed_rows = sum(item.get('changed_rows', 0) for item in result.get('jobs', {}).values())
        uncertain = result.get('inflight') is not None or result.get('status') == 'needs_reconciliation'
        return {'status': result.get('status', 'unknown'),
                'migration_started': None if uncertain else verified_rows > 0,
                'verified_rows': verified_rows, 'changed_rows': changed_rows,
                'jobs': len(result.get('jobs', {})),
                'job_states': {k: v.get('status') for k, v in result.get('jobs', {}).items()}}
    finally:
        if store is not None: store.close()
        if segment is not None: segment.close()
        if baseline_store is not None: baseline_store.close()
        if admission_fd is not None: os.close(admission_fd)
        locks.close()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=('capture-baseline', 'migrate-once'))
    parser.add_argument('--manifest-sha256', required=True)
    args = parser.parse_args()
    if os.name != 'posix' or os.geteuid() != 0 or not re.fullmatch('[0-9a-f]{64}', args.manifest_sha256):
        raise ValueError('ROOT_AND_EXACT_MANIFEST_PIN_REQUIRED')
    manifest = load_bundle(args.manifest_sha256)
    if args.action != manifest['_action']:
        raise ValueError('ACTION_MANIFEST_MISMATCH')
    result = capture_one(manifest) if args.action == 'capture-baseline' else migrate_once(manifest)
    print(json.dumps(result, sort_keys=True))


if __name__ == '__main__':
    try:
        main()
    except BaseException as error:
        if isinstance(error, SystemExit):
            raise
        print(json.dumps({'status': 'stopped', 'error_type': type(error).__name__,
                          'automatic_retry': False,
                          'migration_started': None if 'migrate-once' in sys.argv else False}))
        raise SystemExit(1)

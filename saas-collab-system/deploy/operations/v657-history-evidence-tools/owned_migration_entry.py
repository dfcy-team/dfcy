"""One frozen, original-scope job through the existing guarded SQL/OSS runtime.

This is a candidate host entry, not a deployment or a scheduler. No capture,
backup, business restart, reconciliation or table rebuild is performed here.
"""
import argparse
import copy
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
from pathlib import Path


def read(path, limit=1048576):
    path = Path(path)
    if path.resolve(strict=True) != path:
        raise ValueError('ENTRY_PATH_CHANGED')
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        before = os.fstat(fd)
        if not stat.S_ISREG(before.st_mode) or before.st_uid != 0 or before.st_nlink != 1 or before.st_mode & 0o077 or not 0 < before.st_size <= limit:
            raise ValueError('ENTRY_PRIVATE_FILE_REQUIRED')
        raw = os.read(fd, limit + 1)
        after, current = os.fstat(fd), path.stat()
        identity = lambda s: (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns)
        if len(raw) != before.st_size or identity(before) != identity(after) or identity(after) != identity(current):
            raise ValueError('ENTRY_FILE_CHANGED')
        return raw
    finally:
        os.close(fd)


def active_resources():
    memory = dict(x.split(':', 1) for x in Path('/proc/meminfo').read_text().splitlines())
    return int(memory['MemAvailable'].split()[0]) * 1024 >= 512 * 1024**2 and shutil.disk_usage('/').free >= 20 * 1024**3


def scope_authorization(inventory_sha256):
    return dict(format='owned-original-scope-authorization.v1', inventory_sha256=inventory_sha256,
                jobs=104, rows=660343, source_statuses=['completed', 'expired'],
                archived_payload_keys=['source_run_ids', 'sales_archive_issues'],
                business_fields_preserved=True, sales_windows_preserved=True,
                ddl_authorized=False, backup_readback_required=False, restore_verified=False)


def verify_package(root, pin):
    root = Path(root)
    if re.fullmatch('/opt/saas-collab/production/operations/owned-history-worker-v1/[0-9a-f]{32}/migration-v1', str(root)) is None or re.fullmatch('[0-9a-f]{64}', pin) is None:
        raise ValueError('EXACT_MIGRATION_CONTEXT_REQUIRED')
    raw = read(root / 'candidate-manifest.json')
    if hashlib.sha256(raw).hexdigest() != pin:
        raise ValueError('WRITER_MANIFEST_CHANGED')
    manifest = json.loads(raw)
    if manifest.get('format') != 'owned-migration-execution-host.v1' or manifest.get('entrypoint_ready') is not True:
        raise ValueError('WRITER_NOT_READY')
    code = root / 'code'
    info = code.lstat()
    if code.resolve(strict=True) != code or not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o077:
        raise ValueError('PRIVATE_WRITER_CODE_REQUIRED')
    if {p.name for p in code.glob('*.py')} != set(manifest['code_sha256']):
        raise ValueError('EXACT_WRITER_CODE_SET')
    for name, expected in manifest['code_sha256'].items():
        if Path(name).name != name or not name.endswith('.py') or hashlib.sha256(read(code / name, 65536)).hexdigest() != expected:
            raise ValueError('WRITER_CODE_CHANGED')
    compatibility_raw = read(root / 'compatibility.json')
    if hashlib.sha256(compatibility_raw).hexdigest() != manifest['compatibility_raw_sha256']:
        raise ValueError('WRITER_COMPATIBILITY_CHANGED')
    sys.path.insert(0, str(code))
    return manifest, json.loads(compatibility_raw)


def source_terminal(context):
    root = Path(context['root'])
    match = re.fullmatch('/opt/saas-collab/production/operations/owned-history-worker-v1/([0-9a-f]{32})/source-v5', str(root))
    if match is None or context.get('unit') != 'saas-owned-history-source-' + match[1][:8] + '-v5.service' or re.fullmatch('[0-9a-f]{32}', context.get('invocation_id', '')) is None:
        raise ValueError('EXACT_SOURCE_V5_IDENTITY_REQUIRED')
    runner = json.loads(read(root / 'runner-state.json'))
    native = dict(x.split('=', 1) for x in subprocess.check_output(
        ['systemctl', 'show', context['unit'], '-p', 'ActiveState', '-p', 'MainPID', '-p', 'Result', '-p', 'ExecMainStatus', '-p', 'InvocationID'], text=True, timeout=10).splitlines())
    if runner.get('freeze_sha256') != context['freeze_sha256'] or re.fullmatch('[0-9a-f]{64}', runner.get('baseline_sha256', '')) is None or native.get('InvocationID') not in ('', context['invocation_id']):
        raise ValueError('SOURCE_NATIVE_OR_FREEZE_LINEAGE_CHANGED')
    if runner.get('status') != 'complete' or runner.get('total_jobs') != 104 or runner.get('total_rows') != 660343 or native.get('ActiveState') != 'inactive' or native.get('MainPID') != '0' or native.get('Result') != 'success' or native.get('ExecMainStatus') != '0':
        raise ValueError('SOURCE_104_COMPLETE_NATIVE_TERMINAL_REQUIRED')
    return runner


def source_manifest_for_job(manifest,job_id):
    from owned_job_plan import SELECTED_SOURCE
    if re.fullmatch('[0-9a-f]{32}',job_id)is None:raise ValueError('EXACT_JOB_REQUIRED')
    overrides=manifest.get('source_context_overrides',{})
    if type(overrides)is not dict or set(overrides)-{'7fccd7fd7d8d4a4d88a8c4c1ea2e820d'}:
        raise ValueError('UNDECLARED_SOURCE_CONTEXT_OVERRIDE')
    if overrides:
        if manifest.get('source_format')!=SELECTED_SOURCE:raise ValueError('SELECTED_SOURCE_OVERRIDE_ONLY')
        context=overrides['7fccd7fd7d8d4a4d88a8c4c1ea2e820d']
        if (type(context)is not dict or set(context)!={'root','freeze_sha256','job_id'}
                or context.get('job_id')!='7fccd7fd7d8d4a4d88a8c4c1ea2e820d'
                or re.fullmatch('/opt/saas-collab/production/operations/owned-history-worker-v1/[0-9a-f]{32}/source-v6',str(context.get('root')))is None
                or re.fullmatch('[0-9a-f]{64}',str(context.get('freeze_sha256')))is None):raise ValueError('EXACT_V6_SOURCE_OVERRIDE_REQUIRED')
        if job_id in overrides:
            manifest=copy.deepcopy(manifest);manifest['source_context']=copy.deepcopy(context)
    return manifest


def run(root, manifest, expected, job_id):
    from controller import plan_sha256
    from database_guard import admission_window
    from owned_source_entry_v5 import resources as worker_budget_ready
    from engine_client import EngineClient
    from history_segment_locks import SegmentLocks, LockBusy
    from materials import make_plan
    from owned_backup_inputs import latest_backup_manifest
    from owned_capacity_admission import capacity_preflight
    from owned_job_directory import load_job, ROOT as JOBS_ROOT
    from owned_writer_fence import GlobalWriterFence
    from owned_job_plan import INVENTORY_SHA256,SELECTED_SOURCE,SELECTED_TEMPLATE,selected_job_template
    from owned_job_selection import select_job
    from owned_live_program import current_program, still_current
    from owned_migration_runtime import run_owned_job, verification_window, _private
    from owned_target_verifier import REGISTRY as TARGET_REGISTRY
    from owned_source_inputs import load_completed_source
    from owned_worker_contract import validate_inspect
    from simple_history_backup_runtime import build_simple_admission

    if re.fullmatch('[0-9a-f]{32}', job_id) is None:
        raise ValueError('EXACT_JOB_REQUIRED')
    manifest=source_manifest_for_job(manifest,job_id)
    authorization = scope_authorization(INVENTORY_SHA256)
    if manifest.get('scope_authorization') != authorization or manifest['inventory_sha256'] != INVENTORY_SHA256:
        raise ValueError('ORIGINAL_SCOPE_AUTHORIZATION_REQUIRED')
    if not verification_window() or not active_resources():
        return dict(status='waiting_for_window_or_resources', migration_started=False)
    locks = SegmentLocks()
    try:
        locks.__enter__()
    except LockBusy:
        return dict(status='waiting_for_existing_business_or_backup', migration_started=False)
    source = None
    try:
        engine = EngineClient()
        spec = manifest['execution_contract']
        validate_inspect(spec, engine.inspect_container(spec['container_id']))
        guard = lambda: locks.held() is True and admission_window() is True and active_resources() is True
        program = current_program(expected, engine, guard)
        control = lambda: guard() is True and still_current(engine, program) is True
        if Path(manifest['source_context']['root']).parent.name != spec['owner_id']:
            raise ValueError('SOURCE_WORKER_OWNER_CHANGED')
        source_format=manifest.get('source_format')
        if source_format==SELECTED_SOURCE:
            from owned_selected_source import load_selected_source
            declared_job=manifest['source_context'].get('job_id')
            if declared_job is not None and declared_job!=job_id:raise ValueError('EXACT_SELECTED_SOURCE_JOB_REQUIRED')
            source=load_selected_source(manifest['source_context']['root'],manifest['source_context']['freeze_sha256'],job_id,control)
            if source.get('source_format')!=SELECTED_SOURCE:raise ValueError('SELECTED_SOURCE_FORMAT_CHANGED')
        elif source_format is None:
            terminal=source_terminal(manifest['source_context'])
            source=load_completed_source(manifest['source_context']['root'],manifest['source_context']['freeze_sha256'],control)
            if terminal['baseline_sha256']!=source['document_sha256']:raise ValueError('SOURCE_TERMINAL_BASELINE_CHANGED')
        else:raise ValueError('UNKNOWN_SOURCE_FORMAT')
        if source['compatibility'] != expected or job_id not in {j['scope']['job_id'] for j in source['document']['jobs']}:
            raise ValueError('ACTUAL_SOURCE_SCOPE_OR_PROGRAM_CHANGED')
        # Initial worker budget is 384 MiB plus the 512 MiB business reserve.
        if not worker_budget_ready():
            return dict(status='waiting_for_worker_budget', migration_started=False)
        capacity_preflight(spec, engine, control)
        namespace = JOBS_ROOT.parent
        for directory in (namespace, JOBS_ROOT):
            if control() is not True:
                raise ValueError('STATE_DIRECTORY_GUARD_LOST')
            directory.mkdir(mode=0o700, exist_ok=True)
            _private(directory)
        if os.path.lexists(namespace / 'active-job.json'):
            raise ValueError('GLOBAL_WRITER_JOB_REQUIRES_DIAGNOSIS')
        existing = load_job(job_id, control)
        if existing is not None:
            template = existing['bundle']['template']
            if ((template.get('format')==SELECTED_TEMPLATE)!=(source_format==SELECTED_SOURCE)
                    or existing['bundle']['plan']['baseline_sha256']!=source['document_sha256']):
                raise ValueError('EXISTING_JOB_SOURCE_LINEAGE_CHANGED')
            supplier = lambda: (_ for _ in ()).throw(ValueError('EXISTING_JOB_BACKUP_MUST_NOT_CHANGE'))
        else:
            admission, success_sha = latest_backup_manifest(spec, manifest['code_sha256'], control)
            backend = dict(id=spec['container_id'], image=spec['image'], generation=copy.deepcopy(spec['generation']))
            if source_format==SELECTED_SOURCE:
                template=selected_job_template(source['inventory'],source['document'],success_sha,manifest['code_sha256'],backend)
            else:
                template=make_plan(source['inventory'],INVENTORY_SHA256,source['document'],source['document_sha256'],success_sha,manifest['code_sha256'],execution_backend=backend)
            supplier = lambda: (admission, success_sha)
        auth = lambda plan, _: dict(format='owned-job-authorization.v1', scope_authorization=authorization, plan_sha256=plan_sha256(plan))
        def admit_new(plan, admission):
            provider = build_simple_admission(admission, guard=control)
            result = provider.admit(None)
            return result['anchor']['success_raw_sha256'] == plan['backup_success_sha256'] and result['proof']['restore_verified'] is False and result['proof']['full_readback_performed'] is False
        selected = select_job(template, job_id, control, backup_supplier=supplier, authorization_supplier=auth, admit_new=admit_new)
        bundle = selected['bundle']
        plan = bundle['plan']
        if bundle['authorization'] != auth(plan, None):
            raise ValueError('IMMUTABLE_JOB_AUTHORIZATION_CHANGED')
        provider = build_simple_admission(bundle['sql-admission'], guard=control)
        authorized = lambda value: value == plan_sha256(plan) and bundle['authorization'] == auth(plan, None) and control() is True
        if control() is not True:
            raise ValueError('GLOBAL_WRITER_INTENT_GUARD_LOST')
        fence = GlobalWriterFence(namespace, plan, locks.held)
        try:
            fence.acquire()
            # Deliberately no finally removal: exceptions/unknown outcomes fence all jobs.
            result = run_owned_job(plan, bundle['template'], source['store'], source['capture'], source['baseline_sources'],
                                   spec, expected, Path(root) / 'code', selected['state_root'], locks, engine,
                                   control_guard=control, provider=provider, authorized=authorized)
            if result.get('inflight') is None and result.get('status') in ('ready', 'waiting', 'migration_finished_post_backup_required'):
                if fence.release_clean(result, selected['state_root'], namespace / 'native-sessions', TARGET_REGISTRY) is not True:
                    raise ValueError('GLOBAL_WRITER_CLEAN_CLOSE_UNPROVEN')
            return result
        finally:
            fence.close()
    finally:
        try:
            if source is not None:
                source['store'].close()
        finally:
            locks.close()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--root', required=True)
    parser.add_argument('--pin', required=True)
    parser.add_argument('--job', required=True)
    args = parser.parse_args()
    manifest, expected = verify_package(args.root, args.pin)
    print(json.dumps(run(args.root, manifest, expected, args.job), sort_keys=True), flush=True)


if __name__ == '__main__':
    main()

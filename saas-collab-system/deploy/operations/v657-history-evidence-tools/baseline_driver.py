"""One exact read-only source job per server invocation, with durable receipts.

The caller installs a separately reviewed, hash-pinned bootstrap. This module
does not install services, grant permissions, schedule work or run migrations.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import time
import secrets
import datetime
import math
import copy

from atomic_metadata import publish_noreplace
from baseline import _canonical
from baseline_bootstrap import ORDER
from baseline_session import BaselineSession
from baseline_store import BaselineStore
from database_guard import admission_window,night_window,baseline_prepare_window
from materials import digest,scopes

FORMAT='replenishment-baseline-host-review.v1'
REGISTRY_ROOT='/opt/saas-collab/production/.replenishment-baseline-generation2-v1'
GUARDIAN=('atomic_metadata','engine_client','exec_guardian','guardian_runtime')


def read_private(root,name,limit=1024*1024):
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,180}',name):raise ValueError('fixed_input_name_required')
    if root.resolve(strict=True)!=root:raise ValueError('symlink_input_root')
    fd=os.open(root/name,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    try:
        before=os.fstat(fd)
        if (not stat.S_ISREG(before.st_mode)or before.st_nlink!=1 or before.st_size>limit
            or before.st_uid!=os.geteuid()or before.st_mode&0o077):raise ValueError('unsafe_private_input')
        raw=os.read(fd,limit+1);after=os.fstat(fd);current=os.stat(root/name,follow_symlinks=False)
        ident=lambda s:(s.st_dev,s.st_ino,s.st_size,s.st_mtime_ns,s.st_ctime_ns,s.st_nlink)
        if len(raw)!=before.st_size or ident(before)!=ident(after)or ident(after)!=ident(current):raise ValueError('input_changed')
        return raw
    finally:os.close(fd)


def validate_capture_lineage(document, expected_sha, manifest, inventory):
    """Validate the pinned opt-in bridge from retained origin jobs to the active capture."""
    if type(expected_sha) is not str or not re.fullmatch('[0-9a-f]{64}', expected_sha):
        raise ValueError('capture_lineage_pin_required')
    raw=_canonical(document)
    if hashlib.sha256(raw).hexdigest()!=expected_sha:raise ValueError('capture_lineage_hash_mismatch')
    base_keys={'format','inventory_sha256','origin_manifest_sha256','origin_manifest',
          'active_manifest_sha256','retained_job_receipt_sha256'}
    v2_keys=base_keys|{'reviewed_application_delta'}
    if (type(document)is not dict or
        (document.get('format')=='replenishment-source-lineage.v1' and set(document)!=base_keys) or
        (document.get('format')=='replenishment-source-lineage.v2' and set(document)!=v2_keys) or
        document.get('format') not in ('replenishment-source-lineage.v1','replenishment-source-lineage.v2')):
        raise ValueError('capture_lineage_shape')
    sha=lambda v:type(v)is str and re.fullmatch('[0-9a-f]{64}',v)
    origin=document['origin_manifest']
    if type(origin)is not dict or document['inventory_sha256']!=manifest.get('inventory_sha256') or document['inventory_sha256']!=digest(inventory):
        raise ValueError('capture_lineage_inventory_binding')
    if document['origin_manifest_sha256']!=digest(origin) or document['active_manifest_sha256']!=digest(manifest):
        raise ValueError('capture_lineage_manifest_hash')
    v2=document['format']=='replenishment-source-lineage.v2'
    ignored={'backend','application_files'} if v2 else {'backend'}
    if (set(origin)!=set(manifest) or any(origin[k]!=manifest[k] for k in manifest if k not in ignored)
        or set(origin.get('backend',{}))!={'id','image','generation'}
        or origin['backend']['id']!=inventory.get('source_backend_id')
        or origin['backend']['image']!=inventory.get('source_image')
        or origin['backend']==manifest.get('backend')):raise ValueError('capture_lineage_manifest_relation')
    if v2:
        path='apps/supply_chain/replenishment_jobs.py'
        old='4fadae5c6dc14a07f046773983a5b82403a5572de459fa7d047431121594e185'
        new='a20c370278595efbe187a03ffbeec264a393f47879875f878d25a083fc4be93a'
        delta=document['reviewed_application_delta']
        if (type(delta)is not dict or set(delta)!={'path','origin_sha256','current_sha256'}
            or delta!={'path':path,'origin_sha256':old,'current_sha256':new}
            or type(origin.get('application_files'))is not dict
            or type(manifest.get('application_files'))is not dict
            or set(origin['application_files'])!=set(manifest['application_files'])
            or len(origin['application_files'])!=8
            or origin['application_files'].get(path)!=old
            or manifest['application_files'].get(path)!=new):
            raise ValueError('capture_lineage_reviewed_application_delta')
        for name,origin_hash in origin['application_files'].items():
            if name!=path and manifest['application_files'].get(name)!=origin_hash:
                raise ValueError('capture_lineage_unreviewed_application_delta')
    elif origin.get('application_files')!=manifest.get('application_files'):
        raise ValueError('capture_lineage_manifest_relation')
    retained=document['retained_job_receipt_sha256']
    declared={e['scope']['job_id'] for e in scopes(inventory,allow_cancelled=manifest['allow_cancelled'])}
    if type(retained)is not dict or not retained or not set(retained)<=declared or any(not sha(v) for v in retained.values()):
        raise ValueError('capture_lineage_retained_receipts')
    return copy.deepcopy(document)


def load_capture_lineage(input_root, pin, manifest, inventory):
    try:raw=read_private(Path(input_root),'capture-lineage.json')
    except FileNotFoundError:raise ValueError('capture_lineage_missing') from None
    if hashlib.sha256(raw).hexdigest()!=pin:raise ValueError('capture_lineage_hash_mismatch')
    doc=json.loads(raw)
    if _canonical(doc)!=raw:raise ValueError('capture_lineage_not_canonical')
    return validate_capture_lineage(doc,pin,manifest,inventory)


def load_inputs(root,manifest_sha256,*,lineage_sha256=None):
    root=Path(root)
    raw=read_private(root,'manifest.json')
    if hashlib.sha256(raw).hexdigest()!=manifest_sha256:raise ValueError('manifest_hash_mismatch')
    manifest=json.loads(raw)
    if set(manifest)!={'format','inventory_sha256','backend','code_sha256','application_files','allow_cancelled','registry_root'}or manifest['format']!=FORMAT:
        raise ValueError('manifest_shape')
    if manifest['registry_root']!=REGISTRY_ROOT:raise ValueError('stable_registry_required')
    inventory_raw=read_private(root,'inventory.json')
    if hashlib.sha256(inventory_raw).hexdigest()!=manifest['inventory_sha256']:raise ValueError('inventory_hash_mismatch')
    inventory=json.loads(inventory_raw)
    if _canonical(inventory)!=inventory_raw:raise ValueError('inventory_not_canonical')
    scopes(inventory,allow_cancelled=manifest['allow_cancelled'])
    backend=manifest['backend']
    lineage=None
    if lineage_sha256 is not None:lineage=load_capture_lineage(root,lineage_sha256,manifest,inventory)
    if (set(backend)!={'id','image','generation'}or ((backend['id']!=inventory['source_backend_id']
        or backend['image']!=inventory['source_image']) and lineage is None)or type(backend['generation'])is not list
        or len(backend['generation'])!=3):raise ValueError('backend_inventory_binding')
    if (type(manifest['application_files'])is not dict or len(manifest['application_files'])!=8
        or any(not re.fullmatch(r'apps/[A-Za-z0-9_/]+\.py',p)or not re.fullmatch('[0-9a-f]{64}',h)
               for p,h in manifest['application_files'].items())):raise ValueError('application_code_map_required')
    sources={}
    for name,sha in manifest['code_sha256'].items():
        if not re.fullmatch(r'[a-z_]+\.py',name)or not re.fullmatch('[0-9a-f]{64}',sha):raise ValueError('source_name_or_hash')
        raw=read_private(root/'code',name,65536)
        if hashlib.sha256(raw).hexdigest()!=sha:raise ValueError('host_source_changed')
        sources[name]=raw
    if not {n+'.py'for n in(*ORDER,*GUARDIAN)}<=set(sources):raise ValueError('missing_baseline_sources')
    return manifest,inventory,sources


def verify_live(manifest,engine,*,probe_code=True):
    expected=manifest['backend'];ins=engine.inspect_container(expected['id'])
    if (ins.get('Id')!=expected['id']or ins.get('Image')!=expected['image']or ins.get('Name')!='/production-backend-1'
        or ins.get('State',{}).get('Running')is not True or ins['State'].get('Health',{}).get('Status')!='healthy'
        or [ins['State'].get('StartedAt'),ins['State'].get('Pid'),ins.get('RestartCount')]!=expected['generation']):
        raise ValueError('baseline_backend_changed')
    if probe_code:
        program='import hashlib,json,pathlib,stat\npaths='+repr(list(manifest['application_files']))+'''
out={}
for name in paths:
 p=pathlib.Path('/app',name)
 if p.is_symlink()or not stat.S_ISREG(p.stat().st_mode):raise ValueError('source_path_invalid')
 out[name]=hashlib.sha256(p.read_bytes()).hexdigest()
print(json.dumps(out))
'''
        actual=json.loads(subprocess.check_output(['docker','exec',expected['id'],'python','-I','-B','-c',program],text=True,timeout=20))
        if actual!=manifest['application_files']:raise ValueError('baseline_application_code_changed')
    again=engine.inspect_container(expected['id'])
    if [again['State']['StartedAt'],again['State']['Pid'],again['RestartCount']]!=expected['generation']:
        raise ValueError('baseline_backend_generation_changed')
    return True


def _publish(root,name,value,guard):
    fd=os.open(root,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
    try:publish_noreplace(fd,name,_canonical(value),guard)
    finally:os.close(fd)


def execute_one(root,manifest,inventory,sources,locks,engine,*,nonce,session_factory=BaselineSession,
                window=baseline_prepare_window,execution_window=night_window,clock=time.monotonic,sleep=time.sleep,qualifier_only=True,lineage_sha256=None):
    """Both real host locks must be held. No source write operation is available."""
    root=Path(root)
    registry_root=Path(manifest['registry_root'])
    if locks.held()is not True:raise ValueError('both_host_locks_required')
    if window()is not True:return {'status':'waiting_for_window','exec_started':False}
    if os.path.lexists(registry_root/'failure.json'):raise ValueError('previous_failure_requires_reconciliation')
    if os.path.lexists(registry_root/'pending-job.json'):raise ValueError('pending_job_requires_reconciliation')
    if os.path.lexists(registry_root/'active-session.json'):raise ValueError('existing_exec_fence_requires_reconciliation')
    verify_live(manifest,engine,probe_code=False)
    store=BaselineStore(root/'results',inventory,manifest['inventory_sha256'],locks.held,
        manifest=manifest,execution_root=registry_root,allow_cancelled=manifest['allow_cancelled'],lineage_sha256=lineage_sha256)
    try:
        entry=None;completed=[];session=None
        for candidate in store.entries:
            try:completed.append(store.validated_record(candidate))
            except FileNotFoundError:entry=candidate;break
        if entry is None:
            return {'status':'all_source_baselines_captured','baseline_sha256':store.finalize(),
                    'source_rows':inventory['total_rows'],'jobs':len(store.entries),'read_only':True,'migration_started':False}
        if qualifier_only and completed:
            return {'status':'first_full_job_qualification_complete_review_required',
                'source_rows':sum(r['baseline']['rows']for r in completed),'completed_jobs':len(completed),
                'remaining_jobs':len(store.entries)-len(completed),'exec_started':False,'migration_started':False}
        def guard():return locks.held()is True and execution_window()is True
        if window()is not True:return {'status':'waiting_for_window','exec_started':False}
        child={n+'.py':sources[n+'.py']for n in ORDER}
        hashes={n:hashlib.sha256(v).hexdigest()for n,v in child.items()}
        guardian={n:sources[n+'.py']for n in GUARDIAN}
        hashes.update({n+'.py':hashlib.sha256(v).hexdigest()for n,v in guardian.items()})
        session=session_factory(entry['scope'],entry['source_status'],manifest['inventory_sha256'],nonce,registry_root,locks,
            child,hashes,guardian,backend_id=manifest['backend']['id'],image=manifest['backend']['image'],
            guard=guard,expected_generation=manifest['backend']['generation'],capture_manifest_sha256=digest(manifest),
            application_files=manifest['application_files'],
            engine=engine,allow_cancelled=manifest['allow_cancelled'])
        pending={'job_id':entry['scope']['job_id'],'nonce':nonce,'inventory_sha256':manifest['inventory_sha256'],
            'capture_manifest_sha256':digest(manifest),'execution_sha256':session.psha}
        _publish(registry_root,'pending-job.json',pending,locks.held)
        try:
            started=clock()
            session.prepare();session.start();result=session.read_result()
            _publish(registry_root/('session-'+nonce),'baseline-result.json',result,locks.held)
            elapsed=clock()-started
            if not math.isfinite(elapsed)or elapsed<0:raise ValueError('capture_clock_invalid')
            _publish(registry_root/('session-'+nonce),'capture-observation.json',
                {'job_id':entry['scope']['job_id'],'nonce':nonce,'exec_id':session.exec_id,
                 'source_rows':entry['scope']['rows'],'capture_seconds':elapsed,
                 'observed_at_utc':datetime.datetime.now(datetime.timezone.utc).isoformat(),
                 'cache_state':'unmeasured','read_only':True},locks.held)
            deadline=clock()+120;terminal=None
            while clock()<deadline:
                witness=engine._request('GET','/exec/'+session.exec_id+'/json')
                if witness.get('ID')!=session.exec_id or witness.get('ContainerID')!=manifest['backend']['id']:
                    raise ValueError('terminal_exec_identity_mismatch')
                if witness.get('Running')is False and type(witness.get('ExitCode'))is int:
                    if witness['ExitCode']!=0:raise ValueError('baseline_child_failed')
                    try:terminal=session.close_terminal();break
                    except FileNotFoundError:pass  # Guardian is still persisting this same terminal.
                sleep(1)
            if type(terminal)is not str or not re.fullmatch('[0-9a-f]{64}',terminal):raise ValueError('terminal_proof_unavailable')
            # ExecStream retains a bound start_guard, creating a session/stream
            # reference cycle. Release its socket explicitly only after this
            # exact exec has a retained zero-exit terminal proof.
            stream=getattr(session,'stream',None)
            if stream is not None:stream.close()
            verify_live(manifest,engine,probe_code=False)
            sha=store.accept(entry,result['baseline'],session=session,terminal_receipt_sha256=terminal)
            if read_private(registry_root,'pending-job.json')!=_canonical(pending):raise ValueError('pending_job_drift')
            fd=os.open(registry_root,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
            try:
                if locks.held()is not True:raise ValueError('host_locks_lost_before_pending_clear')
                os.unlink('pending-job.json',dir_fd=fd);os.fsync(fd)
            finally:os.close(fd)
            return {'status':'one_source_baseline_captured','job_id':entry['scope']['job_id'],
                'source_rows':entry['scope']['rows'],'receipt_sha256':sha,'exec_id':session.exec_id,
                'capture_seconds':elapsed,'cache_state':'unmeasured','read_only':True,'migration_started':False}
        except BaseException as error:
            failure={'status':'needs_reconciliation','job_id':entry['scope']['job_id'],
                'nonce':nonce,'exec_id':session.exec_id,'error_type':type(error).__name__,'read_only':True,
                'migration_started':False,'automatic_retry':False}
            diagnostic=getattr(error,'diagnostic',None)
            allowed={'v','kind','request_sha256','nonce','phase','classification','last_completed_rows','elapsed_ms','cleanup_failed'}
            if type(diagnostic)is dict and set(diagnostic)==allowed and diagnostic.get('nonce')==nonce and diagnostic.get('request_sha256')==session.request['request_sha256']:
                failure['diagnostic']={k:diagnostic[k] for k in allowed}
            _publish(registry_root,'failure.json',failure,locks.held)
            raise
    finally:
        try:
            registry=getattr(session,'registry',None) if session is not None else None
            if registry is not None:registry.close_registry()
        finally:store.close()


def run(root,manifest_sha256,*,qualifier_only=True,lineage_sha256=None):
    """Concrete production dependency wiring; private bootstrap supplies hashes."""
    manifest,inventory,sources=load_inputs(root,manifest_sha256,lineage_sha256=lineage_sha256)
    if baseline_prepare_window()is not True:return {'status':'waiting_for_window','exec_started':False}
    from host_locks import HostLocks
    from engine_client import EngineClient
    owner=HostLocks()
    try:owner.__enter__()
    except BlockingIOError:return {'status':'waiting_for_existing_host_locks','exec_started':False}
    try:return execute_one(root,manifest,inventory,sources,owner,EngineClient(),nonce=secrets.token_hex(32),qualifier_only=qualifier_only,lineage_sha256=lineage_sha256)
    finally:owner.close()  # Guardian keeps duplicate OFDs on any uncertain started exec.

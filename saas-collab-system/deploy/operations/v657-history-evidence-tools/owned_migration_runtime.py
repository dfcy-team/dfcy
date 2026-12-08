"""Assemble the original controller around one owned, immutable job plan."""
import copy,datetime,hashlib,os,secrets,stat
from pathlib import Path
import controller
from owned_job_plan import lineage,SELECTED_TEMPLATE,validate_selected_document
from owned_simple_admission import ROOT as ADMISSION_ROOT,OwnedSimpleAdmission
from owned_migration_session import OwnedMigrationSession,WRITE_LOCK_PATHS
from owned_migration_command import HELPERS
from owned_worker_contract import validate_spec,validate_inspect
from owned_target_verifier import OwnedTargetVerifier,REGISTRY
from owned_source_inputs import read_private
from materials import digest
from audit_segment import Segment
from state_store import StateStore
from host_runtime import HostRuntime
from database_guard import admission_window
from baseline_bootstrap import ORDER as BASELINE_ORDER
from child_bootstrap import ORDER as MIGRATION_ORDER
GUARDIANS=('atomic_metadata','engine_client','exec_guardian','guardian_runtime')

def _night_before(cutoff,now=None):
    tz=datetime.timezone(datetime.timedelta(hours=8));value=now or datetime.datetime.now(tz)
    if value.tzinfo is None or value.utcoffset()is None:return False
    local=value.astimezone(tz).time()
    return local>=datetime.time(20,30)or local<cutoff

def verification_window():
    # Full target capture may use900s plus120s native close. Do not start it
    # within the final20 minutes of the original night window.
    return _night_before(datetime.time(4,40))

def write_admission_window():
    # Ready120 + final batch90 + bounded SQL/metadata cleanup65 < five minutes.
    return admission_window()is True and _night_before(datetime.time(4,55))

def _private(path):
    path=Path(path);s=path.lstat()
    if path.resolve(strict=True)!=path or not stat.S_ISDIR(s.st_mode)or s.st_uid!=os.geteuid()or s.st_mode&0o077:raise ValueError('PRIVATE_RUNTIME_DIRECTORY_REQUIRED')
    return path

def target_capture(capture_manifest,owned_spec):
    target=copy.deepcopy(capture_manifest)
    target.update(format='replenishment-owned-target-host.v1',registry_root=REGISTRY,lock_paths=list(WRITE_LOCK_PATHS),execution_contract=copy.deepcopy(owned_spec),backend=dict(id=owned_spec['container_id'],image=owned_spec['image'],generation=copy.deepcopy(owned_spec['generation'])))
    return target

def persist_clean_wait(store,result,locks):
    """Persist only an unsaved status-only wait; never change business progress."""
    if result.get('status')!='waiting'or result.get('inflight')is not None:
        return result
    previous_guard=store.guard
    # This is final metadata accounting, not SQL admission. The original locks
    # remain held even when the night/low-resource guard has just closed.
    store.guard=locks.held
    try:
        current,pin=store.load()
        if current==result:return result
        expected=copy.deepcopy(current);expected['status']='waiting'
        if current.get('inflight')is not None or current.get('status')not in('ready','waiting')or expected!=result:
            raise ValueError('RETURNED_STATE_DIFF_EXCEEDS_CLEAN_WAIT')
        store.save(result,pin)
        if store.load()[0]!=result:raise ValueError('CLEAN_WAIT_DURABILITY_UNKNOWN')
        return result
    finally:store.guard=previous_guard


def run_owned_job(plan,template,source_store,capture_manifest,baseline_sources,
                  owned_spec,expected_compatibility,code_root,state_root,locks,
                  engine,*,control_guard,provider,authorized):
    lineage(template,plan);controller.validate_plan(plan);validate_spec(owned_spec)
    if tuple(getattr(locks,'paths',()))!=WRITE_LOCK_PATHS or locks.held()is not True:raise ValueError('ORIGINAL_WRITE_LOCK_PAIR_REQUIRED')
    if not callable(control_guard)or control_guard()is not True or not callable(authorized):raise ValueError('CONTROL_AND_AUTHORIZATION_GUARDS_REQUIRED')
    if owned_spec['code_sha256']!=plan['code_sha256']or owned_spec['container_id']!=plan['backend_id']or owned_spec['image']!=plan['application_image']:raise ValueError('OWNED_SPEC_PLAN_BINDING')
    validate_inspect(owned_spec,engine.inspect_container(owned_spec['container_id']))
    psha=controller.plan_sha256(plan);state_root=Path(state_root);code_root=_private(code_root)
    if str(state_root)!=ADMISSION_ROOT+'/'+psha:raise ValueError('PLAN_PRIVATE_STATE_ROOT_REQUIRED')
    _private(state_root)
    if {p.name for p in code_root.glob('*.py')}!=set(plan['code_sha256']):raise ValueError('EXACT_WRITER_PACKAGE_REQUIRED')
    code={n:read_private(code_root/n,65536)for n in plan['code_sha256']}
    if any(hashlib.sha256(raw).hexdigest()!=plan['code_sha256'][n]for n,raw in code.items()):raise ValueError('FROZEN_WRITER_CODE_CHANGED')
    needed={n+'.py'for n in(*BASELINE_ORDER,*GUARDIANS)}
    if type(baseline_sources)is not dict or set(baseline_sources)!=needed or set(capture_manifest['code_sha256'])!=needed:raise ValueError('EXACT_BASELINE_SOURCE_SET_REQUIRED')
    for n,raw in baseline_sources.items():
        if type(raw)is not bytes or hashlib.sha256(raw).hexdigest()!=capture_manifest['code_sha256'][n]or plan['code_sha256'].get(n)!=capture_manifest['code_sha256'][n]:raise ValueError('BASELINE_SOURCE_NOT_BOUND')
    from compatibility_contract import compare_contract
    if compare_contract(expected_compatibility,expected_compatibility).get('status')!='compatible'or expected_compatibility['digest']!=capture_manifest['compatibility_sha256']:raise ValueError('SOURCE_COMPATIBILITY_CHANGED')
    document=source_store.collect()
    if template.get('format')==SELECTED_TEMPLATE:
        validate_selected_document(template['original_inventory'],document)
        if document!=template['source_document']or digest(document)!=plan['baseline_sha256']:raise ValueError('SELECTED_SOURCE_DOCUMENT_CHANGED')
        def baseline_guard(value):
            return (value==plan and control_guard()is True and source_store.pin()is True
                    and digest(source_store.collect())==plan['baseline_sha256']and control_guard()is True)
    else:
        if digest(document)!=plan['baseline_sha256']or len(document['jobs'])!=104 or document['rows']!=660343:raise ValueError('FULL_104_SOURCE_DOCUMENT_REQUIRED')
        if template['inventory_sha256']!=document['inventory_sha256']or template['jobs']!=[{k:v for k,v in j.items()if k!='rows'}for j in document['jobs']]:raise ValueError('TEMPLATE_NOT_BOUND_TO_ACTUAL_SOURCE_JOBS')
        baseline_path=source_store.path/'source-baselines.json'
        def baseline_guard(value):
            return value==plan and control_guard()is True and source_store.pin()is True and hashlib.sha256(read_private(baseline_path)).hexdigest()==plan['baseline_sha256']
    if not baseline_guard(plan)or authorized(psha)is not True:raise ValueError('IMMUTABLE_SOURCE_OR_AUTHORIZATION_LOST')
    target=target_capture(capture_manifest,owned_spec)
    fd=None;segment=None;state=None;active_runtime=None
    try:
        fd=os.open(state_root,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
        admission=OwnedSimpleAdmission(plan,provider,fd,guard=control_guard,baseline_guard=baseline_guard)
        admission(plan)
        target_root=Path(REGISTRY);target_root.mkdir(mode=0o700,exist_ok=True);_private(target_root)
        # All jobs share the original native active-session replay fence.
        # A durable unknown outcome must block the next job even after its OFDs close.
        sessions=Path(ADMISSION_ROOT).parent/'native-sessions';sessions.mkdir(mode=0o700,exist_ok=True);_private(sessions)
        verifier=OwnedTargetVerifier(plan,target,baseline_sources,locks,engine,guard=control_guard,expected_compatibility=expected_compatibility,schema_source=code['schema_collector.py'],contract_source=code['compatibility_contract.py'])
        helpers={n+'.py':code[n+'.py']for n in HELPERS};policy=code['owned_write_policy.py']
        children={n+'.py':code[n+'.py']for n in MIGRATION_ORDER};guardians={n:code[n+'.py']for n in GUARDIANS}
        segment=Segment(str(state_root/('audit-'+secrets.token_hex(32)+'.jsonl')),psha,control_guard,max_bytes=64*1024*1024)
        state=StateStore(str(state_root),plan,control_guard,resume=(state_root/'controller-state.json').exists())
        def factory(nonce):
            return OwnedMigrationSession(plan,nonce,sessions,locks,children,guardians,guard=control_guard,engine=engine,owned_spec=owned_spec,compatibility_helpers=helpers,policy_source=policy)
        active_runtime=HostRuntime(plan,state,segment,factory,authorized=authorized,admission=admission,window_open=write_admission_window,verify_prepare_window=verification_window,control_guard=control_guard,independent_verify=verifier,prewrite_verify=verifier)
        result=active_runtime.run()
        if getattr(active_runtime,'native',None)is None:
            result=persist_clean_wait(state,result,locks)
        return result
    finally:
        try:
            # Only close this parent's local handles. Unknown native outcomes
            # keep their guardian, inherited OFDs and durable fences intact.
            native=getattr(active_runtime,'native',None)
            if native is not None:
                try:
                    stream=getattr(native,'stream',None)
                    if stream is not None:stream.close()
                finally:
                    registry=getattr(native,'registry',None)
                    if registry is not None:registry.close_registry()
        finally:
            try:
                if state is not None:state.close()
            finally:
                try:
                    if segment is not None:segment.close()
                finally:
                    if fd is not None:os.close(fd)

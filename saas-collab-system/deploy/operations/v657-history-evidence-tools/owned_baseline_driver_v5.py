"""Source-only owned-worker store and capture. Never migrates SQL fields."""
import copy,hashlib,json,math,os,re,time,datetime
from pathlib import Path
from baseline_driver import read_private,_publish,GUARDIAN
from baseline_bootstrap import ORDER
from baseline_store import BaselineStore
from baseline import _canonical
from materials import digest,scopes
from database_guard import baseline_prepare_window,night_window
from baseline_proof import verify as verify_execution,_read
from owned_source_proof_v5 import validate_manifest,verify_owned,WRAPPER_FORMAT
from owned_worker_contract import validate_inspect
from owned_baseline_session_v5 import OwnedBaselineSession
from retained_job_index import validate_index,verify_retained_job
import owned_retained_index as owned_index_module
import owned_retained_v3_index as prior_v3_module

class OwnedBaselineStore(BaselineStore):
    def __init__(self,root,inventory,inventory_sha256,guard,*,manifest,execution_root,
                 retained_index,index_sha256,legacy_root,owned_index_doc,owned_index_pin,prior_v3_doc,prior_v3_pin,allow_cancelled=False,lineage_sha256=None):
        validate_manifest(manifest)
        if digest(inventory)!=inventory_sha256 or manifest['inventory_sha256']!=inventory_sha256:
            raise ValueError('inventory_binding')
        if allow_cancelled is not False or lineage_sha256 is not None or str(execution_root)!=manifest['registry_root']:
            raise ValueError('owned_store_contract')
        self.entries=scopes(inventory,allow_cancelled=False)
        self.allowed={e['scope']['job_id']for e in self.entries}
        self.retained=validate_index(retained_index,index_sha256,inventory_sha256,self.allowed)
        self.index_sha256=index_sha256;self.legacy_root=Path(legacy_root)
        self.owned_retained=owned_index_module.validate_index(owned_index_doc,owned_index_pin,inventory_sha256,self.allowed,set(self.retained['jobs']))
        self.owned_index_pin=owned_index_pin
        self.prior_v3=prior_v3_module.validate_index(prior_v3_doc,prior_v3_pin,inventory_sha256,self.allowed,set(self.retained['jobs'])|set(self.owned_retained['jobs']))
        self.prior_v3_pin=prior_v3_pin
        self.path=Path(root)
        if not self.path.is_absolute()or self.path.resolve(strict=True)!=self.path or not callable(guard):
            raise ValueError('private_absolute_root_and_guard_required')
        self.manifest=copy.deepcopy(manifest);self.execution_root=Path(execution_root)
        self.inventory,self.inventory_sha256=inventory,inventory_sha256
        self.allow_cancelled=False;self.lineage=None;self.lineage_sha256=None;self.guard=guard
        self.fd=os.open(self.path,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
        import stat
        st=os.fstat(self.fd);self.identity=(st.st_dev,st.st_ino)
        if st.st_mode&0o077 or st.st_uid!=os.geteuid():self.close();raise ValueError('private_directory_required')
        try:
            # Missing retained evidence is a reconciliation failure, never work
            # to recapture. Check every retained entry before choosing new work.
            for entry in self.entries:
                if entry['scope']['job_id']in self.retained['jobs']or entry['scope']['job_id']in self.owned_retained['jobs']or entry['scope']['job_id']in self.prior_v3['jobs']:
                    self.validated_record(entry)
        except BaseException:
            self.close();raise
    def accept(self,entry,baseline,**kwargs):
        if entry['scope']['job_id']in self.retained['jobs']or entry['scope']['job_id']in self.owned_retained['jobs']or entry['scope']['job_id']in self.prior_v3['jobs']:raise ValueError('retained_accept_forbidden')
        result=super().accept(entry,baseline,**kwargs)
        self.validated_record(entry)
        return result
    def validated_record(self,entry):
        if entry not in self.entries:raise ValueError('undeclared_job')
        jid=entry['scope']['job_id']
        if jid in self.owned_retained['jobs']:
            self.pin()
            try:raw=read_private(Path(self.owned_retained['result_root']),'job-'+jid+'.json')
            except FileNotFoundError:raise ValueError('owned_retained_receipt_missing_requires_reconciliation')from None
            record=owned_index_module.verify_retained_job(self.owned_retained,self.owned_index_pin,
                self.inventory_sha256,self.allowed,set(self.retained['jobs']),entry,raw,verify_execution,
                lambda where,nonce:_read(Path(where)/('session-'+nonce),'guardian-ticket.json')[1])
            self.pin();return record
        if jid in self.prior_v3['jobs']:
            self.pin()
            try:raw=read_private(Path(self.prior_v3['result_root']),'job-'+jid+'.json')
            except FileNotFoundError:raise ValueError('prior_v3_receipt_missing_requires_reconciliation')from None
            record=prior_v3_module.verify_retained_job(self.prior_v3,self.prior_v3_pin,self.inventory_sha256,self.allowed,
                set(self.retained['jobs'])|set(self.owned_retained['jobs']),entry,raw,verify_execution,
                lambda where,nonce:_read(Path(where)/('session-'+nonce),'guardian-ticket.json')[1])
            self.pin();return record
        if jid in self.retained['jobs']:
            self.pin()
            try:raw=read_private(self.legacy_root,'job-'+jid+'.json')
            except FileNotFoundError:raise ValueError('retained_receipt_missing_requires_reconciliation')from None
            record=verify_retained_job(self.retained,self.index_sha256,self.inventory_sha256,
                self.allowed,entry,raw,verify_execution)
            self.pin();return record
        record=super().validated_record(entry)
        wrapper={'format':WRAPPER_FORMAT,'source_receipt':record,
            'source_receipt_sha256':digest(record),'manifest_sha256':digest(self.manifest)}
        def read_ticket(root,nonce):return _read(Path(root)/('session-'+nonce),'guardian-ticket.json')[1]
        verify_owned(self.execution_root,self.manifest,entry,wrapper,verify_execution,read_ticket)
        return record

def verify_live(manifest,engine,*,probe_code=True):
    validate_manifest(manifest)
    return validate_inspect(manifest['execution_contract'],engine.inspect_container(manifest['backend']['id']))

def execute_one(root,manifest,inventory,sources,locks,engine,*,nonce,session_factory=OwnedBaselineSession,
                window=baseline_prepare_window,execution_window=night_window,clock=time.monotonic,sleep=time.sleep,qualifier_only=False,lineage_sha256=None,retained_index,index_sha256,legacy_root,owned_index_doc,owned_index_pin,prior_v3_doc,prior_v3_pin):
    """Both real host locks must be held. No source write operation is available."""
    root=Path(root)
    registry_root=Path(manifest['registry_root'])
    if locks.held()is not True:raise ValueError('both_host_locks_required')
    if window()is not True:return {'status':'waiting_for_window','exec_started':False}
    if os.path.lexists(registry_root/'failure.json'):raise ValueError('previous_failure_requires_reconciliation')
    if os.path.lexists(registry_root/'pending-job.json'):raise ValueError('pending_job_requires_reconciliation')
    if os.path.lexists(registry_root/'active-session.json'):raise ValueError('existing_exec_fence_requires_reconciliation')
    verify_live(manifest,engine,probe_code=False)
    store=OwnedBaselineStore(root/'results',inventory,manifest['inventory_sha256'],locks.held,
        manifest=manifest,execution_root=registry_root,allow_cancelled=manifest['allow_cancelled'],lineage_sha256=lineage_sha256,retained_index=retained_index,index_sha256=index_sha256,legacy_root=legacy_root,owned_index_doc=owned_index_doc,owned_index_pin=owned_index_pin,prior_v3_doc=prior_v3_doc,prior_v3_pin=prior_v3_pin)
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
        def guard():
            memory=dict(line.split(':',1)for line in Path('/proc/meminfo').read_text().splitlines())
            return locks.held()is True and execution_window()is True and int(memory['MemAvailable'].split()[0])*1024>=512*1024**2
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
            observed=getattr(session,'progress_rows',None)
            failure['last_observed_progress_rows']=observed if type(observed)is int and 0<=observed<=entry['scope']['rows']else None
            failure['elapsed_seconds']=max(0,clock()-started)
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


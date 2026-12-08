"""Bounded, read-only capture of one explicitly selected original source job."""
import datetime, hashlib, math, os, re, time
from pathlib import Path

from baseline_store import BaselineStore
from materials import digest, scopes
from baseline_driver import _publish, GUARDIAN, read_private
from baseline_bootstrap import ORDER
from baseline_proof import verify as verify_execution, _read
from owned_source_proof_v6 import validate_manifest, verify_owned, WRAPPER_FORMAT
from owned_worker_contract import validate_inspect
from owned_baseline_session_v5 import OwnedBaselineSession
from database_guard import night_window
from owned_baseline_session_v5 import source_start_window
import stat

TARGET = "7fccd7fd7d8d4a4d88a8c4c1ea2e820d"
INVENTORY_SHA256 = "5fb369c9aee1c1697d78aa11f73200bca068d2246d1b18f20cc7a5041fe0dc19"
LOCK_PATHS = ["/var/lock/dfcy-history-source.lock", "/opt/saas-collab/production/.paired-daily-v1/controller.lock"]

class SelectedStartSession(OwnedBaselineSession):
    """Recheck the original full admission reserve at the sole start POST."""
    def transport_guard(self):
        from owned_source_entry_v5 import resources
        return (super().transport_guard() is True and resources() is True
                and source_start_window() is True and super().transport_guard() is True)

def capture_selected(root, manifest, inventory, sources, locks, engine, job_id, nonce, *,
                     expected_compatibility, schema_source, contract_source,
                     session_factory=SelectedStartSession, clock=time.monotonic, sleep=time.sleep):
    """Capture exactly TARGET once; errors preserve active/pending/failure fences."""
    validate_manifest(manifest)
    if type(nonce)is not str or re.fullmatch('[0-9a-f]{64}',nonce)is None:raise ValueError('exact_nonce_required')
    if job_id != TARGET or manifest.get("inventory_sha256") != INVENTORY_SHA256: raise ValueError("selected_identity")
    spec=manifest["execution_contract"]
    from compatibility_contract import compare_contract
    if compare_contract(expected_compatibility,expected_compatibility).get('status')!='compatible' or expected_compatibility['digest']!=manifest.get('compatibility_sha256'):raise ValueError('compatibility_pin')
    if hashlib.sha256(_canonical_json(expected_compatibility["schema"])).hexdigest()!=spec["schema_sha256"] or hashlib.sha256(_canonical_json(expected_compatibility["code_sha256"])).hexdigest()!=spec["codec_sha256"]: raise ValueError("schema_codec_pin")
    if type(schema_source) is not bytes or hashlib.sha256(schema_source).hexdigest()!=spec["code_sha256"].get("schema_collector.py"): raise ValueError("schema_source_pin")
    if type(contract_source) is not bytes or hashlib.sha256(contract_source).hexdigest()!=spec["code_sha256"].get("compatibility_contract.py"): raise ValueError("contract_source_pin")
    if digest(inventory)!=INVENTORY_SHA256 or len(inventory.get("jobs",[]))!=104 or inventory.get("total_rows")!=660343: raise ValueError("original_inventory_scope")
    owner=spec["owner_id"]; expected_root=Path(f"/opt/saas-collab/production/operations/owned-history-worker-v1/{owner}/source-v6")
    if Path(root).resolve(strict=True)!=Path(root) or not Path(root).is_absolute(): raise ValueError("private_context_required")
    if str(Path(root))!=str(expected_root) or str(registry_root(manifest))!="/opt/saas-collab/production/.replenishment-owned-baseline-v6": raise ValueError("v6_roots_required")
    if _private_dir(Path(root)) is not True or _private_dir(Path(manifest["registry_root"])) is not True: raise ValueError("private_roots_required")
    if manifest.get("lock_paths") != LOCK_PATHS or locks.held() is not True: raise ValueError("both_host_locks_required")
    entries = scopes(inventory, allow_cancelled=False)
    matches = [e for e in entries if e["scope"]["job_id"] == TARGET]
    if len(matches) != 1 or matches[0]["scope"]["rows"] != 6364: raise ValueError("selected_inventory_scope")
    entry = matches[0]; registry = Path(manifest["registry_root"])
    if os.path.lexists(Path(root)/"results"/("job-"+TARGET+".json")): raise ValueError("selected_receipt_exists_requires_reconciliation")
    for name in ("failure.json", "pending-job.json", "active-session.json"):
        if os.path.lexists(registry / name): raise ValueError("existing_fence_requires_reconciliation")
    validate_inspect(manifest["execution_contract"], engine.inspect_container(manifest["backend"]["id"]))
    def guard():
        mem=dict(line.split(':',1) for line in Path('/proc/meminfo').read_text().splitlines())
        return locks.held() is True and night_window() is True and int(mem['MemAvailable'].split()[0])*1024>=512*1024**2 and __import__('shutil').disk_usage('/').free>=20*1024**3
    if not source_start_window() or not guard(): raise ValueError("source_admission_guard")
    child = {n + ".py": sources[n + ".py"] for n in ORDER}
    hashes = {n: hashlib.sha256(v).hexdigest() for n,v in child.items()}
    guardian = {n: sources[n + ".py"] for n in GUARDIAN}
    hashes.update({n + ".py": hashlib.sha256(v).hexdigest() for n,v in guardian.items()})
    if set(sources)!=set(hashes)or hashes!=manifest['code_sha256']or any(type(v)is not bytes for v in sources.values()):raise ValueError('exact_capture_sources_required')
    from owned_source_entry_v5 import resources
    if resources()is not True:return dict(status='waiting_for_resources',exec_started=False,migration_started=False)
    session = session_factory(entry["scope"], entry["source_status"], INVENTORY_SHA256, nonce, registry,
        locks, child, hashes, guardian, owned_spec=spec, expected_compatibility=expected_compatibility,
        schema_source=schema_source, contract_source=contract_source,
        backend_id=manifest["backend"]["id"], image=manifest["backend"]["image"],
        guard=guard, expected_generation=manifest["backend"]["generation"], capture_manifest_sha256=digest(manifest),
        application_files=manifest["application_files"], engine=engine, allow_cancelled=False)
    pending = {"job_id":TARGET,"nonce":nonce,"inventory_sha256":INVENTORY_SHA256,
               "capture_manifest_sha256":digest(manifest),"execution_sha256":session.psha}
    _publish(registry,"pending-job.json",pending,locks.held)
    started=clock()
    try:
        session.prepare(); session.start(); result=session.read_result()
        _publish(registry / ("session-"+nonce),"baseline-result.json",result,locks.held)
        elapsed=clock()-started
        # The byte-pinned baseline_bootstrap child enforces min(900s,05:00).
        # Do not infer a new shorter deadline from an old failed run's duration.
        if not math.isfinite(elapsed) or elapsed < 0: raise ValueError("capture_clock_invalid")
        deadline=clock()+120; terminal=None
        while clock()<deadline:
            witness=engine._request("GET","/exec/"+session.exec_id+"/json")
            if witness.get("ID")!=session.exec_id or witness.get("ContainerID")!=manifest["backend"]["id"]: raise ValueError("terminal_exec_identity_mismatch")
            if witness.get("Running") is False and type(witness.get("ExitCode")) is int:
                if witness["ExitCode"] != 0: raise ValueError("baseline_child_failed")
                try: terminal=session.close_terminal(); break
                except FileNotFoundError: pass
            sleep(1)
        if type(terminal) is not str or re.fullmatch(r"[0-9a-f]{64}",terminal) is None: raise ValueError("terminal_proof_unavailable")
        stream=getattr(session,'stream',None)
        if stream is not None:stream.close()
        validate_inspect(spec,engine.inspect_container(manifest['backend']['id']))
        store=_SelectedStore(Path(root)/"results", inventory, INVENTORY_SHA256, locks.held,
            manifest=manifest, execution_root=registry)
        try:
            receipt_sha=store.accept(entry,result["baseline"],session=session,terminal_receipt_sha256=terminal)
            record=store.validated_record(entry)
        finally: store.close()
        wrapper={"format":WRAPPER_FORMAT,"source_receipt":record,"source_receipt_sha256":digest(record),"manifest_sha256":digest(manifest)}
        verify_owned(registry,manifest,entry,wrapper,verify_execution,lambda where,n:_read(Path(where)/('session-'+n),'guardian-ticket.json')[1])
        if read_private(registry,"pending-job.json")!=_canonical_json(pending): raise ValueError("pending_job_drift")
        _clear_pending(registry,locks.held)
        return {"status":"one_source_baseline_captured","job_id":TARGET,"captured_jobs":1,"captured_rows":entry["scope"]["rows"],
            "receipt_sha256":receipt_sha,"exec_id":session.exec_id,"capture_seconds":elapsed,"read_only":True,
            "original_jobs":104,"original_rows":660343,"migration_started":False,"sql_writes":0,"oss_writes":0}
    except BaseException as error:
        _publish(registry,"failure.json",{"status":"needs_reconciliation","job_id":TARGET,"nonce":nonce,
            "exec_id":session.exec_id,"error_type":type(error).__name__,"read_only":True,"migration_started":False,
            "automatic_retry":False},locks.held)
        raise
    finally:
        native_registry=getattr(session,'registry',None)
        if native_registry is not None:native_registry.close_registry()

def _canonical_json(value):
    import json
    return json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False).encode('utf-8')

def registry_root(manifest): return manifest.get('registry_root')

def _private_dir(path):
    st=os.stat(path,follow_symlinks=False)
    return stat.S_ISDIR(st.st_mode) and st.st_uid==os.geteuid() and st.st_mode&0o077==0

def _clear_pending(root,held):
    fd=os.open(root,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
    try:
        if held() is not True: raise ValueError('host_locks_lost_before_pending_clear')
        os.unlink('pending-job.json',dir_fd=fd);os.fsync(fd)
    finally: os.close(fd)

class _SelectedStore(BaselineStore):
    """One selected entry only; intentionally has no retained scan/collect/finalize API."""
    def __init__(self,root,inventory,pin,guard,*,manifest,execution_root):
        from materials import scopes,digest
        if digest(inventory)!=pin or manifest['inventory_sha256']!=pin or str(execution_root)!=manifest['registry_root']: raise ValueError('selected_store_binding')
        self.path=Path(root)
        if not self.path.is_absolute() or self.path.resolve(strict=True)!=self.path or not _private_dir(self.path): raise ValueError('private_results_required')
        self.inventory,self.inventory_sha256=inventory,pin;self.entries=[e for e in scopes(inventory,allow_cancelled=False)if e['scope']['job_id']==TARGET]
        if len(self.entries)!=1:raise ValueError('exact_selected_store_entry_required')
        self.manifest=manifest;self.execution_root=Path(execution_root);self.guard=guard;self.allow_cancelled=False;self.lineage=None;self.lineage_sha256=None
        self.fd=os.open(self.path,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW);st=os.fstat(self.fd);self.identity=(st.st_dev,st.st_ino)

    def collect(self):raise ValueError('selected_capture_has_no_global_collect')

"""Immutable per-job baseline receipts and all-job completion, no database writes."""
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import copy

from atomic_metadata import publish_noreplace
from baseline import _canonical
from materials import baseline_document,scopes,digest
from baseline_proof import verify as verify_execution


class BaselineStore:
    def __init__(self,root,inventory,inventory_sha256,guard,*,manifest,execution_root,allow_cancelled=False,lineage_sha256=None):
        self.path=Path(root)
        if not self.path.is_absolute()or self.path.resolve(strict=True)!=self.path or not callable(guard):
            raise ValueError('private_absolute_root_and_guard_required')
        if digest(inventory)!=inventory_sha256:raise ValueError('inventory_hash_mismatch')
        if (manifest.get('inventory_sha256')!=inventory_sha256 or manifest.get('registry_root')!=str(execution_root)
            or ((manifest.get('backend',{}).get('id')!=inventory['source_backend_id']
            or manifest.get('backend',{}).get('image')!=inventory['source_image']) and lineage_sha256 is None)
            or manifest.get('allow_cancelled')is not allow_cancelled):raise ValueError('capture_manifest_binding')
        self.manifest=copy.deepcopy(manifest);self.execution_root=Path(execution_root)
        self.lineage_sha256=lineage_sha256
        self.lineage=None
        if lineage_sha256 is not None:
            from baseline_driver import load_capture_lineage
            self.lineage=load_capture_lineage(self.path.parent,lineage_sha256,manifest,inventory)
        self.inventory,self.inventory_sha256=inventory,inventory_sha256
        self.entries=scopes(inventory,allow_cancelled=allow_cancelled);self.allow_cancelled=allow_cancelled
        self.guard=guard;self.fd=os.open(self.path,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
        st=os.fstat(self.fd);self.identity=(st.st_dev,st.st_ino)
        if st.st_mode&0o077 or st.st_uid!=os.geteuid():self.close();raise ValueError('private_directory_required')
    def close(self):
        if getattr(self,'fd',None)is not None:os.close(self.fd);self.fd=None
    def pin(self):
        st=os.stat(self.path,follow_symlinks=False)
        if (self.guard()is not True or not stat.S_ISDIR(st.st_mode)
            or(st.st_dev,st.st_ino)!=self.identity):raise ValueError('baseline_store_guard_lost')
        if self.lineage_sha256 is not None:
            from baseline_driver import load_capture_lineage
            self.lineage=load_capture_lineage(self.path.parent,self.lineage_sha256,self.manifest,self.inventory)
        return True
    def read(self,name):
        if not re.fullmatch(r'(?:job-[0-9a-f]{32}|source-baselines)\.json',name):raise ValueError('fixed_baseline_name_required')
        self.pin();fd=os.open(name,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK,dir_fd=self.fd)
        try:
            before=os.fstat(fd)
            if not stat.S_ISREG(before.st_mode)or before.st_nlink!=1 or before.st_size>1024*1024:raise ValueError('unsafe_baseline_file')
            raw=os.read(fd,1024*1024+1);after=os.fstat(fd);current=os.stat(name,dir_fd=self.fd,follow_symlinks=False)
            ident=lambda s:(s.st_dev,s.st_ino,s.st_size,s.st_mtime_ns,s.st_ctime_ns,s.st_nlink)
            if len(raw)!=before.st_size or ident(before)!=ident(after)or ident(after)!=ident(current):raise ValueError('baseline_changed')
            if self.lineage and name.startswith('job-'):
                pinned=self.lineage['retained_job_receipt_sha256'].get(name[4:-5])
                if pinned and hashlib.sha256(raw).hexdigest()!=pinned:raise ValueError('retained_receipt_raw_hash_mismatch')
            value=json.loads(raw)
            if _canonical(value)!=raw:raise ValueError('baseline_not_canonical')
            self.pin();return value
        finally:os.close(fd)
    def accept(self,entry,baseline,*,session,terminal_receipt_sha256):
        """Read back the actual retained terminal/execution chain before acceptance."""
        if entry not in self.entries:raise ValueError('undeclared_job')
        # Reuse full baseline validation with a single-entry inventory, retaining
        # actual scope and status. No row data or synthetic hash is substituted.
        one={**self.inventory,'jobs':[{**entry['scope'],'status':entry['source_status']}],
             'total_rows':entry['scope']['rows'],'rows_by_status':{entry['source_status']:entry['scope']['rows']}}
        baseline_document(one,digest(one),[baseline],allow_cancelled=self.allow_cancelled)
        execution_sha256=session.psha;request_sha256=session.request['request_sha256']
        for sha in(execution_sha256,request_sha256,terminal_receipt_sha256):
            if type(sha)is not str or not re.fullmatch('[0-9a-f]{64}',sha):raise ValueError('terminal_bound_digest_required')
        record={'format':'replenishment-source-baseline-receipt.v1','inventory_sha256':self.inventory_sha256,
            'source_status':entry['source_status'],'baseline':baseline,'execution_sha256':execution_sha256,
            'request_sha256':request_sha256,'terminal_receipt_sha256':terminal_receipt_sha256,
            'capture_manifest_sha256':digest(self.manifest),'envelope':copy.deepcopy(session.envelope),
            'nonce':session.nonce,'exec_id':session.exec_id,'command_sha256':session.command['command_sha256'],
            'read_only':True,'migration_started':False,'restore_verified':False}
        if self.lineage and entry['scope']['job_id'] in self.lineage['retained_job_receipt_sha256']:
            raise ValueError('retained_job_accept_refused')
        if verify_execution(self.execution_root,self.manifest,entry,record)is not True:
            raise ValueError('retained_terminal_lineage_unverified')
        self.pin();name='job-'+entry['scope']['job_id']+'.json';raw=_canonical(record)
        publish_noreplace(self.fd,name,raw,self.pin)
        if self.read(name)!=record:raise ValueError('baseline_receipt_readback_mismatch')
        return hashlib.sha256(raw).hexdigest()
    def validated_record(self,entry):
        if entry not in self.entries:raise ValueError('undeclared_job')
        job_id=entry['scope']['job_id'];retained=self.lineage and self.lineage['retained_job_receipt_sha256'].get(job_id)
        try:record=self.read('job-'+job_id+'.json')
        except FileNotFoundError:
            if retained:raise ValueError('retained_receipt_missing') from None
            raise
        if (record.get('inventory_sha256')!=self.inventory_sha256 or record.get('source_status')!=entry['source_status']
            or record.get('read_only')is not True or record.get('migration_started')is not False
            or record.get('restore_verified')is not False):raise ValueError('stored_baseline_binding_mismatch')
        for key in('execution_sha256','request_sha256','terminal_receipt_sha256'):
            if type(record.get(key))is not str or not re.fullmatch('[0-9a-f]{64}',record[key]):raise ValueError('stored_proof_missing')
        one={**self.inventory,'jobs':[{**entry['scope'],'status':entry['source_status']}],
             'total_rows':entry['scope']['rows'],'rows_by_status':{entry['source_status']:entry['scope']['rows']}}
        baseline_document(one,digest(one),[record['baseline']],allow_cancelled=self.allow_cancelled)
        verify_manifest=self.manifest
        if retained:
            if hashlib.sha256(_canonical(record)).hexdigest()!=retained:raise ValueError('retained_receipt_hash_mismatch')
            verify_manifest=self.lineage['origin_manifest']
        if verify_execution(self.execution_root,verify_manifest,entry,record)is not True:
            raise ValueError('stored_terminal_lineage_unverified')
        return record
    def collect(self):
        baselines=[]
        for entry in self.entries:
            record=self.validated_record(entry)
            baselines.append(record['baseline'])
        return baseline_document(self.inventory,self.inventory_sha256,baselines,allow_cancelled=self.allow_cancelled)
    def finalize(self):
        document=self.collect();raw=_canonical(document)
        try:existing=self.read('source-baselines.json')
        except FileNotFoundError:publish_noreplace(self.fd,'source-baselines.json',raw,self.pin,max_bytes=1024*1024)
        else:
            if _canonical(existing)!=raw:raise ValueError('existing_full_baseline_conflict')
            self.pin();fd=os.open('source-baselines.json',os.O_RDONLY|os.O_NOFOLLOW,dir_fd=self.fd)
            try:os.fsync(fd)
            finally:os.close(fd)
            self.pin();os.fsync(self.fd)
        if _canonical(self.read('source-baselines.json'))!=raw:raise ValueError('full_baseline_readback_mismatch')
        return digest(document)

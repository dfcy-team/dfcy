"""Existing guarded baseline transport, pinned to an independently owned worker.

The caller must bind owned_spec into its new capture manifest and proof format.
Legacy production-backend sessions and retained historical proofs are unchanged.
"""
import copy
import hashlib,json,datetime
from baseline_session import BaselineSession
from owned_worker_contract import validate_spec,validate_inspect
from owned_baseline_command import make_program
from exec_guardian import command_sha256_for_argv
from session_registry import canonical
SOURCE_LOCK_PATHS=('/var/lock/dfcy-history-source.lock',
 '/opt/saas-collab/production/.paired-daily-v1/controller.lock')

class OwnedBaselineSession(BaselineSession):
    def __init__(self,*args,owned_spec,expected_compatibility=None,schema_source=None,contract_source=None,**kwargs):
        validate_spec(owned_spec)
        locks=kwargs.get('locks')if 'locks'in kwargs else(args[5]if len(args)>5 else None)
        if locks is None or tuple(locks.paths)!=SOURCE_LOCK_PATHS:
            raise ValueError('owned_source_lock_contract_required')
        if (kwargs.get('backend_id')!=owned_spec['container_id']
            or kwargs.get('image')!=owned_spec['image']
            or kwargs.get('expected_generation')!=owned_spec['generation']):
            raise ValueError('owned_session_execution_binding_mismatch')
        self.owned_spec=copy.deepcopy(owned_spec)
        super().__init__(*args,**kwargs)
        raw=lambda v:json.dumps(v,sort_keys=True,separators=(',',':'),ensure_ascii=False,allow_nan=False).encode()
        if type(expected_compatibility)is not dict:raise ValueError('compatibility_contract_required')
        if (hashlib.sha256(raw(expected_compatibility['schema'])).hexdigest()!=owned_spec['schema_sha256']
            or hashlib.sha256(raw(expected_compatibility['code_sha256'])).hexdigest()!=owned_spec['codec_sha256']):
            raise ValueError('owned_compatibility_binding_changed')
        for name,source in (('schema_collector.py',schema_source),('compatibility_contract.py',contract_source)):
            if type(source)is not bytes or hashlib.sha256(source).hexdigest()!=owned_spec['code_sha256'].get(name):
                raise ValueError('compatibility_helper_not_pinned')
        argv=list(self.command['command'])
        argv[4]=make_program(argv[4],schema_source,contract_source,expected_compatibility)
        command_sha=command_sha256_for_argv(argv[0],argv[1:])
        self.command={**self.command,'command':argv,'command_sha256':command_sha}
        self.envelope['command_sha256']=command_sha
        self.plan=self.envelope
        self.psha=hashlib.sha256(canonical(self.envelope)).hexdigest()
        self.binding_sha=self.psha

    def _container(self):
        actual=self.engine.inspect_container(self.owned_spec['container_id'])
        validate_inspect(self.owned_spec,actual)
        return actual

    def transport_guard(self):
        # Apply the source-specific cutoff to transport admission and the actual
        # Docker start send; retain the inherited 05:00 drain for started work.
        t=datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8))).time()
        return super().transport_guard()is True and(t>=datetime.time(21,15)or t<datetime.time(4,50))

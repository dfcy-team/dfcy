"""Guarded target-baseline transport for the independently owned worker."""
import copy,hashlib,json
from baseline_session import BaselineSession
from owned_worker_contract import validate_spec,validate_inspect
from owned_baseline_command import make_program
from exec_guardian import command_sha256_for_argv
from session_registry import canonical
TARGET_LOCK_PATHS=('/var/lock/dfcy-production-deploy.lock',
 '/opt/saas-collab/production/.paired-daily-v1/controller.lock')
class OwnedTargetBaselineSession(BaselineSession):
 def __init__(self,*args,owned_spec,expected_compatibility,schema_source,contract_source,**kwargs):
  validate_spec(owned_spec)
  locks=kwargs.get('locks') if 'locks' in kwargs else (args[5] if len(args)>5 else None)
  if locks is None or tuple(locks.paths)!=TARGET_LOCK_PATHS: raise ValueError('owned_target_lock_contract_required')
  if (kwargs.get('backend_id')!=owned_spec['container_id'] or kwargs.get('image')!=owned_spec['image'] or kwargs.get('expected_generation')!=owned_spec['generation']): raise ValueError('owned_target_binding_mismatch')
  self.owned_spec=copy.deepcopy(owned_spec); super().__init__(*args,**kwargs)
  raw=lambda v:json.dumps(v,sort_keys=True,separators=(',',':'),ensure_ascii=False,allow_nan=False).encode()
  if type(expected_compatibility)is not dict: raise ValueError('compatibility_contract_required')
  if hashlib.sha256(raw(expected_compatibility['schema'])).hexdigest()!=owned_spec['schema_sha256'] or hashlib.sha256(raw(expected_compatibility['code_sha256'])).hexdigest()!=owned_spec['codec_sha256']: raise ValueError('owned_compatibility_binding_changed')
  for name,source in (('schema_collector.py',schema_source),('compatibility_contract.py',contract_source)):
   if type(source)is not bytes or hashlib.sha256(source).hexdigest()!=owned_spec['code_sha256'].get(name): raise ValueError('compatibility_helper_not_pinned')
  argv=list(self.command['command']); argv[4]=make_program(argv[4],schema_source,contract_source,expected_compatibility)
  sha=command_sha256_for_argv(argv[0],argv[1:]); self.command={**self.command,'command':argv,'command_sha256':sha}; self.envelope['command_sha256']=sha; self.plan=self.envelope; self.psha=hashlib.sha256(canonical(self.envelope)).hexdigest(); self.binding_sha=self.psha
 def _container(self):
  actual=self.engine.inspect_container(self.owned_spec['container_id']); validate_inspect(self.owned_spec,actual); return actual

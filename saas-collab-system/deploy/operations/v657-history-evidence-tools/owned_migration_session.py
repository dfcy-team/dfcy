"""Existing CAS/receipt migration session in a separately owned container."""
import copy,hashlib,json
from native_session import NativeSession
from owned_worker_contract import validate_spec,validate_inspect
from owned_migration_command import make_program,read_policy,HELPERS
from exec_guardian import command_sha256_for_argv

WRITE_LOCK_PATHS=('/var/lock/dfcy-production-deploy.lock',
 '/opt/saas-collab/production/.paired-daily-v1/controller.lock')

class OwnedMigrationSession(NativeSession):
    def __init__(self,plan,*args,owned_spec,compatibility_helpers,policy_source,**kwargs):
        validate_spec(owned_spec)
        locks=kwargs.get('locks')if 'locks'in kwargs else(args[2]if len(args)>2 else None)
        if locks is None or tuple(locks.paths)!=WRITE_LOCK_PATHS:raise ValueError('ORIGINAL_WRITE_LOCK_PAIR_REQUIRED')
        if plan['backend_id']!=owned_spec['container_id']or plan['application_image']!=owned_spec['image']:raise ValueError('OWNED_WRITE_PLAN_BINDING')
        expected=read_policy(policy_source)
        canonical=lambda v:json.dumps(v,sort_keys=True,separators=(',',':'),ensure_ascii=False,allow_nan=False).encode()
        if hashlib.sha256(canonical(expected['schema'])).hexdigest()!=owned_spec['schema_sha256']or hashlib.sha256(canonical(expected['code_sha256'])).hexdigest()!=owned_spec['codec_sha256']:raise ValueError('OWNED_WRITE_COMPATIBILITY_BINDING')
        if type(compatibility_helpers)is not dict or set(compatibility_helpers)!={n+'.py'for n in HELPERS}:raise ValueError('OWNED_WRITE_HELPER_SET')
        for name,raw in {**compatibility_helpers,'owned_write_policy.py':policy_source}.items():
            if type(raw)is not bytes or hashlib.sha256(raw).hexdigest()!=plan['code_sha256'].get(name)or plan['code_sha256'].get(name)!=owned_spec['code_sha256'].get(name):raise ValueError('OWNED_WRITE_HELPER_NOT_PINNED')
        self.owned_spec=copy.deepcopy(owned_spec)
        super().__init__(plan,*args,**kwargs)
        argv=list(self.command['command']);argv[4]=make_program(argv[4],compatibility_helpers,policy_source)
        sha=command_sha256_for_argv(argv[0],argv[1:]);self.command={**self.command,'command':argv,'command_sha256':sha};self.owned_command_sha256=sha

    def _container(self):
        actual=self.engine.inspect_container(self.owned_spec['container_id']);validate_inspect(self.owned_spec,actual);return actual

    def _gate(self):
        super()._gate()
        if command_sha256_for_argv(self.command['command'][0],self.command['command'][1:])!=self.owned_command_sha256:raise ValueError('OWNED_WRITE_COMMAND_CHANGED')

    def parent_session(self, segment, control_guard, journal_tail):
        if self.stream is None:raise ValueError('attached_stream_required')
        original_timeout=getattr(self.stream,'timeout',30)
        self.stream.timeout=120
        try:
            return super().parent_session(segment,control_guard,journal_tail)
        finally:
            self.stream.timeout=original_timeout

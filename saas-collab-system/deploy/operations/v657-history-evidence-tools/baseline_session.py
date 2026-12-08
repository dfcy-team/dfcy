"""One-shot read-only baseline exec over the native locked guardian lifecycle."""
import copy
import hashlib
import json
import re

from baseline_bootstrap import make_command
from native_session import NativeSession, NativeSessionError
from exec_guardian import command_sha256_for_argv
from session_registry import canonical
from database_guard import admission_window


class BaselineSession(NativeSession):
    """Execute one pinned baseline request; no migration plan or ParentSession."""
    def __init__(self, scope, source_status, inventory_sha256, nonce, root, locks,
                 sources, code_sha256, guardian_sources, *, backend_id, image,
                 guard, expected_generation,capture_manifest_sha256, application_files, engine=None, allow_cancelled=False):
        if set(code_sha256) != set(sources) | {n+'.py' for n in ('atomic_metadata','engine_client','exec_guardian','guardian_runtime')}:
            raise NativeSessionError('exact_code_map_required')
        command = make_command(scope, source_status, inventory_sha256, nonce,
                               sources, {n:code_sha256[n] for n in sources}, application_files=application_files,allow_cancelled=allow_cancelled)
        if type(backend_id) is not str or not re.fullmatch('[0-9a-f]{64}', backend_id):
            raise NativeSessionError('invalid_backend_id')
        if type(image) is not str or not re.fullmatch('sha256:[0-9a-f]{64}', image):
            raise NativeSessionError('invalid_image')
        if type(capture_manifest_sha256)is not str or not re.fullmatch('[0-9a-f]{64}',capture_manifest_sha256):
            raise NativeSessionError('capture_manifest_binding_required')
        if (type(expected_generation)is not list or len(expected_generation)!=3
            or type(expected_generation[0])is not str or not expected_generation[0]
            or type(expected_generation[1])is not int or expected_generation[1]<=0
            or type(expected_generation[2])is not int or expected_generation[2]<0):
            raise NativeSessionError('reviewed_generation_required')
        if set(guardian_sources) != {'atomic_metadata','engine_client','exec_guardian','guardian_runtime'}:
            raise NativeSessionError('exact_guardian_sources_required')
        for name, raw in guardian_sources.items():
            if type(raw) is not bytes or len(raw)>65536 or hashlib.sha256(raw).hexdigest()!=code_sha256.get(name+'.py'):
                raise NativeSessionError('guardian_source_not_bound')
        request = copy.deepcopy(command['request'])
        envelope = {'format':'replenishment-baseline-exec.v1','backend_id':backend_id,
                    'application_image':image,'code_sha256':dict(code_sha256),
                    'request':request,'command_sha256':command['command_sha256'],
                    'expected_generation':copy.deepcopy(expected_generation),
                    'capture_manifest_sha256':capture_manifest_sha256}
        binding_sha = hashlib.sha256(canonical(envelope)).hexdigest()
        if not callable(guard) or guard() is not True or locks.held() is not True:
            raise NativeSessionError('admission_lost')
        self.envelope = envelope
        self.request = request
        self._init_protected(envelope,binding_sha,nonce,root,locks,sources,guardian_sources,
                             command,backend_id,image,code_sha256,guard,engine)
        self.command = command
        self.progress_rows = 0
        self.stream_timeout=120

    def transport_guard(self):
        super()._gate()
        return admission_window()is True

    def _current_binding_sha(self):
        return hashlib.sha256(canonical(self.envelope)).hexdigest()

    def _gate(self):
        super()._gate()
        if self.start_attempted and not getattr(self.stream,'started',False)and admission_window()is not True:
            raise NativeSessionError('new_exec_admission_closed')
        if (command_sha256_for_argv(self.command['command'][0],self.command['command'][1:])
                != self.envelope['command_sha256'] or self.command['request'] != self.request):
            raise NativeSessionError('baseline_command_binding_lost')

    def _container(self):
        ins=super()._container()
        if [ins['State'].get('StartedAt'),ins['State'].get('Pid'),ins.get('RestartCount')]!=self.envelope['expected_generation']:
            raise NativeSessionError('reviewed_generation_changed')
        return ins

    def read_result(self):
        """Consume bounded progress/result lines once; any ambiguity poisons the attempt."""
        if self.stream is None or getattr(self, '_result_read', False):
            raise NativeSessionError('attached_stream_required_or_already_read')
        self._result_read = True
        final = None
        while True:
            raw = self.stream.readline(16384)
            if type(raw) is not bytes or len(raw)>16384 or not raw.endswith(b'\n'):
                raise NativeSessionError('baseline_frame_invalid')
            try:
                frame=json.loads(raw)
                if canonical(frame)+b'\n' != raw: raise ValueError()
            except Exception as exc: raise NativeSessionError('baseline_frame_invalid') from exc
            req=self.envelope['request']
            common={'v':1,'request_sha256':req['request_sha256'],'nonce':self.nonce}
            if frame.get('kind')=='baseline_progress':
                if set(frame)!={'v','kind','request_sha256','nonce','rows'} or any(frame.get(k)!=v for k,v in common.items()):
                    raise NativeSessionError('baseline_progress_binding')
                rows=frame['rows']
                if type(rows)is not int or rows<=self.progress_rows or rows%10 or rows>req['scope']['rows']:
                    raise NativeSessionError('baseline_progress_invalid')
                self.progress_rows=rows
                continue
            if frame.get('kind')=='baseline_failure':
                expected={'v','kind','request_sha256','nonce','phase','classification','last_completed_rows','elapsed_ms','cleanup_failed'}
                phases={'bootstrap','application','django','database','capture','cleanup'}
                classes={'deadline','scope','db','semantic','cleanup','unclassified'}
                if (set(frame)!=expected or type(frame['v'])is not int or any(frame.get(k)!=v for k,v in common.items())
                    or type(frame['phase'])is not str or frame['phase'] not in phases
                    or type(frame['classification'])is not str or frame['classification'] not in classes
                    or type(frame['cleanup_failed'])is not bool
                    or type(frame['last_completed_rows'])is not int or not self.progress_rows<=frame['last_completed_rows']<=req['scope']['rows']
                    or type(frame['elapsed_ms'])is not int or not 0<=frame['elapsed_ms']<=3600000):
                    raise NativeSessionError('baseline_failure_invalid')
                error=NativeSessionError('baseline_capture_failed');error.diagnostic=copy.deepcopy(frame);raise error
            if frame.get('kind')!='baseline_result' or final is not None:
                raise NativeSessionError('baseline_result_missing_or_duplicate')
            expected={'v','kind','request_sha256','nonce','inventory_sha256','source_status','baseline','read_only','database_changed'}
            if set(frame)!=expected or any(frame.get(k)!=v for k,v in common.items()):
                raise NativeSessionError('baseline_result_binding')
            base=frame['baseline'];scope=req['scope']
            if (frame['inventory_sha256']!=req['inventory_sha256'] or frame['source_status']!=req['source_status']
                or frame['read_only'] is not True or frame['database_changed'] is not False
                or type(base)is not dict or set(base)!={'scope','rows','primary_keys_sha256','immutable_sha256','semantic_sha256'}
                or base['scope']!=scope or type(base['rows'])is not int or base['rows']!=scope['rows']
                or any(type(base[k])is not str or not re.fullmatch('[0-9a-f]{64}',base[k])
                       for k in ('primary_keys_sha256','immutable_sha256','semantic_sha256'))):
                raise NativeSessionError('baseline_result_invalid')
            final=copy.deepcopy(frame)
            # Result is terminal: do not issue another stream read that could hide trailing data.
            return final

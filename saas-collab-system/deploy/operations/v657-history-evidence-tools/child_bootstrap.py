"""Build a bounded, plan-bound in-memory child command; does not start an exec."""
import base64
import hashlib
import json
import re
import zlib

from controller import validate_plan
from exec_guardian import command_sha256_for_argv

ORDER = ('selective_transform','batch','django_ops','controller','audit_segment',
         'receipt_channel','pipe_input','database_guard','child_runtime')
MAX_PAYLOAD = 512 * 1024
MAX_ARGUMENT = 96 * 1024

PROGRAM = r'''
import base64,hashlib,json,os,sys,types,zlib
try:
 if os.environ.get('DJANGO_SETTINGS_MODULE')!='cloud_prod_settings':raise ValueError('production_settings_required')
 compressed=base64.b64decode(sys.argv[1],validate=True)
 decoder=zlib.decompressobj();raw=decoder.decompress(compressed,524289)
 if len(raw)>524288 or not decoder.eof or decoder.unused_data or decoder.unconsumed_tail:raise ValueError('payload_bound')
 if hashlib.sha256(raw).hexdigest()!=sys.argv[2]:raise ValueError('payload_identity')
 payload=json.loads(raw)
 if type(payload)is not dict or set(payload)!={'plan','nonce','sources'}:raise ValueError('payload_shape')
 order=('selective_transform','batch','django_ops','controller','audit_segment','receipt_channel','pipe_input','database_guard','child_runtime')
 if type(payload['sources'])is not dict or set(payload['sources'])!={n+'.py'for n in order}:raise ValueError('source_set')
 captured={}
 for name in order:
  source=base64.b64decode(payload['sources'][name+'.py'],validate=True)
  if len(source)>65536 or hashlib.sha256(source).hexdigest()!=payload['plan']['code_sha256'][name+'.py']:raise ValueError('source_identity')
  if name in sys.modules:raise ValueError('module_collision')
  captured[name]=source
 # Compile only previously captured and verified bytes; no path/pyc imports.
 for name in order:
  module=types.ModuleType(name);module.__file__='<approved-child>/'+name+'.py';sys.modules[name]=module
  exec(compile(captured[name],module.__file__,'exec'),module.__dict__)
 sys.path.insert(0,'/app')
 sys.stdout=sys.stderr  # Only explicit fd1 protocol writes reach the parent.
 import django
 django.setup()
 reader=sys.modules['pipe_input'].PipeInput(0)
 result=sys.modules['child_runtime'].run_session(payload['plan'],payload['nonce'],reader,
     lambda data:os.write(1,data),lambda:None)
 if type(result)is not dict or type(result.get('exit_code'))is not int:raise ValueError('child_result')
 sys.exit(result['exit_code'])
except SystemExit:
 raise
except BaseException:
 os.write(2,b'CHILD_BOOTSTRAP_FAILED\n')
 sys.exit(2)
'''


def make_command(plan, session_nonce, sources):
    validate_plan(plan)
    if type(session_nonce) is not str or not re.fullmatch('[0-9a-f]{64}', session_nonce):
        raise ValueError('invalid_session_nonce')
    if type(sources) is not dict or set(sources) != {name+'.py' for name in ORDER}:
        raise ValueError('exact_child_sources_required')
    encoded = {}
    for name, source in sources.items():
        if type(source) is not bytes or len(source) > 65536:
            raise ValueError('child_source_bound')
        if hashlib.sha256(source).hexdigest() != plan['code_sha256'].get(name):
            raise ValueError('child_source_not_bound_to_plan')
        encoded[name] = base64.b64encode(source).decode('ascii')
    raw = json.dumps({'plan':plan,'nonce':session_nonce,'sources':encoded},
        sort_keys=True,separators=(',', ':'),allow_nan=False).encode()
    if len(raw) > MAX_PAYLOAD:
        raise ValueError('child_payload_bound')
    argument = base64.b64encode(zlib.compress(raw,9)).decode('ascii')
    if len(argument) > MAX_ARGUMENT:
        raise ValueError('child_command_argument_bound')
    command = ['python','-I','-B','-c',PROGRAM,argument,hashlib.sha256(raw).hexdigest()]
    return {'command':command,'payload_sha256':hashlib.sha256(raw).hexdigest(),
        'command_sha256':command_sha256_for_argv(command[0],command[1:]),
        'payload_bytes':len(raw),'required_settings_module':'cloud_prod_settings',
        'exec_started':False}

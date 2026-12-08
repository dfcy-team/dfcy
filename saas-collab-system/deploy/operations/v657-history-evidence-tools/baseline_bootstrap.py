"""Pinned one-job, read-only baseline command. Does not create or start an exec."""
import base64
import hashlib
import json
import re
import zlib
from batch import _validate_scope
from exec_guardian import command_sha256_for_argv

ORDER=('selective_transform','batch','django_ops','baseline','baseline_django','database_guard','pipe_input')
PROGRAM=r'''
import base64,datetime,hashlib,json,os,pathlib,signal,stat,sys,time,types,zlib
from zoneinfo import ZoneInfo
connection=None;guard=None;result=None;code=2;phase='bootstrap';started=time.monotonic();last_rows=0;request=None;request_verified=False;failure_class='unclassified';cleanup_failed=False;failure_phase='bootstrap';primary_failed=False
def emit(value):
 raw=json.dumps(value,sort_keys=True,separators=(',',':'),allow_nan=False).encode()+b'\n'
 if len(raw)>16384:raise ValueError('metadata_frame_bound')
 view=memoryview(raw)
 while view:
  n=os.write(1,view)
  if n<=0:raise OSError('metadata_write_failed')
  view=view[n:]

try:
 phase='bootstrap'
 if os.environ.get('DJANGO_SETTINGS_MODULE')!='cloud_prod_settings':raise ValueError('production_settings_required')
 now=datetime.datetime.now(ZoneInfo('Asia/Shanghai'))
 end=datetime.datetime.combine(now.date()+datetime.timedelta(days=now.hour>=20),datetime.time(5),tzinfo=now.tzinfo)
 remaining=min(900,(end-now).total_seconds())
 if remaining<=0:raise ValueError('baseline_window_closed')
 os.nice(10);deadline=time.monotonic()+remaining;signal.alarm(max(1,min(90,int(remaining))))
 compressed=base64.b64decode(sys.argv[1],validate=True);decoder=zlib.decompressobj()
 raw=decoder.decompress(compressed,524289)
 if len(raw)>524288 or not decoder.eof or decoder.unused_data or decoder.unconsumed_tail:raise ValueError('payload_bound')
 if hashlib.sha256(raw).hexdigest()!=sys.argv[2]:raise ValueError('payload_identity')
 payload=json.loads(raw)
 if type(payload)is not dict or set(payload)!={'request','sources'}:raise ValueError('payload_shape')
 request=payload['request'];order=('selective_transform','batch','django_ops','baseline','baseline_django','database_guard','pipe_input')
 if (type(request)is not dict or type(request.get('request_sha256'))is not str or len(request['request_sha256'])!=64
     or type(request.get('nonce'))is not str or len(request['nonce'])!=64
     or any(c not in '0123456789abcdef'for c in request['nonce'])):raise ValueError('request_binding')
 canonical=lambda v:json.dumps(v,sort_keys=True,separators=(',',':'),allow_nan=False).encode()
 identity=dict(request);claimed=identity.pop('request_sha256')
 if hashlib.sha256(canonical(identity)).hexdigest()!=claimed:raise ValueError('request_binding')
 request_verified=True
 if set(payload['sources'])!={n+'.py'for n in order}:raise ValueError('source_set')
 captured={}
 for name in order:
  source=base64.b64decode(payload['sources'][name+'.py'],validate=True)
  if len(source)>65536 or hashlib.sha256(source).hexdigest()!=request['code_sha256'][name+'.py']:raise ValueError('source_identity')
  if name in sys.modules:raise ValueError('module_collision')
  captured[name]=source
 for name in order:
  module=types.ModuleType(name);module.__file__='<baseline-request>/'+name+'.py';sys.modules[name]=module
  exec(compile(captured[name],module.__file__,'exec'),module.__dict__)
 def verify_application_files():
  if sys.modules['database_guard'].night_window()is not True or time.monotonic()>=deadline:raise ValueError('baseline_window_closed')
  for name,expected in request['application_files'].items():
   p=pathlib.Path('/app')/name
   if p.resolve(strict=True)!=p:raise ValueError('application_path_changed')
   before=p.stat()
   if not stat.S_ISREG(before.st_mode)or before.st_size>1024**2:raise ValueError('application_file_invalid')
   raw=p.read_bytes();after=p.stat()
   identity=lambda s:(s.st_dev,s.st_ino,s.st_size,s.st_mtime_ns,s.st_ctime_ns)
   if identity(before)!=identity(after)or hashlib.sha256(raw).hexdigest()!=expected:raise ValueError('application_code_changed')
 phase='application';verify_application_files()
 sys.path.insert(0,'/app');sys.stdout=sys.stderr
 import django
 phase='django';django.setup()
 from django.db import connections,transaction
 phase='database'
 connection=connections['default'];reader=sys.modules['pipe_input'].PipeInput(0)
 guard=sys.modules['database_guard'].DatabaseGuard(connection,pipe_alive=reader.alive)
 window=sys.modules['database_guard'].night_window
 if sys.modules['database_guard'].admission_window()is not True or guard.acquire()is not True:raise ValueError('baseline_admission_closed')
 with connection.cursor()as cursor:
  cursor.execute('SET SESSION MAX_EXECUTION_TIME=5000')
  cursor.execute('SET TRANSACTION READ ONLY')
 def forbidden(*args,**kwargs):raise ValueError('readonly_baseline_cannot_mutate')
 with transaction.atomic():
  phase='capture';ops=sys.modules['django_ops'].DjangoOps(request['scope'],held=guard.held,window_open=window,
    record_intent=forbidden,record_receipt=forbidden,allow_cancelled=request['source_status']=='cancelled',expected_status=request['source_status'])
  adapter=sys.modules['baseline_django'].DjangoBaseline(ops)
  def rows():
   global last_rows
   count=0
   for row in adapter.rows():
    yield row
    count+=1
    last_rows=count
    if count%10==0:
     remaining=deadline-time.monotonic()
     if remaining<=0:raise TimeoutError('baseline_deadline')
     signal.alarm(max(1,min(90,int(remaining))))
     emit({'v':1,'kind':'baseline_progress','request_sha256':request['request_sha256'],
       'nonce':request['nonce'],'rows':count})
  baseline=sys.modules['baseline'].build_baseline(request['scope'],rows(),semantic_reader=adapter.semantic_reader)
  if guard.held()is not True or reader.alive()is not True:raise ValueError('baseline_owner_lost')
 verify_application_files()
 result={'v':1,'kind':'baseline_result','request_sha256':request['request_sha256'],'nonce':request['nonce'],
   'inventory_sha256':request['inventory_sha256'],'source_status':request['source_status'],
   'baseline':baseline,'read_only':True,'database_changed':False}
 code=0
except BaseException as error:
 primary_failed=True
 failure_phase=phase
 failure_class=('deadline' if isinstance(error,TimeoutError) or str(error)=='baseline_window_closed' else
   'scope' if str(error)=='exact scope count/min/max mismatch' else 'db' if phase=='database' else 'unclassified')
 os.write(2,b'BASELINE_CAPTURE_FAILED\n');code=2
finally:
 phase='cleanup'
 if guard is not None:
  try:
   if guard.release()is not True:code=2;cleanup_failed=True
  except BaseException:code=2;cleanup_failed=True
 if connection is not None:
  try:connection.close()
  except BaseException:code=2;cleanup_failed=True
 signal.alarm(0)
if code==0:emit(result)
elif request_verified:
 emit({'v':1,'kind':'baseline_failure','request_sha256':request['request_sha256'],'nonce':request['nonce'],
   'phase':'cleanup' if cleanup_failed and not primary_failed else failure_phase,
   'classification':'cleanup' if cleanup_failed and not primary_failed else failure_class,'last_completed_rows':last_rows,'cleanup_failed':cleanup_failed,
   'elapsed_ms':max(0,min(3600000,int((time.monotonic()-started)*1000)))})
sys.exit(code)
'''


def make_command(scope,source_status,inventory_sha256,nonce,sources,code_sha256,*,application_files,allow_cancelled=False):
    _validate_scope(scope)
    if type(allow_cancelled)is not bool:raise ValueError('cancelled_decision_required')
    if source_status not in('completed','expired','cancelled')or(source_status=='cancelled'and not allow_cancelled):
        raise ValueError('ineligible_job')
    for value in(inventory_sha256,nonce):
        if type(value)is not str or not re.fullmatch('[0-9a-f]{64}',value):raise ValueError('invalid_request_binding')
    if type(sources)is not dict or set(sources)!={n+'.py'for n in ORDER}:raise ValueError('exact_sources_required')
    if type(code_sha256)is not dict or set(code_sha256)!=set(sources):raise ValueError('exact_code_map_required')
    for name,raw in sources.items():
        if type(raw)is not bytes or len(raw)>65536 or hashlib.sha256(raw).hexdigest()!=code_sha256[name]:
            raise ValueError('source_hash_mismatch')
    if (type(application_files)is not dict or len(application_files)!=8
        or any(type(n)is not str or not re.fullmatch(r'apps/[A-Za-z0-9_/]+\.py',n)
               or any(p in ('','..','.')for p in n.split('/'))
               or type(h)is not str or not re.fullmatch('[0-9a-f]{64}',h)
               for n,h in application_files.items())):raise ValueError('application_code_map_required')
    request={'format':'replenishment-baseline-request.v1','scope':dict(scope),'source_status':source_status,
        'inventory_sha256':inventory_sha256,'nonce':nonce,'code_sha256':dict(code_sha256),
        'application_files':dict(application_files)}
    canonical=lambda v:json.dumps(v,sort_keys=True,separators=(',',':'),allow_nan=False).encode()
    request_sha=hashlib.sha256(canonical(request)).hexdigest();request['request_sha256']=request_sha
    raw=canonical({'request':request,'sources':{n:base64.b64encode(v).decode()for n,v in sources.items()}})
    if len(raw)>524288:raise ValueError('payload_bound')
    argument=base64.b64encode(zlib.compress(raw,9)).decode()
    if len(argument)>98304:raise ValueError('argument_bound')
    command=['python','-I','-B','-c',PROGRAM,argument,hashlib.sha256(raw).hexdigest()]
    return {'command':command,'command_sha256':command_sha256_for_argv(command[0],command[1:]),
        'request':request,'exec_started':False,'read_only':True}

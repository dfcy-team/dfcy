"""Bind compatibility metadata locks to the existing bounded migration child."""
import ast,base64,hashlib,json
from compatibility_contract import compare_contract

HELPERS=('compatibility_contract','schema_collector','owned_write_schema_guard')

def read_policy(raw):
    if type(raw)is not bytes or not 0<len(raw)<=65536:raise ValueError('POLICY_BOUND')
    tree=ast.parse(raw)
    if len(tree.body)!=1 or not isinstance(tree.body[0],ast.Assign):raise ValueError('POLICY_LITERAL_REQUIRED')
    node=tree.body[0]
    if len(node.targets)!=1 or not isinstance(node.targets[0],ast.Name)or node.targets[0].id!='EXPECTED':raise ValueError('POLICY_LITERAL_REQUIRED')
    expected=ast.literal_eval(node.value)
    if compare_contract(expected,expected)['status']!='compatible':raise ValueError('POLICY_CONTRACT_INVALID')
    return expected

def make_program(base_program,helpers,policy_source):
    expected=read_policy(policy_source)
    if type(helpers)is not dict or set(helpers)!={n+'.py'for n in HELPERS}:raise ValueError('HELPER_SET')
    marker=" reader=sys.modules['pipe_input'].PipeInput(0)"
    call=" result=sys.modules['child_runtime'].run_session(payload['plan'],payload['nonce'],reader,\n     lambda data:os.write(1,data),lambda:None)"
    if type(base_program)is not str or base_program.count(marker)!=1 or base_program.count(call)!=1:raise ValueError('MIGRATION_PROGRAM_SHAPE_CHANGED')
    setup=''
    for name in HELPERS:
        raw=helpers[name+'.py']
        if type(raw)is not bytes or not 0<len(raw)<=65536:raise ValueError('HELPER_BOUND')
        setup+=(" _helper_raw=base64.b64decode("+repr(base64.b64encode(raw).decode())+",validate=True)\n"
                " if hashlib.sha256(_helper_raw).hexdigest()!=payload['plan']['code_sha256'].get("+repr(name+'.py')+"):raise ValueError('owned_helper_not_plan_bound')\n"
                " if "+repr(name)+" in sys.modules:raise ValueError('owned_helper_collision')\n"
                " _helper=types.ModuleType("+repr(name)+");sys.modules["+repr(name)+"]=_helper\n"
                " exec(compile(_helper_raw,"+repr(name)+",'exec'),_helper.__dict__)\n")
    setup+=(" _policy_raw=base64.b64decode("+repr(base64.b64encode(policy_source).decode())+",validate=True)\n"
            " if hashlib.sha256(_policy_raw).hexdigest()!=payload['plan']['code_sha256'].get('owned_write_policy.py'):raise ValueError('owned_policy_not_plan_bound')\n"
            " _expected=json.loads("+repr(json.dumps(expected,sort_keys=True,separators=(',',':'),ensure_ascii=False,allow_nan=False))+")\n")
    setup+=""" import pathlib,stat,time
 from django.db import connections
 from django.conf import settings
 def _owned_code_reader():
  out={}
  for name in _expected['code_sha256']:
   p=pathlib.Path('/app')/name
   if p.resolve(strict=True)!=p or not stat.S_ISREG(p.stat().st_mode)or p.stat().st_size>1048576:raise ValueError('owned_code_path')
   out[name]=hashlib.sha256(p.read_bytes()).hexdigest()
  return out
 def _owned_alias_reader():return {name:getattr(settings,name,None)for name in _expected['aliases']}
"""
    guarded=""" _owned_write=connections['default'];_owned_alias='_dfcy_history_schema_guard'
 _owned_schema=_owned_write.copy(alias=_owned_alias);connections[_owned_alias]=_owned_schema
 _owned_metadata_state={'cleanup':False,'deadline':time.monotonic()+60,'lease':None}
 def _owned_metadata_alive():
  state=_owned_metadata_state
  if time.monotonic()>=state['deadline']:return False
  if state['lease']is not None and state['lease'].held()is not True:return False
  return state['cleanup']is True or reader.alive()is True
 try:
  with sys.modules['owned_write_schema_guard'].guarded_schema(schema_connection=_owned_schema,
      write_connection=_owned_write,expected=_expected,guard=_owned_metadata_alive,
      code_reader=_owned_code_reader,alias_reader=_owned_alias_reader):
   _owned_lease=sys.modules['owned_write_schema_guard'].SchemaLease(_owned_schema)
   _owned_metadata_state['lease']=_owned_lease
   def _owned_guard_factory(connection,*,pipe_alive):
    base=sys.modules['database_guard'].DatabaseGuard(connection,pipe_alive=pipe_alive)
    return sys.modules['owned_write_schema_guard'].CombinedGuard(base,_owned_lease)
   try:
    with sys.modules['owned_write_schema_guard'].bounded_owned_close(_owned_write,5):
     result=sys.modules['child_runtime'].run_session(payload['plan'],payload['nonce'],reader,
         lambda data:os.write(1,data),lambda:None,guard_factory=_owned_guard_factory)
   finally:
    # No further writes follow run_session. Its normal idle drain can poison the
    # reader; metadata cleanup has its own bounded budget and pinned DB lease.
    _owned_metadata_state['cleanup']=True
    _owned_metadata_state['deadline']=time.monotonic()+60
 finally:
  del connections[_owned_alias]
"""
    program=base_program.replace(marker,setup+marker).replace(call,guarded.rstrip())
    if len(program.encode())>120000:raise ValueError('OWNED_MIGRATION_ARG_BOUND')
    compile(program,'owned-migration-child','exec')
    return program

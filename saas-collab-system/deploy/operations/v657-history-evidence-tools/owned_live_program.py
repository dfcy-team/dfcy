"""Read public codec/settings metadata for the current production backend role.

Resolve the role afresh for each segment, then keep that observed identity for
the segment while the original deployment lock is held. Never export Env.
"""
import json,re,subprocess

def identity(value):
    state=value.get('State',{});labels=value.get('Config',{}).get('Labels',{})or{}
    if value.get('Name')!='/production-backend-1'or state.get('Running')is not True or state.get('Health',{}).get('Status')!='healthy'or labels.get('com.docker.compose.service')!='backend' or type(labels.get('com.docker.compose.project'))is not str or re.fullmatch('[A-Za-z0-9_-]{1,64}',labels['com.docker.compose.project'])is None:raise ValueError('HEALTHY_PRODUCTION_BACKEND_ROLE_REQUIRED')
    result=dict(id=value.get('Id'),image=value.get('Image'),generation=[state.get('StartedAt'),state.get('Pid'),value.get('RestartCount')],project=labels['com.docker.compose.project'])
    if type(result['id'])is not str or re.fullmatch('[0-9a-f]{64}',result['id'])is None or type(result['image'])is not str or re.fullmatch('sha256:[0-9a-f]{64}',result['image'])is None or type(result['generation'][0])is not str or type(result['generation'][1])is not int or result['generation'][1]<=0 or type(result['generation'][2])is not int or result['generation'][2]<0:raise ValueError('PRODUCTION_BACKEND_IDENTITY_INVALID')
    return result

def current_program(expected,engine,guard,*,runner=subprocess.run):
    from compatibility_contract import compare_contract,CODE_PATHS,ALIASES
    if compare_contract(expected,expected)['status']!='compatible'or guard()is not True:raise ValueError('COMPATIBILITY_GUARD_REQUIRED')
    before=identity(engine.inspect_container('production-backend-1'))
    program='''import hashlib,json,pathlib,signal,stat,sys
signal.alarm(20);sys.path.insert(0,'/app')
import cloud_prod_settings as settings
paths=PATHS
result={}
for name in paths:
 p=pathlib.Path('/app')/name
 if p.resolve(strict=True)!=p or not stat.S_ISREG(p.stat().st_mode)or p.stat().st_size>1048576:raise ValueError('PUBLIC_CODEC_PATH_INVALID')
 result[name]=hashlib.sha256(p.read_bytes()).hexdigest()
database=settings.DATABASES['default']
print(json.dumps(dict(code_sha256=result,aliases={k:getattr(settings,k,None)for k in ALIASES},database_route_matches=database.get('HOST')=='10.20.20.226'and database.get('NAME')=='saas_collab_production'),sort_keys=True))
'''.replace('paths=PATHS','paths='+repr(list(CODE_PATHS))).replace('for k in ALIASES','for k in '+repr(list(ALIASES)))
    compile(program,'<current-public-program-metadata>','exec')
    result=runner(['docker','exec',before['id'],'python','-I','-B','-c',program],capture_output=True,text=True,timeout=25)
    if result.returncode!=0:raise ValueError('CURRENT_PROGRAM_METADATA_UNAVAILABLE')
    if len(result.stdout.encode('utf8'))>16384:raise ValueError('PUBLIC_METADATA_BOUND')
    metadata=json.loads(result.stdout)
    if type(metadata)is not dict or set(metadata)!={'code_sha256','aliases','database_route_matches'}or metadata['database_route_matches']is not True or metadata['code_sha256']!=expected['code_sha256']or metadata['aliases']!=expected['aliases']:raise ValueError('CURRENT_PROGRAM_INCOMPATIBLE')
    if guard()is not True or identity(engine.inspect_container('production-backend-1'))!=before:raise ValueError('PRODUCTION_ROLE_CHANGED_DURING_CHECK')
    return before

def still_current(engine,snapshot):
    try:return identity(engine.inspect_container('production-backend-1'))==snapshot
    except Exception:return False

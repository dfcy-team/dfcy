"""Version-specific execution engine. Reviewed runtime binding is mandatory."""
import argparse,fcntl,hashlib,json,os,pathlib,subprocess,time,signal,sys,shutil
P=pathlib.Path
sys.path.insert(0,str(P(__file__).resolve().parent))
import v656_state as state656
import v656_backup as backup656
import v656_images as images656
import v656_data_readonly as data656
PARENT='0f02d918cde6d6bce4ea02e04ca8eb5a2eb6dde5'
SOURCE='84bd0f9a01e8f0e484625b0fe0ec5014e7deee14'
FRONTEND_NOTES_SHA256='4c2d28dd3914706dad3e1b10a7c9d8e0dc058ae1870713ecb0282ae8391dd009'
NEW=['celery-public-inventory','celery-inventory-notifications','celery-sales-export']
PARENT_APPS={'backend','frontend','celery','celery-background','celery-beat','celery-video','celery-credentials','celery-realtime-board','celery-control','celery-history','celery-finance-summary','celery-warehouse-fees','celery-inventory-reports'}

def sha(path):
 with P(path).open('rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()
def run(args,timeout=600,**kw):
 if 'env'in kw:kw['env']={**os.environ,**kw['env']}
 return subprocess.check_output(args,timeout=timeout,stderr=subprocess.DEVNULL,**kw)
def inspect(name):return json.loads(run(['docker','inspect',name],30))[0]
def confirm_migration_absent(c):
 if type(c.get('official_run'))is not int or c['official_run']<=0:raise RuntimeError('migration run contract')
 name=c['migration_container']
 expected=f"saas-v656-migrate-{c['official_run']}"
 if name!=expected:raise RuntimeError('migration name contract')
 q=subprocess.run(['docker','inspect',name],capture_output=True,timeout=30)
 if q.returncode==0 or q.stdout.strip()!=b'[]':raise RuntimeError('migration name not confirmed absent')
 try:err=q.stderr.decode('utf-8','strict').strip().casefold()
 except UnicodeDecodeError:raise RuntimeError('migration absence diagnostic encoding')
 allowed={f'error: no such object: {name}'.casefold(),f'error response from daemon: no such container: {name}'.casefold()}
 if q.returncode!=1 or err not in allowed:raise RuntimeError('migration name not confirmed absent')
 return True
def publish(path,value):
 state656.write(path,json.dumps(value,sort_keys=True).encode())
def validate_registry_identity(manifest,binding):
 user=manifest.get('registry_user')
 if not isinstance(user,str) or images656.USER.fullmatch(user)is None:raise ValueError('registry user contract')
 if binding.get('registry_user')!=user:raise ValueError('registry user binding mismatch')
 return user
def identity(x):
 canon=lambda v:hashlib.sha256(json.dumps(v,sort_keys=True,separators=(',',':')).encode()).hexdigest()
 return dict(cid=x['Id'],image=x['Image'],started_at=x['State']['StartedAt'],pid=x['State']['Pid'],config=canon(x['Config']),host=canon(x['HostConfig']),mounts=canon(sorted(x['Mounts'],key=lambda m:m['Destination'])))
def load(path,expected):
 if sys.flags.optimize or not __debug__:raise RuntimeError('optimized runtime forbidden')
 if not P(path).is_absolute() or P(path).resolve()!=P(path) or sha(path)!=expected:raise ValueError('binding identity')
 c=json.loads(P(path).read_bytes())
 if c['status']!='REVIEWED_READY_FOR_SINGLE_OFFICIAL_RUN' or c['source']!=SOURCE or c['parent']!=PARENT:raise ValueError('reviewed release binding')
 if c['included_versions']!=list(range(630,657)) or len(c['baseline_roles'])!=17 or len(c['app_services'])!=16 or len(c['parent_app_services'])!=13 or c['new_services']!=NEW:raise ValueError('role/scope contract')
 if type(c['official_run'])is not int or c['official_run']<=0 or c['attempt']!=1:raise ValueError('THISrun identity')
 if sha(c['manifest_path'])!=c['manifest_sha256']:raise ValueError('original manifest bytes')
 manifest=json.loads(P(c['manifest_path']).read_bytes())
 validate_registry_identity(manifest,c)
 for role in ('backend','frontend'):
  images656.oci_identity(c,role)
  if manifest.get(role+'_image_manifest_id')!=c['candidate_platform_images'][role]:raise ValueError('manifest platform identity')
  for field,key in [('oci_index','index_b64'),('oci_manifest','manifest_b64')]:
   if manifest.get(role+'_'+field)!=c['oci_image_proofs'][role][key]:raise ValueError('manifest OCI proof binding')
 for key in ('candidate_config_images','candidate_platform_images'):
  if set(c[key])!=set(c['app_services']):raise ValueError('complete OCI role coverage')
  for service in c['app_services']:
   if c[key][service]!=c[key]['frontend' if service=='frontend' else 'backend']:raise ValueError('OCI role assignment')

 required={'repository':'dfcy-team/dfcy','git_sha':SOURCE,'source_tree':'5b91dad36c48bb5497659afde984781c9528e18f','parent_sha':PARENT,'official_run_id':c['official_run'],'attempt':1,'controller_sha':c['control_sha'],'included_versions':list(range(630,657)),'migration_sha256':c['migration_sha256'],'backend_image':c['candidate_refs']['backend'],'frontend_image':c['candidate_refs']['frontend'],'backend_image_id':c['candidate_config_images']['backend'],'frontend_image_id':c['candidate_config_images']['frontend'],'redis_image':c['redis_ref']}
 if any(manifest.get(k)!=v for k,v in required.items()):raise ValueError('THISrun manifest fields')
 if manifest.get('frontend_release_version')!='2.44.656' or manifest.get('frontend_release_notes_sha256')!=FRONTEND_NOTES_SHA256 or manifest.get('frontend_release_metadata_control_sha')!=c['control_sha']:raise ValueError('exact frontend release metadata')
 for service in ('backend','frontend'):
  if not c['candidate_refs'][service].startswith('ghcr.io/dfcy-team/dfcy/saas-collab-'+service+'@sha256:'):raise ValueError('approved image repository')
 if c['redis_ref']!='redis@sha256:6ab0b6e7381779332f97b8ca76193e45b0756f38d4c0dcda72dbb3c32061ab99':raise ValueError('protected Redis digest')
 if c['project']!='application' or set(c['parent_app_services'])!=PARENT_APPS or set(c['app_services'])!=PARENT_APPS|set(NEW):raise ValueError('exact application service allowlist')
 if set(c['candidate_images'])!=set(c['app_services']) or set(c['parent_images'])!=PARENT_APPS:raise ValueError('complete role image coverage')
 for prefix,services in [('candidate',c['app_services']),('parent',c['parent_app_services'])]:
  for service in services:
   role='frontend'if service=='frontend'else'backend'
   if c[prefix+'_refs'][service]!=c[prefix+'_refs'][role] or c[prefix+'_images'][service]!=c[prefix+'_images'][role]:raise ValueError('backend/frontend role image assignment')
 migration_map=c.get('migration_files_sha256',{})
 if len(migration_map)!=613 or hashlib.sha256(json.dumps(migration_map,sort_keys=True,separators=(',',':')).encode()).hexdigest()!='41dac865687d2bc9b284fe860dccbda8d1b98a3c9108f3910542c47c049c5c0c':raise ValueError('frozen complete migration map required')
 if c['migration_sha256']!='ed671644327ff072aebc6b66e779f29400f350454bb584272611675bfe326fc1':raise ValueError('frozen migration tree fingerprint')
 if c['source']!=SOURCE or c['parent_env_file']==c['env_file']:raise ValueError('distinct parent/candidate environments required')
 if c['minimum_free_bytes']<22*1024**3 or c['minimum_mem_bytes']<6*1024**3:raise ValueError('release resource floors')
 if len(c['protected_roles'])!=4 or not set(c['protected_roles'])<=set(c['baseline_roles']):raise ValueError('protected contract')
 if len(c['compose_files'])!=98 or len(c['parent_compose_files'])!=96 or c['compose_files'][:-3]!=c['parent_compose_files'][:-1]:raise ValueError('preserved95 + additive overlays + persistent image pins')
 if [P(x).name for x in c['compose_files'][-3:]]!=['production-inventory-v656.yml','production-sales-exports-v656.yml','production-images-v656.json'] or P(c['parent_compose_files'][-1]).name!='production-parent-images-v629.json':raise ValueError('frozen artifact/rollback image overlays')
 for path,h in c['files'].items():
  if P(path).resolve()!=P(path) or sha(path)!=h:raise ValueError('runtime file drift')
 for path,h in c['proof_files'].items():
  if sha(path)!=h:raise ValueError('proof bytes')
 mandatory={c['ci_proof'],c['restore_proof'],c['restore_exit_proof']}|{v['path']for v in c['data_inputs'].values()}
 if not mandatory<=set(c['proof_files']):raise ValueError('mandatory proof pin coverage')
 code_root=P(__file__).resolve().parent
 helpers={'v656_runtime.py','v656_state.py','v656_backup.py','v656_images.py','v656_data_readonly.py','v656_request.py','v656_service.py'}
 if not {str(code_root/name)for name in helpers}<=set(c['files']):raise ValueError('complete installed execution helper pins')
 if set(c['parent_commands'])!=PARENT_APPS or set(c['candidate_commands'])!=PARENT_APPS|set(NEW):raise ValueError('complete process command coverage')
 ci=json.loads(P(c['ci_proof']).read_bytes())
 if ci['source_sha']!=SOURCE or ci['runs']!=[47481140414,47481143901] or ci['status']!='PASS':raise ValueError('exact source CI')
 proof=json.loads(P(c['restore_proof']).read_bytes())
 if proof['status']!='PASS' or proof['source']!=SOURCE or proof['proof']['tables']!=465 or proof['proof']['migration_nodes']!=601:raise ValueError('actual isolated restore')
 exitproof=json.loads(P(c['restore_exit_proof']).read_bytes())
 if exitproof['accepted']is not True or exitproof['exec_main_code']!=1 or exitproof['exec_main_status']!=0 or exitproof['terminal_sha256']!=sha(c['restore_proof']):raise ValueError('isolated original invocation exit0 proof')
 if set(c['data_inputs'])!={'reference_before','reference_after','inventory','effects','delta','history'}:raise ValueError('production comparison input coverage')
 return c
def compose(c,parent=False):
 a=['docker','compose','--project-name',c['project'],'--project-directory',c['project_dir'],'--env-file',c['parent_env_file']if parent else c['env_file']]
 for p in c['parent_compose_files']if parent else c['compose_files']:a+=['-f',p]
 return a
def protected(c):
 for n in c['protected_roles']:
  if identity(inspect(n))!=c['baseline_roles'][n]:raise RuntimeError('protected role drift')
def baseline(c):
 for n,v in c['baseline_roles'].items():
  if identity(inspect(n))!=v:raise RuntimeError('parent runtime drift')
 current=json.loads(state656.private_read(c['current_metadata']))
 if sha(c['current_metadata'])!=c['current_metadata_sha256']:raise RuntimeError('formal parent metadata bytes changed')
 if current['release_sha']!=PARENT:raise RuntimeError('formal parent changed')

def live_admission(c):
 baseline(c);protected(c)
 for path,digest in c['protected_files'].items():
  if sha(path)!=digest:raise RuntimeError('protected file drift before switch')
 free=shutil.disk_usage(c['operation_root']).free
 memory=int(next(x.split()[1]for x in P('/proc/meminfo').read_text().splitlines()if x.startswith('MemAvailable:')))*1024
 if free<c['minimum_free_bytes'] or memory<c['minimum_mem_bytes']:raise RuntimeError('fresh release resources insufficient')
 return {'root_available_bytes':free,'memory_available_bytes':memory,'official_run_id':c['official_run'],'control_sha':c['control_sha'],'manifest_sha256':c['manifest_sha256']}
def health(c,parent=False):
 protected(c)
 services=c['parent_app_services']if parent else c['app_services']
 for service in services:
  cid=run(compose(c,parent)+['ps','-q',service]).decode().strip();x=inspect(cid)
  expected=c['parent_images'][service]if parent else c['candidate_images'][service]
  if not parent and x.get('ImageManifestDescriptor',{}).get('digest')!=c['candidate_platform_images'][service]:raise RuntimeError('container platform identity')
  if x['Image']!=expected or not x['State']['Running'] or x['State'].get('Health',{}).get('Status','healthy')!='healthy':raise RuntimeError('unhealthy application role')
  labels=x['Config'].get('Labels',{})
  if labels.get('com.docker.compose.project')!=c['project'] or labels.get('com.docker.compose.service')!=service:raise RuntimeError('application role labels changed')
  commands=c['parent_commands']if parent else c['candidate_commands']
  if x['Config'].get('Cmd')!=commands[service]:raise RuntimeError('application process command differs from reviewed render')
  if not parent and service!='frontend':
   env=dict(item.split('=',1)for item in x['Config'].get('Env',[])if '='in item)
   for key in ('LIVE_READONLY_SYNC_ENABLED','INVENTORY_REMINDERS_ENABLED','OUTREACH_CYCLE_PILOT_ENABLED','MONTHLY_AFFILIATE_REFRESH_ENABLED'):
    if env.get(key,'').lower()not in ('false','0','no','off'):raise RuntimeError('external business task switch is not disabled')
   if env.get('MONTHLY_AFFILIATE_REFRESH_ACTORS','')!='':raise RuntimeError('monthly external actors enabled')
 backend=run(compose(c,parent)+['ps','-q','backend']).decode().strip()
 probe='import urllib.request;r=urllib.request.Request("http://127.0.0.1:8000/api/internal/health/",headers={"Host":"localhost","X-Forwarded-Proto":"https"});raise SystemExit(0 if urllib.request.urlopen(r,timeout=8).status==200 else 1)'
 run(['docker','exec',backend,'python','-I','-B','-c',probe],20)
 if c.get('health_url'):
  status=run(['curl','--fail','--silent','--max-time','10','--output','/dev/null','--write-out','%{http_code}',c['health_url']],20).decode().strip()
  if status!='200':raise RuntimeError('public health endpoint must return exact200')
def candidate_image_gate(c,token=None):
 if token is not None:images656.pull_and_verify(c,token,run)
 else:
  for service,ref in c['candidate_refs'].items():
   images656.verify_daemon(c,'frontend' if service=='frontend' else 'backend',run)
 images=set(c['candidate_images'].values())
 if len(images)!=2:raise RuntimeError('exact backend/frontend image pair required')
 for role in ('backend','frontend'):
  image=c['candidate_images'][role]
  x=json.loads(run(['docker','image','inspect',c['candidate_refs'][role]],30))[0]
  if x['Id']!=image or x['Config'].get('Labels',{}).get('org.opencontainers.image.revision')!=SOURCE:raise RuntimeError('immutable image source revision')
  if image==c['candidate_images']['frontend']:
   labels=x['Config'].get('Labels',{})
   if labels.get('org.opencontainers.image.version')!='2.44.656' or labels.get('com.saas.release-notes-sha256')!=FRONTEND_NOTES_SHA256:raise RuntimeError('frontend metadata image labels')
 frontend_notes=run(['docker','run','--rm','--pull=never','--platform','linux/amd64','--network','none','--read-only','--memory','64m','--pids-limit','32','--entrypoint','cat',c['candidate_refs']['frontend'],'/usr/share/nginx/html/v656-release-notes.json'],30)
 if hashlib.sha256(frontend_notes).hexdigest()!=FRONTEND_NOTES_SHA256:raise RuntimeError('frontend immutable release notes bytes')
 expected=c['migration_files_sha256']
 if not expected or any(not k.startswith('apps/') or '/migrations/' not in k or not k.endswith('.py') or '..' in pathlib.PurePosixPath(k).parts for k in expected):raise RuntimeError('migration byte map coverage')
 # Transfer the potentially large map through stdin, never through one argv.
 code="import sys,json,pathlib,hashlib;v=json.load(sys.stdin);r=pathlib.Path('/app');actual={str(p.relative_to(r)):hashlib.sha256(p.read_bytes()).hexdigest() for p in r.glob('apps/*/migrations/*.py')};\nif actual!=v:raise RuntimeError('migration image bytes differ')"
 raw=json.dumps(expected,sort_keys=True,separators=(',',':')).encode()
 subprocess.run(['docker','run','--rm','--pull=never','--platform','linux/amd64','--network','none','--memory','256m','--cpus','1','--pids-limit','64','-i','--entrypoint','python',c['candidate_refs']['backend'],'-I','-B','-c',code],input=raw,check=True,timeout=120)

def backup_gate(c,release_fd):
 baseline(c);protected(c)
 b=c['official_backup']
 for key,value in {'official_run_id':c['official_run'],'control_sha':c['control_sha'],'source_commit':SOURCE,'manifest_sha256':c['manifest_sha256'],'migration_sha256':c['migration_sha256']}.items():
  if b.get(key)!=value:raise RuntimeError('THISrun backup context mismatch')
 r=backup656.execute(b,release_fd,c['official_backup_canonical_sha256'])
 if r['status']!='PASS' or r['formal_parent']!=PARENT or r['tables']!=445 or r['migration_nodes']!=572 or sha(r['path'])!=r['sha256']:raise RuntimeError('formal backup proof')
 return r

def quiesce_workers(c):
 """Stop only the approved parent application workers before the data gate."""
 workers=sorted(PARENT_APPS-{'backend','frontend'})
 protected(c)
 for service in workers:
  cid=run(compose(c,True)+['ps','-q',service]).decode().strip();x=inspect(cid)
  if x['Image']!=c['parent_images'][service] or x['Config'].get('Labels',{}).get('com.docker.compose.service')!=service:raise RuntimeError('parent worker drift before quiesce')
 run(compose(c,True)+['stop','--timeout','60',*workers],timeout=180)
 for service in workers:
  cid=run(compose(c,True)+['ps','-aq',service]).decode().strip()
  if inspect(cid)['State']['Running']:raise RuntimeError('parent worker quiescence unconfirmed')
 protected(c)
 publish(P(c['operation_root'])/'worker-quiescence.json',{'workers':workers,'reason':'stable migration-only data comparison','official_run_id':c['official_run'],'database_writes':0})

def capture_data(c,stage):
 if stage not in ('before','after'):raise ValueError('snapshot stage')
 root=P(c['operation_root']);cid=c['database_backend_cid'];x=inspect(cid)
 if x['Image']!=c['parent_images']['backend'] or x['Id']!=c['baseline_roles']['application-backend-1']['cid']:raise RuntimeError('production snapshot backend identity')
 inside='/tmp/v656-'+str(c['official_run'])+'-'+stage+'.json'
 args=['docker','exec','-i','-w','/app','-e','V656_EXPECTED_DATABASE_NAME_SHA256='+c['database_name_sha256'],cid,'python','-B','-','snapshot','--output',inside]
 if stage=='after':
  delta=c['data_inputs']['delta'];raw=P(delta['path']).read_bytes()
  if hashlib.sha256(raw).hexdigest()!=delta['sha256']:raise RuntimeError('column probe bytes')
  target='/tmp/v656-'+str(c['official_run'])+'-delta.json'
  code="import sys,os,hashlib;raw=sys.stdin.buffer.read(1048577);\nif len(raw)>1048576 or hashlib.sha256(raw).hexdigest()!=sys.argv[2]:raise ValueError('probe bytes')\nfd=os.open(sys.argv[1],os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)\nwith os.fdopen(fd,'wb')as f:f.write(raw);f.flush();os.fsync(f.fileno())"
  run(['docker','exec','-i',cid,'python','-I','-B','-c',code,target,delta['sha256']],timeout=60,input=raw)
  args+=['--projection-before','/tmp/v656-'+str(c['official_run'])+'-before.json','--column-probes',target]
 module=P(data656.__file__).read_bytes()
 if hashlib.sha256(module).hexdigest()!=c['data_verifier_sha256']:raise RuntimeError('production data verifier bytes')
 run(args,timeout=3600,input=module)
 raw=run(['docker','exec',cid,'cat',inside],timeout=120)
 if len(raw)>128*1024**2:raise RuntimeError('aggregate snapshot bound')
 value=json.loads(raw)
 if hashlib.sha256(value['database'].encode()).hexdigest()!=c['database_name_sha256']:raise RuntimeError('actual database identity')
 expected=(445,572)if stage=='before'else(465,601)
 if (len(value['schema']['table_names']),len(value['migration']['nodes']))!=expected:raise RuntimeError('actual schema/node counts')
 if stage=='before':
  nodes=[{'app':a,'name':n}for a,n in sorted(value['migration']['nodes'])]
  if hashlib.sha256(json.dumps(nodes,sort_keys=True,separators=(',',':')).encode()).hexdigest()!=c['parent_applied_nodes_sha256']:raise RuntimeError('actual parent migration history')
 state656.write(root/('production-'+stage+'.json'),raw)
 return hashlib.sha256(raw).hexdigest()

def compare_data(c,backup):
 root=P(c['operation_root']);paths=[root/'production-before.json',root/'production-after.json']
 for key in ('reference_before','reference_after','inventory','effects','delta','history'):
  item=c['data_inputs'][key]
  if sha(item['path'])!=item['sha256']:raise RuntimeError('production comparison input bytes')
  paths.append(P(item['path']))
 proof=data656.compare_snapshots(paths,c['database_name_sha256'])
 if proof['status']!='PASS' or proof['source_sha']!=SOURCE:raise RuntimeError('production data comparison failed')
 value={'status':'PASS','environment':'vm-production','source_sha':SOURCE,'control_sha':c['control_sha'],'official_run_id':c['official_run'],'manifest_sha256':c['manifest_sha256'],'migration_sha256':c['migration_sha256'],'backup_sha256':backup['sha256'],'proof':proof,'scope':'actual migration before application-worker bootstrap; full release acceptance is separate'}
 publish(root/'production-data-receipt.json',value)
 return value
def rollback(c):
 protected(c)
 for service in c['app_services']:
  ids=run(compose(c)+['ps','-aq',service]).decode().split()
  if len(ids)>1:raise RuntimeError('ambiguous rollback role')
  for cid in ids:
   x=inspect(cid);labels=x['Config'].get('Labels',{})
   allowed={c['candidate_images'][service]}
   if service in c['parent_images']:allowed.add(c['parent_images'][service])
   if x['Image']not in allowed or labels.get('com.docker.compose.project')!=c['project'] or labels.get('com.docker.compose.service')!=service:raise RuntimeError('foreign rollback container')
 run(compose(c)+['stop',*NEW]);run(compose(c)+['rm','-f',*NEW])
 run(compose(c,True)+['up','--no-build','-d','--no-deps','--wait','--wait-timeout','180',*c['parent_app_services']]);health(c,True)
def migration_terminal(c,name,cid=None):
 x=inspect(cid or name)
 if cid is not None and x['Id']!=cid:raise RuntimeError('migration CID drift')
 labels=x['Config'].get('Labels',{})
 if x.get('ImageManifestDescriptor',{}).get('digest')!=c['candidate_platform_images']['backend']:raise RuntimeError('migration platform identity')
 if x['Image']!=c['candidate_images']['backend'] or labels.get('com.docker.compose.project')!=c['project'] or labels.get('com.docker.compose.service')!='backend' or labels.get('com.docker.compose.oneoff')not in ('True','true') or labels.get('com.saas.production.v656-run-id')!=str(c['official_run']):raise RuntimeError('migration identity unknown')
 if x['State']['Running']:raise RuntimeError('migration still running')
 if x['State'].get('OOMKilled',False) or x['State'].get('Status')!='exited' or any(not x['State'].get(k) or x['State'][k].startswith('0001')for k in ('StartedAt','FinishedAt')):raise RuntimeError('migration terminal state invalid')
 return {'cid':x['Id'],'exit_code':x['State']['ExitCode']}

def retain_unknown_lock():
 signal.signal(signal.SIGTERM,signal.SIG_IGN);signal.signal(signal.SIGINT,signal.SIG_IGN)
 if hasattr(signal,'SIGHUP'):signal.signal(signal.SIGHUP,signal.SIG_IGN)
 while True:time.sleep(30)

def install_stop_handlers():
 stops=[getattr(signal,n)for n in ('SIGTERM','SIGINT','SIGHUP')if hasattr(signal,n)]
 previous={s:signal.getsignal(s)for s in stops}
 def stop(signum,frame):
  for s in stops:signal.signal(s,signal.SIG_IGN)
  raise InterruptedError('official controller stop; resolve known/unknown lifecycle under original lock')
 for s in stops:signal.signal(s,stop)
 return previous

def execute(action,c,token=None):
 root=P(c['operation_root'])
 if root.resolve()!=root or root.stat().st_uid!=0 or root.stat().st_mode&0o777!=0o700:raise ValueError('private operation root')
 old_handlers=install_stop_handlers()
 fd=os.open(c['release_lock'],os.O_RDONLY|os.O_NOFOLLOW)
 try:
  st=os.fstat(fd)
  if [st.st_dev,st.st_ino]!=c['release_lock_identity']:raise RuntimeError('deploy lock inode')
  fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
  if action=='ready':
   observation=live_admission(c);confirm_migration_absent(c);candidate_image_gate(c,token)
   rendered=images656.verify_rendered(c,compose(c),run)
   publish(root/'artifact-ready.json',dict(status='ARTIFACT_READY_NOT_DEPLOYED',source=SOURCE,**observation,**rendered));return
  if action=='health':health(c);return
  if action=='rollback':
   metadata=json.loads(state656.private_read(root/'metadata-recovery-authority.json'))
   current=json.loads(state656.private_read(c['current_metadata']))
   if current.get('release_sha')!=SOURCE or current.get('official_run_id')!=c['official_run'] or current.get('manifest_sha256')!=c['manifest_sha256']:raise RuntimeError('rollback requires current THISrun metadata')
   rollback(c);state656.restore(c,metadata)
   publish(root/'rollback-receipt.json',dict(status='PARENT_APPLICATION_RESTORED_NO_REVERSE_MIGRATION',source=SOURCE,parent=PARENT,official_run=c['official_run'],control_sha=c['control_sha'],manifest_sha256=c['manifest_sha256']));return
  live_admission(c);confirm_migration_absent(c);candidate_image_gate(c,token)
  images656.verify_rendered(c,compose(c),run);images656.verify_rendered(c,compose(c,True),run,True)
  metadata=state656.snapshot(c)
  backup=backup_gate(c,fd)
  name=c['migration_container']
  # Unknown Docker states are not absence and never cause automatic retries.
  confirm_migration_absent(c)
  cid=None;switch_started=False;quiesced=False;migration_submitted=False
  try:
   quiesced=True;quiesce_workers(c);capture_data(c,'before')
   publish(root/'migration-intent.json',dict(source=SOURCE,backup=backup['sha256'],official_run=c['official_run']))
   migration_submitted=True
   cid=run(compose(c)+['run','-d','--no-deps','--name',name,'--label','com.saas.production.v656-run-id='+str(c['official_run']),'backend','python','manage.py','migrate','--noinput']).decode().strip()
   result=run(['docker','wait',cid],3600).decode().strip();x=inspect(cid)
   terminal=migration_terminal(c,name,cid)
   if result!='0' or terminal['exit_code']!=0:raise RuntimeError('migration terminal failure')
   publish(root/'migration-terminal.json',dict(cid=cid,exit_code=0,source=SOURCE))
   capture_data(c,'after');compare_data(c,backup)
   switch_started=True
   run(compose(c)+['up','--no-build','-d','--no-deps','--wait','--wait-timeout','180',*c['app_services']]);health(c)
   pointers=state656.commit(c,metadata)
   publish(root/'runtime-switch-receipt.json',dict(status='RUNTIME_SWITCHED_PENDING_DATA_UI_LEDGER',source=SOURCE,parent=PARENT,official_run=c['official_run'],control_sha=c['control_sha'],manifest_sha256=c['manifest_sha256'],metadata=pointers))
  except BaseException as exc:
   signal.signal(signal.SIGTERM,signal.SIG_IGN);signal.signal(signal.SIGINT,signal.SIG_IGN)
   if hasattr(signal,'SIGHUP'):signal.signal(signal.SIGHUP,signal.SIG_IGN)
   terminal=None
   try:terminal=migration_terminal(c,name,cid)
   except BaseException:pass
   recovered=False
   known_safe=(not migration_submitted)or(terminal is not None and terminal.get('exit_code')==0)
   if known_safe and quiesced:
    try:rollback(c);state656.restore(c,metadata);recovered=True
    except BaseException:pass
   try:publish(root/'failure-no-retry.json',dict(source=SOURCE,migration_name=name,migration_terminal=terminal,error_type=type(exc).__name__,parent_app_restored=recovered,no_retry=True))
   finally:
    if (migration_submitted and terminal is None) or (quiesced and not recovered):retain_unknown_lock()
   raise
 finally:
  os.close(fd)
  for s,h in old_handlers.items():signal.signal(s,h)
def main():
 p=argparse.ArgumentParser();p.add_argument('action',choices=['ready','deploy','health','rollback']);p.add_argument('--binding',required=True);p.add_argument('--binding-sha256',required=True);p.add_argument('--registry-token-stdin',action='store_true');a=p.parse_args()
 token=None
 if a.registry_token_stdin:
  if a.action not in ('ready','deploy'):raise ValueError('registry input is not allowed for this operation')
  token=sys.stdin.buffer.read(16385)
  if not token or len(token)>16384 or any(x in token for x in (b'\0',b'\r',b'\n')):raise ValueError('registry input bound')
 try:execute(a.action,load(a.binding,a.binding_sha256),token)
 finally:token=None
if __name__=='__main__':main()

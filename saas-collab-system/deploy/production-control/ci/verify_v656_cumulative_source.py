"""Exact V656 source, original CI, dispatch and installed control proof gate."""
import argparse,base64,datetime,hashlib,json,os,pathlib,re,subprocess,time,urllib.error,urllib.request
IDENTITY=pathlib.Path(__file__).with_name('v656-cumulative-source-identity.json')
SOURCE='84bd0f9a01e8f0e484625b0fe0ec5014e7deee14'
TREE='5b91dad36c48bb5497659afde984781c9528e18f'
PARENT='0f02d918cde6d6bce4ea02e04ca8eb5a2eb6dde5'
RUNS={47481140414:'.github/workflows/phase2-ci.yml',47481143901:'.github/workflows/phase3-ci.yml'}
def require(value,message):
 if not value:raise ValueError(message)
def git(*args):return subprocess.check_output(['git',*args])

def verify_frontend_build_metadata(v,read=git):
 meta=v.get('frontend_release_metadata',{})
 require(meta.get('version')=='2.44.656' and meta.get('public_path')=='/v656-release-notes.json' and meta.get('controller_path')=='ci/v656-release-notes.json','frontend version metadata scope')
 base=read('show',SOURCE+':saas-collab-system/frontend/src/data/releaseNotes.json');raw=IDENTITY.with_name('v656-release-notes.json').read_bytes()
 require(hashlib.sha256(base).hexdigest()==meta.get('base_notes_git_sha256') and hashlib.sha256(raw).hexdigest()==meta.get('notes_sha256'),'frontend metadata raw bytes')
 notes=json.loads(raw)
 require(notes[0]['version']=='2.44.656' and notes[1:]==json.loads(base),'frontend metadata preserves application history')
 return True
def verify_source(v,read=git):
 require(v['source_sha']==SOURCE and v['source_tree']==TREE and v['parent_source']==PARENT,'frozen identity')
 require(v['included_versions']==list(range(630,657)),'cumulative scope')
 require(read('rev-parse','HEAD').decode().strip()==SOURCE and read('rev-parse',SOURCE+'^{tree}').decode().strip()==TREE,'source checkout')
 paths=set(read('diff','--name-only',PARENT,SOURCE).decode().splitlines());files=v['changed_file_sha256']
 require(paths==set(files) and files,'exact changed file set')
 for path,expected in files.items():require(hashlib.sha256(read('show',SOURCE+':'+path)).hexdigest()==expected,'source bytes: '+path)
 migrations=v['migration_files'];require(len(migrations)==29,'migration count')
 for row in migrations:require(hashlib.sha256(read('show',SOURCE+':'+row['path'])).hexdigest()==row['sha256'],'migration bytes')
 require(not read('diff','--name-only','--diff-filter=M',PARENT,SOURCE,'--','saas-collab-system/backend/apps/*/migrations/*.py').strip(),'historical migration changed')
 verify_frontend_build_metadata(v,read)
def api(path):
 token=os.environ.get('GH_TOKEN') or os.environ.get('GITHUB_TOKEN')
 require(token and len(token)<=4096 and '\r'not in token and '\n'not in token,'GitHub token')
 action=re.fullmatch(r'actions/runs/[1-9][0-9]*(?:/jobs\?per_page=100&page=[1-9][0-9]?)?',path)
 commit=re.fullmatch(r'commits/[0-9a-f]{40}',path)
 contents=re.fullmatch(r'contents/saas-collab-system/deploy/production-control/((?:bin|ci|lib)/[a-z0-9_.-]+)\?ref=[0-9a-f]{40}',path)
 installed=contents and contents.group(1)in json.loads(IDENTITY.read_bytes())['server_control_paths']
 require(action is not None or commit is not None or installed,'fixed read-only GitHub API path')
 class NoRedirect(urllib.request.HTTPRedirectHandler):
  def redirect_request(self,*args,**kwargs):return None
 opener=urllib.request.build_opener(NoRedirect())
 request=urllib.request.Request('https://api.github.com/repos/dfcy-team/dfcy/'+path,headers={'Authorization':'Bearer '+token,'Accept':'application/vnd.github+json','X-GitHub-Api-Version':'2022-11-28','User-Agent':'dfcy-v656-readonly-proof-gate'},method='GET')
 for attempt in range(3):
  try:
   with opener.open(request,timeout=45)as response:
    require(response.status==200,'GitHub read-only API exact HTTP200 required')
    raw=response.read(16*1024*1024+1)
   require(len(raw)<=16*1024*1024,'GitHub read-only API response bound')
   value=json.loads(raw);require(isinstance(value,dict),'GitHub read-only API JSON object required');return value
  except urllib.error.HTTPError as exc:
   if exc.code not in (429,500,502,503,504)or attempt==2:raise RuntimeError('GitHub read-only API HTTP '+str(exc.code))from None
  except (urllib.error.URLError,TimeoutError):
   if attempt==2:raise RuntimeError('GitHub read-only API TLS/network failure after bounded GET retries')from None
  time.sleep(attempt+1)

def verify_merge_policy(v):
 receipt=v.get('merge_policy_receipt',{})
 require(receipt.get('status')=='ACTUAL_READONLY_PROTECTED_MERGE_POLICY' and receipt.get('repository')=='dfcy-team/dfcy' and receipt.get('branch')=='main','frozen protected merge policy receipt')
 raw=base64.b64decode(receipt.get('api_response_b64',''),validate=True)
 require(hashlib.sha256(raw).hexdigest()==receipt.get('api_response_sha256'),'protected merge policy original bytes')
 protection=json.loads(raw)
 require(protection['required_status_checks']['strict'] is True and protection['enforce_admins']['enabled'] is True and protection['required_linear_history']['enabled'] is True,'protected merge policy')
 require(protection['allow_force_pushes']['enabled'] is False and protection['allow_deletions']['enabled'] is False,'protected merge force/delete policy')
 expected={'Repository safety and file guard','Django and pytest','Frontend build observation gate','Docker Compose configuration','RPA samples and required documents','Repository safety and forbidden file guard','Phase 3 Django, data quality, and pytest','Frontend build without dependency lifecycle scripts','Docker Compose placeholder configuration','RPA samples and Phase 3 documents'}
 require(set(protection['required_status_checks']['contexts'])==expected,'exact protected ten required checks')
 digest=hashlib.sha256(json.dumps(protection,sort_keys=True,separators=(',',':')).encode()).hexdigest()
 require(digest==receipt.get('canonical_sha256'),'protected merge canonical policy bytes')
 return protection,digest
def verify_github(v,get=api):
 require(os.environ.get('GITHUB_REPOSITORY')=='dfcy-team/dfcy','repository')
 require(v['source_ci_runs']==list(RUNS),'original source CI set')
 for ident,path in RUNS.items():
  r=get('actions/runs/'+str(ident));require(r['id']==ident and r['head_sha']==SOURCE and r['path']==path and r['event']=='workflow_dispatch' and r.get('head_branch')=='codex/v630-v656-vm-20261205' and r['run_attempt']==1 and r['status']=='completed' and r['conclusion']=='success','original exact-source CI not successful')
  jobs=[]
  for page in range(1,21):
   batch=get('actions/runs/'+str(ident)+'/jobs?per_page=100&page='+str(page));jobs+=batch['jobs']
   if len(jobs)>=batch['total_count']:break
  expected_jobs=({'Frontend build observation gate','Docker Compose configuration','Repository safety and file guard','RPA samples and required documents','Django and pytest'} if ident==47481140414 else {'RPA samples and Phase 3 documents','Phase 3 Django, data quality, and pytest','Docker Compose placeholder configuration','Frontend build without dependency lifecycle scripts','Repository safety and forbidden file guard'})
  require(len(jobs)==batch['total_count']==5 and {j['name'] for j in jobs}==expected_jobs and all(j['status']=='completed' and j['conclusion']=='success' for j in jobs),'source CI jobs incomplete')
 # GITHUB_TOKEN intentionally has no Administration permission. Normal merge
 # and the dispatch producer perform live policy checks; CI consumes their
 # exact frozen policy plus the fresh dispatch observation bound below.
 protection,_=verify_merge_policy(v)
 return protection

def installed_files(v,control,get):
 paths=v['server_control_paths'];entry='bin/developer-a-ci-dispatch-v656'
 require(isinstance(paths,list) and paths and len(paths)==len(set(paths)) and entry in paths,'installed file allowlist')
 require(get('commits/'+control)['sha']==control,'merged control commit identity')
 result={}
 for rel in paths:
  parts=pathlib.PurePosixPath(rel).parts
  require(len(parts)==2 and parts[0] in {'bin','ci','lib'} and '..' not in parts and ('v656' in parts[1]),'installed file path')
  record=get('contents/saas-collab-system/deploy/production-control/'+rel+'?ref='+control)
  require(record['type']=='file' and record['encoding']=='base64','merged control blob encoding')
  raw=base64.b64decode(record['content'])
  require(hashlib.sha1(b'blob '+str(len(raw)).encode()+b'\0'+raw).hexdigest()==record['sha'],'merged Git blob bytes')
  result[rel]=hashlib.sha256(raw).hexdigest()
 return result

def verify_production(v,envelope,now=None,get=api):
 now=now or datetime.datetime.now(datetime.timezone.utc)
 require(v.get('status')=='frozen','production identity not frozen')
 pins=dict(v.get('proof_receipt_sha256') or {});require(set(pins)=={'backup','restore'},'static receipt pins must exclude postmerge receipts')
 pins['preflight']=os.environ.get('V656_PREFLIGHT_SHA256','')
 pins['server_control']=os.environ.get('V656_SERVER_CONTROL_CONTRACT_SHA256','')
 require(all(isinstance(x,str) and re.fullmatch('[a-f0-9]{64}',x) for x in pins.values()),'mandatory dispatch/install raw pins')
 require(set(envelope)==set(pins),'receipt envelope coverage')
 receipts={}
 for name,pin in pins.items():
  raw=envelope[name].encode('utf-8');require(re.fullmatch('[a-f0-9]{64}',pin) and hashlib.sha256(raw).hexdigest()==pin,name+' raw receipt mismatch');receipts[name]=json.loads(raw)
 b,r,p,c=(receipts[k] for k in ('backup','restore','preflight','server_control'))
 require(b['status']=='PASS' and b['formal_parent']==PARENT and b['tables']==445 and b['migration_nodes']==572 and b['bytes']>0 and b['gzip_integrity']=='PASS' and b['business_writes']==0,'backup proof')
 require(r['status']=='PASS' and r['source']==SOURCE and r['backup']==b['sha256'] and r['production_writes']==0,'actual restore binding')
 proof=r['proof'];require(proof['status']=='PASS' and proof['source_sha']==SOURCE and proof['tables']==465 and proof['migration_nodes']==601 and proof['mismatched_chunks']==0 and proof['unexpected_schema_diff_count']==0 and proof['constraint_violations']==0 and proof['old_business_auth_and_role_grants_unchanged'] is True,'actual restored data/schema')
 require(p['status']=='PASS' and p['source_sha']==SOURCE and p['source_tree']==TREE and p['parent_sha']==PARENT and p['roles']==17 and p['protected_roles']==4 and p['production_writes']==0,'preflight identity')
 # This immutable receipt admits the dispatch. Build duration must not change
 # its meaning; the privileged runtime separately rechecks live identity,
 # protected files and resources while holding the production release lock.
 observed=datetime.datetime.fromisoformat(p['observed_at'].replace('Z','+00:00'));require(observed.tzinfo and 0<=(now-observed).total_seconds(),'future preflight')
 require(os.environ.get('V656_PREFLIGHT_SHA256')==pins['preflight'],'dispatch preflight raw hash')
 installed_pin=pins['server_control'];control=os.environ.get('EXPECTED_CONTROL_SHA','')
 require(re.fullmatch('[a-f0-9]{40}',control),'exact merged control SHA')
 require(c['status']=='PASS' and c['source_sha']==SOURCE and c['source_tree']==TREE and c['parent_sha']==PARENT and c['control_sha']==control and c['permissions_private'] is True,'actual installed control identity')
 entry='bin/developer-a-ci-dispatch-v656';forced='/opt/saas-collab/release-control/unified/ci-control/'+entry
 require(c['forced_command']==forced and c['entrypoint']==forced,'V656 forced command path')
 expected=installed_files(v,control,get)
 require(c['files']==expected and c['entrypoint_sha256']==expected[entry],'installed exact merged control files')
 require(p['control_sha']==control and p['server_control_contract_sha256']==installed_pin and p['protected_files_sha256']==c['protected_files_sha256'],'preflight installed control binding')
 runid=os.environ.get('GITHUB_RUN_ID','');require(runid.isdigit() and os.environ.get('GITHUB_RUN_ATTEMPT')=='1','official current run identity')
 run=get('actions/runs/'+runid);require(str(run['id'])==runid and run['event']=='workflow_dispatch' and run['path']=='.github/workflows/v656-production-release.yml' and run['head_sha']==control and run['run_attempt']==1,'official dispatch identity')
 created=datetime.datetime.fromisoformat(run['created_at'].replace('Z','+00:00'));require(created.tzinfo and created<=now and 0<=(created-observed).total_seconds()<=600,'dispatch preflight window')
 _,policy_pin=verify_merge_policy(v)
 require(p.get('merge_policy_canonical_sha256')==policy_pin,'fresh dispatch protected policy identity')
 policy_observed=datetime.datetime.fromisoformat(p.get('merge_policy_observed_at','').replace('Z','+00:00'))
 require(policy_observed.tzinfo and observed<=policy_observed<=created and (created-policy_observed).total_seconds()<=600,'fresh dispatch protected policy observation')
 return True

def main():
 p=argparse.ArgumentParser();p.add_argument('--production-only',action='store_true');a=p.parse_args();v=json.loads(IDENTITY.read_bytes())
 if not a.production_only:verify_source(v)
 verify_github(v);verify_production(v,json.loads(os.environ.get('V656_PROOF_RECEIPTS_JSON','{}')))
 print('V656_EXACT_SOURCE_AND_PRODUCTION_PROOFS=PASS')
if __name__=='__main__':main()

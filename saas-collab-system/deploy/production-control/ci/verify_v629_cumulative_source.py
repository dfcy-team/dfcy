"""Exact frozen V629 source gate; production proofs must be reviewed before dispatch."""
import hashlib,json,subprocess,sys,os,datetime,re
from pathlib import Path
IDENTITY=Path(__file__).with_name('v629-cumulative-source-identity.json')
def verify_source(identity):
 def git(*args):return subprocess.check_output(['git',*args])
 assert identity.get('status')=='frozen','V629 identity is not frozen'
 source=identity['source_sha'];parent=identity['parent_sha']
 assert git('rev-parse','HEAD').decode().strip()==source,'wrong application checkout'
 assert git('rev-parse',source+'^{tree}').decode().strip()==identity['source_tree'],'tree mismatch'
 actual=set(git('diff','--name-only',parent,source).decode().splitlines())
 assert actual==set(identity['files']) and len(actual)==len(identity['files']),'scope mismatch'
 for path,digest in identity['files'].items():assert hashlib.sha256(git('show',source+':'+path)).hexdigest()==digest,path
 permission_path='saas-collab-system/backend/apps/permissions/permission_manifest.json'
 catalog=json.loads(git('show',source+':'+permission_path))
 old_catalog=json.loads(git('show',parent+':'+permission_path))
 old={r['code']:r for r in old_catalog['permissions']};new={r['code']:r for r in catalog['permissions']}
 assert set(new)-set(old)=={'menu.sales_management.inventory_age_turnover.view'} and not(set(old)-set(new)),'unexpected permission code delta'
 assert all(new[k]==v for k,v in old.items()),'existing permission definition changed'
 notes=json.loads(git('show',source+':saas-collab-system/frontend/src/data/releaseNotes.json'))
 assert notes[0]['version']=='2.44.629'
 return True
def verify_restore_source(identity, restore, git=None):
 git=git or (lambda *args: subprocess.check_output(['git',*args]).decode().strip())
 if restore['source_sha']==identity['source_sha']:
  assert restore['source_tree']==identity['source_tree'];return True
 old=identity['rehearsal_source_sha'];new=identity['source_sha']
 assert restore['source_sha']==old and restore['source_tree']==identity['rehearsal_source_tree']
 git('merge-base','--is-ancestor',old,new)
 changed=git('diff','--name-only',old,new).splitlines()
 allowed=('saas-collab-system/frontend/tests/','saas-collab-system/backend/tests/')
 assert changed and all(p.startswith(allowed) for p in changed),'non-test successor delta'
 # Backend test assertions can change without altering the production code
 # restored in the actual rehearsal. Compare every non-test Git object, not
 # just selected changed modules or a working-tree filesystem snapshot.
 def backend_runtime(commit):
  rows=git('ls-tree','-r',commit+':saas-collab-system/backend').splitlines()
  return [row for row in rows if not row.partition('\t')[2].startswith('tests/')]
 assert backend_runtime(old)==backend_runtime(new),'backend runtime object changed'
 for rel in ('frontend/src','frontend/package.json','frontend/package-lock.json','deploy'):
  path='saas-collab-system/'+rel
  assert git('rev-parse',old+':'+path)==git('rev-parse',new+':'+path),'runtime object changed: '+rel
 return True

def verify_production(identity, envelope, now=None):
 """Consume exact pinned raw receipt bytes; timestamps and bindings are checked independently."""
 now=now or datetime.datetime.now(datetime.timezone.utc)
 pins=identity.get('production_proofs')
 assert isinstance(pins,dict) and set(pins)=={'restore'},'actual restore/preflight proof pins missing'
 def receipt(kind,pin):
  raw=envelope[kind].encode('utf8')
  assert hashlib.sha256(raw).hexdigest()==pin,kind+' receipt bytes mismatch'
  return json.loads(raw)
 backup=receipt('backup',identity['backup_receipt_sha256'])
 assert backup==identity['backup'],'backup receipt changed'
 assert backup['overlay_commit']==identity['parent_sha'] and backup['bytes']>0 and backup['gzip_integrity']=='PASS'
 assert backup['business_writes']==0 and backup['path'].startswith('/home/dfcy01/backups/production-control/')
 restore=receipt('restore',pins['restore'])
 dispatch_pin=os.environ.get('V629_PREFLIGHT_SHA256','')
 assert re.fullmatch('[a-f0-9]{64}',dispatch_pin),'immutable dispatch preflight SHA missing'
 preflight=receipt('preflight',dispatch_pin)
 assert restore['status']=='PASS','actual isolated restoration must pass'
 verify_restore_source(identity,restore)
 assert restore['parent_sha']==identity['parent_sha'] and restore['production_writes']==0
 assert restore['baseline_roles']==12 and restore['protected_roles']==4 and restore['candidate_role_contract']==13
 assert restore['role_proof_scope']=='baseline identities verified; candidate full runtime pending actual deployment'
 assert restore['restored_tables']==backup['tables'] and restore['before_nodes']==backup['migration_nodes']
 assert restore['migration_names']==identity['required_migrations'] and restore['replay_changes']==0
 assert restore['constraint_violations']==0 and restore['unexpected_changed_tables']==0
 assert restore['restore_completed_at'] and restore['migration_artifacts_sha256']
 assert restore['migration_artifacts_sha256']==identity['migration_artifacts_sha256'],'migration artifact raw bytes mismatch'
 assert restore['migration_sha256']==identity['migration_sha256'],'migration tree raw bytes mismatch'
 proof=restore['data_proof']
 assert proof['status']=='PASS' and proof['target_rows']==proof['source_rows']+21
 assert proof['old_role_grants_unchanged'] is True and proof['targeted_voucher_auth_hashes_unchanged'] is True
 assert proof['new_permission_definitions']==['menu.sales_management.inventory_age_turnover.view']
 assert proof['constraint_violation_scope']=='four empty new model tables; existing constraint definitions unchanged, old data not globally rescanned'
 assert proof['tables']==backup['tables']+len(identity['expected_new_tables']) and proof['migration_nodes']==backup['migration_nodes']+len(identity['required_migrations'])
 assert proof['constraint_violations']==0 and proof['mismatched_chunks']==0
 restore_time=restore['restore_completed_at']
 assert preflight['source_sha']==identity['source_sha'] and preflight['source_tree']==identity['source_tree']
 assert preflight['parent_sha']==identity['parent_sha'] and preflight['production_writes']==0
 assert preflight['roles']==12 and preflight['protected_roles']==4
 for row in (restore,preflight):
  assert row['backup_sha256']==backup['sha256'] and row['backup_bytes']==backup['bytes'] and row['backup_path']==backup['path']
 assert preflight['runtime_images_match'] is True and preflight['baseline_runtime_exit']==0
 verify_preflight(identity,preflight,now)
 observed=datetime.datetime.fromisoformat(preflight['observed_at'].replace('Z','+00:00'))
 assert datetime.datetime.fromisoformat(restore_time.replace('Z','+00:00')) <= observed
 return True
def verify_preflight(identity, preflight, now):
 assert preflight['status']=='PASS','preflight did not pass'
 assert identity.get('preflight_protected_files_sha256') and preflight['protected_files_sha256']==identity['preflight_protected_files_sha256'],'preflight control/baseline binding mismatch'
 for key in ('source_sha','source_tree','parent_sha'):
  assert preflight[key]==identity[key],key+' mismatch'
 assert identity.get('preflight_collector_sha256'),'collector pin missing'
 assert preflight['collector_sha256']==identity['preflight_collector_sha256'],'wrong preflight collector'
 assert identity.get('compose_contract_expected') and preflight.get('compose_contract')==identity['compose_contract_expected'],'actual installed Compose network/service contract missing or changed'
 assert identity.get('runtime_binding') and preflight['runtime_binding']==identity['runtime_binding'],'runtime role binding mismatch'
 assert len(preflight['runtime_binding']['application'])==12 and len(preflight['runtime_binding']['protected'])==4
 assert preflight['runtime_images_match'] is True and preflight['baseline_runtime_exit']==0
 assert preflight['baseline_tables']==identity['backup']['tables'] and preflight['baseline_migration_nodes']==identity['backup']['migration_nodes']
 for key in ['baseline_table_names_sha256','baseline_applied_nodes_sha256']:assert preflight[key]==identity[key],key+' drift'
 observed=datetime.datetime.fromisoformat(preflight['observed_at'].replace('Z','+00:00'))
 assert observed.tzinfo and observed<=now,'future preflight'
 return observed

def verify_dispatch_window(observed, created):
 assert 0 <= (created-observed).total_seconds() <= 600,'dispatch outside preflight window'

def verify_github(identity, get=None, preflight=None):
 import urllib.request
 def live(path):
  token=os.environ.get('GH_TOKEN') or os.environ.get('GITHUB_TOKEN');assert token,'GitHub token missing'
  req=urllib.request.Request('https://api.github.com/repos/dfcy-team/dfcy/'+path,headers={'Authorization':'Bearer '+token,'Accept':'application/vnd.github+json'})
  with urllib.request.urlopen(req,timeout=30)as r:return json.load(r)
 get=get or live
 assert os.environ['GITHUB_REPOSITORY']=='dfcy-team/dfcy'
 source=identity['source_sha'];pr=get('pulls/'+str(identity['source_pr']))
 assert pr['head']['sha']==source and pr['head']['ref']==identity['branch'],'source PR changed'
 raw=json.loads(os.environ.get('V629_PROOF_RECEIPTS_JSON','{}'))['protection'].encode()
 assert identity.get('protection_receipt_sha256') and hashlib.sha256(raw).hexdigest()==identity['protection_receipt_sha256'],'frozen protection receipt missing or changed'
 protection=json.loads(raw)
 assert protection['required_status_checks']['strict'] is True
 assert protection['enforce_admins']['enabled'] is True and protection['required_linear_history']['enabled'] is True
 required=set(protection['required_status_checks']['contexts']);assert required,'no required checks'
 approved_runs={}
 for pin in identity['source_run_contracts']:
  run=get('actions/runs/'+str(pin['id']))
  assert run['id']==pin['id'] and run['path']==pin['path'] and run['head_sha']==source and run['head_branch']==pin.get('head_branch',identity['branch'])
  assert run['event']=='workflow_dispatch' and run['run_attempt']==1 and run['status']=='completed' and run['conclusion']=='success'
  jobs=[]
  for page in range(1,21):
   batch=get('actions/runs/'+str(pin['id'])+'/jobs?per_page=100&page='+str(page));jobs+=batch['jobs']
   if len(jobs)>=batch['total_count']:break
  else:raise AssertionError('jobs pagination incomplete')
  assert len(jobs)==batch['total_count'] and sorted(j['name']for j in jobs)==sorted(pin['jobs'])
  assert all(j['status']=='completed' and j['conclusion']=='success'for j in jobs)
  approved_runs[pin['id']]=set(j['name']for j in jobs)
 assert set(approved_runs)==set(identity['source_runs'])
 checks=[]
 for page in range(1,21):
  batch=get('commits/'+source+'/check-runs?per_page=100&page='+str(page));checks+=batch['check_runs']
  if len(checks)>=batch['total_count']:break
 else:raise AssertionError('check pagination incomplete')
 for name in required:
  matches=[x for x in checks if x['name']==name and x.get('app',{}).get('slug')=='github-actions' and any('/actions/runs/'+str(runid)+'/' in x.get('details_url','') and name in jobs for runid,jobs in approved_runs.items())];assert matches,name+' missing'
  newest=max(matches,key=lambda x:x['id'])
  assert newest['head_sha']==source and newest['status']=='completed' and newest['conclusion']=='success',name+' incomplete'
 workflow=get('actions/runs/'+os.environ['GITHUB_RUN_ID'])
 assert workflow['head_sha']==os.environ['GITHUB_SHA'] and workflow['run_attempt']==1 and workflow['event']=='workflow_dispatch'
 assert workflow['path']=='.github/workflows/developer-a-production-release.yml'
 if preflight is not None:
  created=datetime.datetime.fromisoformat(workflow['created_at'].replace('Z','+00:00'))
  observed=verify_preflight(identity,preflight,datetime.datetime.now(datetime.timezone.utc))
  verify_dispatch_window(observed,created)
 return True

def main():
 identity=json.loads(IDENTITY.read_text(encoding='utf8'))
 if '--production-only' not in sys.argv:verify_source(identity)
 if '--source-only' not in sys.argv:
  verify_production(identity,json.loads(os.environ.get('V629_PROOF_RECEIPTS_JSON','{}')))
  verify_github(identity,preflight=json.loads(json.loads(os.environ['V629_PROOF_RECEIPTS_JSON'])['preflight']))
 print('V629_IDENTITY_GATE=PASS')
if __name__=='__main__':main()

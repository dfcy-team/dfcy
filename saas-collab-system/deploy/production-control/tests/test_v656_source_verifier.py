import importlib.util,pathlib,unittest,json,os
from unittest.mock import patch
p=pathlib.Path(__file__).parents[1]/'ci/verify_v656_cumulative_source.py';sp=importlib.util.spec_from_file_location('verify656',p);m=importlib.util.module_from_spec(sp);sp.loader.exec_module(m)
class Tests(unittest.TestCase):
 def test_exact_frontend_metadata_preserves_frozen_source_history(self):
  import copy
  v=json.loads(m.IDENTITY.read_bytes());notes=json.loads(m.IDENTITY.with_name('v656-release-notes.json').read_bytes());base=(json.dumps(notes[1:],ensure_ascii=False,indent=2)+'\n').encode()
  self.assertTrue(m.verify_frontend_build_metadata(v,lambda *a:base))
  bad=copy.deepcopy(v);bad['frontend_release_metadata']['notes_sha256']='0'*64
  with self.assertRaisesRegex(ValueError,'raw bytes'):m.verify_frontend_build_metadata(bad,lambda *a:base)
 def test_actual_frozen_merge_policy_and_tamper_rejection(self):
  import copy
  v=json.loads(m.IDENTITY.read_bytes());policy,pin=m.verify_merge_policy(v)
  self.assertTrue(policy['enforce_admins']['enabled'])
  bad=copy.deepcopy(v);bad['merge_policy_receipt']['canonical_sha256']='0'*64
  with self.assertRaisesRegex(ValueError,'canonical policy'):m.verify_merge_policy(bad)
 def test_source_ci_gate_never_requires_runner_admin_endpoint(self):
  v=json.loads(m.IDENTITY.read_bytes())
  names={47481140414:['Repository safety and file guard','Django and pytest','Frontend build observation gate','Docker Compose configuration','RPA samples and required documents'],47481143901:['Repository safety and forbidden file guard','Phase 3 Django, data quality, and pytest','Frontend build without dependency lifecycle scripts','Docker Compose placeholder configuration','RPA samples and Phase 3 documents']}
  def get(path):
   self.assertNotIn('protection',path)
   n=int(path.split('/')[2])
   if '/jobs?'in path:return {'total_count':5,'jobs':[{'name':name,'status':'completed','conclusion':'success'}for name in names[n]]}
   return dict(id=n,head_sha=m.SOURCE,path=m.RUNS[n],event='workflow_dispatch',head_branch='codex/v630-v656-vm-20261205',run_attempt=1,status='completed',conclusion='success')
  with patch.dict(os.environ,{'GITHUB_REPOSITORY':'dfcy-team/dfcy'}):self.assertTrue(m.verify_github(v,get)['required_linear_history']['enabled'])
 def test_frozen_changed_map_matches_canonical_migration_blob_map(self):
  v=json.loads(m.IDENTITY.read_bytes())
  self.assertEqual(len(v['changed_file_sha256']),400)
  for row in v['migration_files']:
   self.assertEqual(v['changed_file_sha256'][row['path']],row['sha256'],row['path'])
 def test_wrong_source_checkout_rejected(self):
  v=json.loads(m.IDENTITY.read_bytes())
  with self.assertRaisesRegex(ValueError,'checkout'):m.verify_source(v,lambda *a:b'wrong')
 def test_original_ci_failure_rejected(self):
  v=json.loads(m.IDENTITY.read_bytes())
  def get(path):
   n=int(path.split('/')[-1]);return dict(id=n,head_sha=m.SOURCE,path=m.RUNS[n],event='workflow_dispatch',run_attempt=1,status='completed',conclusion='failure')
  with patch.dict(os.environ,{'GITHUB_REPOSITORY':'dfcy-team/dfcy'}):
   with self.assertRaisesRegex(ValueError,'not successful'):m.verify_github(v,get)
 def test_unfrozen_production_refused(self):
  with self.assertRaisesRegex(ValueError,'not frozen'):m.verify_production({'status':'draft'}, {})
 def test_postmerge_production_bindings_and_rejections(self):
  import copy,base64,datetime,hashlib
  now=datetime.datetime.now(datetime.timezone.utc);control='c'*40;entry='bin/developer-a-ci-dispatch-v656';raw=b'#!/bin/sh\nexit 0\n';rawhash=hashlib.sha256(raw).hexdigest()
  forced='/opt/saas-collab/release-control/unified/ci-control/'+entry
  b=dict(status='PASS',formal_parent=m.PARENT,tables=445,migration_nodes=572,bytes=10,gzip_integrity='PASS',business_writes=0,sha256='b'*64)
  proof=dict(status='PASS',source_sha=m.SOURCE,tables=465,migration_nodes=601,mismatched_chunks=0,unexpected_schema_diff_count=0,constraint_violations=0,old_business_auth_and_role_grants_unchanged=True)
  r=dict(status='PASS',source=m.SOURCE,backup=b['sha256'],production_writes=0,proof=proof)
  c=dict(status='PASS',source_sha=m.SOURCE,source_tree=m.TREE,parent_sha=m.PARENT,control_sha=control,permissions_private=True,forced_command=forced,entrypoint=forced,files={entry:rawhash},entrypoint_sha256=rawhash,protected_files_sha256='e'*64)
  encode=lambda x:json.dumps(x,sort_keys=True)
  ch=hashlib.sha256(encode(c).encode()).hexdigest()
  pre=dict(status='PASS',source_sha=m.SOURCE,source_tree=m.TREE,parent_sha=m.PARENT,roles=17,protected_roles=4,production_writes=0,observed_at=(now-datetime.timedelta(seconds=30)).isoformat(),control_sha=control,server_control_contract_sha256=ch,protected_files_sha256='e'*64)
  v=dict(status='frozen',server_control_paths=[entry],proof_receipt_sha256={k:hashlib.sha256(encode(x).encode()).hexdigest() for k,x in [('backup',b),('restore',r)]})
  v['merge_policy_receipt']=json.loads(m.IDENTITY.read_bytes())['merge_policy_receipt']
  pre['merge_policy_canonical_sha256']=v['merge_policy_receipt']['canonical_sha256'];pre['merge_policy_observed_at']=(now-datetime.timedelta(seconds=20)).isoformat()
  def get(path):
   if path.startswith('commits/'):return {'sha':control}
   if path.startswith('contents/'):return dict(type='file',encoding='base64',content=base64.b64encode(raw).decode(),sha=hashlib.sha1(b'blob '+str(len(raw)).encode()+b'\0'+raw).hexdigest())
   return dict(id=123,event='workflow_dispatch',path='.github/workflows/v656-production-release.yml',head_sha=control,run_attempt=1,created_at=now.isoformat())
  def verify(cval=c,pval=pre,extra=None,verify_now=now):
   env={'EXPECTED_CONTROL_SHA':control,'V656_SERVER_CONTROL_CONTRACT_SHA256':hashlib.sha256(encode(cval).encode()).hexdigest(),'V656_PREFLIGHT_SHA256':hashlib.sha256(encode(pval).encode()).hexdigest(),'GITHUB_RUN_ID':'123','GITHUB_RUN_ATTEMPT':'1'};env.update(extra or {})
   with patch.dict(os.environ,env):return m.verify_production(v,{k:encode(x) for k,x in [('backup',b),('restore',r),('preflight',pval),('server_control',cval)]},verify_now,get)
  self.assertTrue(verify())
  self.assertTrue(verify(verify_now=now+datetime.timedelta(hours=2)))
  bad=copy.deepcopy(pre);bad['merge_policy_canonical_sha256']='0'*64
  with self.assertRaisesRegex(ValueError,'protected policy identity'):verify(pval=bad)
  bad=copy.deepcopy(pre);bad['merge_policy_observed_at']=(now-datetime.timedelta(seconds=601)).isoformat()
  with self.assertRaisesRegex(ValueError,'protected policy observation'):verify(pval=bad)
  with self.assertRaisesRegex(ValueError,'raw receipt'):verify(extra={'V656_SERVER_CONTROL_CONTRACT_SHA256':'a'*64})
  bad=copy.deepcopy(c);bad['control_sha']='d'*40
  with self.assertRaisesRegex(ValueError,'control identity'):verify(cval=bad)
  bad=copy.deepcopy(pre);bad['observed_at']=(now-datetime.timedelta(seconds=601)).isoformat()
  with self.assertRaisesRegex(ValueError,'dispatch preflight window'):verify(pval=bad)
  bad=copy.deepcopy(pre);bad['observed_at']=(now+datetime.timedelta(seconds=1)).isoformat()
  with self.assertRaisesRegex(ValueError,'future preflight'):verify(pval=bad)
  bad=copy.deepcopy(c);bad['forced_command']=forced.replace('v656','v629')
  with self.assertRaisesRegex(ValueError,'forced command path'):verify(cval=bad)
if __name__=='__main__':unittest.main()

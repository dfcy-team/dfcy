"""Consume one real V6 capture without manufacturing a global 104-job baseline."""
import copy,hashlib,json,math,os,re,sys
from pathlib import Path
from owned_source_inputs import read_private

FORMAT='owned-per-job-source.v2'
INVENTORY_SHA256='5fb369c9aee1c1697d78aa11f73200bca068d2246d1b18f20cc7a5041fe0dc19'
JOB='7fccd7fd7d8d4a4d88a8c4c1ea2e820d'
def canonical(v):return json.dumps(v,sort_keys=True,separators=(',',':'),ensure_ascii=False,allow_nan=False).encode()
def digest(v):return hashlib.sha256(canonical(v)).hexdigest()
def load_selected_v6_source(root,freeze_sha256,job_id,guard):
 root=Path(root)
 if (re.fullmatch('/opt/saas-collab/production/operations/owned-history-worker-v1/[0-9a-f]{32}/source-v6',str(root))is None
     or job_id!=JOB or re.fullmatch('[0-9a-f]{64}',str(freeze_sha256))is None or not callable(guard)):
  raise ValueError('EXACT_SELECTED_V6_CONTEXT_REQUIRED')
 def check():
  if guard()is not True:raise ValueError('SOURCE_READ_GUARD_LOST')
 check();st=root.stat()
 if root.resolve(strict=True)!=root or st.st_uid!=os.geteuid()or st.st_mode&0o077:raise ValueError('PRIVATE_SOURCE_ROOT_REQUIRED')
 identity=(st.st_dev,st.st_ino)
 freeze_raw=read_private(root/'host-freeze.json')
 if hashlib.sha256(freeze_raw).hexdigest()!=freeze_sha256:raise ValueError('SOURCE_FREEZE_CHANGED')
 freeze=json.loads(freeze_raw)
 if set(freeze)!={'format','code_sha256','entry_sha256','inputs_sha256','canonical_sha256','fixed_nonce'}or canonical(freeze)!=freeze_raw or freeze.get('format')!='owned-source-dispatch-freeze.v1'or len(freeze.get('code_sha256',{}))!=70:raise ValueError('SOURCE_V6_FREEZE_SHAPE')
 unsigned=dict(freeze);pin=unsigned.pop('canonical_sha256',None)
 if digest(unsigned)!=pin or re.fullmatch('[0-9a-f]{64}',str(freeze.get('fixed_nonce')))is None:raise ValueError('SOURCE_V6_FREEZE_DIGEST')
 if set(freeze.get('inputs_sha256',{}))!={'capture-manifest.json','inventory.json','compatibility.json'}:raise ValueError('SOURCE_V6_INPUT_SET')
 def file_pins():
  check();now=root.stat()
  if root.resolve(strict=True)!=root or(now.st_dev,now.st_ino)!=identity or now.st_uid!=os.geteuid()or now.st_mode&0o077:raise ValueError('SOURCE_NAMESPACE_CHANGED')
  if read_private(root/'host-freeze.json')!=freeze_raw:raise ValueError('SOURCE_FREEZE_CHANGED')
  if hashlib.sha256(read_private(root/'dispatcher.py',262144)).hexdigest()!=freeze['entry_sha256']:raise ValueError('SOURCE_ENTRY_CHANGED')
  for name,h in freeze['code_sha256'].items():
   if re.fullmatch(r'[A-Za-z_][A-Za-z_0-9]*\.py',name)is None:raise ValueError('SOURCE_CODE_NAME')
   if hashlib.sha256(read_private(root/'code'/name)).hexdigest()!=h:raise ValueError('SOURCE_CODE_CHANGED')
   module=sys.modules.get(name[:-3])
   if module is not None:
    path=getattr(module,'__file__',None)
    if not path or hashlib.sha256(Path(path).read_bytes()).hexdigest()!=h:raise ValueError('MIXED_SOURCE_DEPENDENCY')
  for name,h in freeze['inputs_sha256'].items():
   if hashlib.sha256(read_private(root/name)).hexdigest()!=h:raise ValueError('SOURCE_INPUT_CHANGED')
  check();return True
 file_pins();docs={}
 for n,h in freeze['inputs_sha256'].items():
  raw=read_private(root/n)
  if hashlib.sha256(raw).hexdigest()!=h:raise ValueError('SOURCE_INPUT_CHANGED')
  docs[n]=json.loads(raw)
 from materials import scopes
 from owned_source_proof_v6 import validate_manifest,verify_owned,WRAPPER_FORMAT
 from owned_selected_capture import _SelectedStore
 from baseline_proof import verify as kernel_verify,_read
 manifest=docs['capture-manifest.json'];validate_manifest(manifest);inventory=docs['inventory.json']
 if (digest(inventory)!=INVENTORY_SHA256 or manifest['inventory_sha256']!=INVENTORY_SHA256
     or len(inventory.get('jobs',[]))!=104 or inventory.get('total_rows')!=660343
     or docs['compatibility.json'].get('digest')!=manifest['compatibility_sha256']
     or manifest['execution_contract']['owner_id']!=root.parent.name):raise ValueError('ORIGINAL_V6_SOURCE_BINDING_CHANGED')
 if len(manifest['execution_contract']['code_sha256'])!=68 or any(freeze['code_sha256'].get(n)!=h for n,h in manifest['execution_contract']['code_sha256'].items()):raise ValueError('V6_ORIGINAL_EXECUTION_MAP_CHANGED')
 entries=[e for e in scopes(inventory,allow_cancelled=False)if e['scope']['job_id']==JOB]
 if len(entries)!=1 or entries[0]['scope']['rows']!=6364:raise ValueError('SELECTED_V6_SCOPE_CHANGED')
 entry=entries[0];registry=Path(manifest['registry_root'])
 if (root/'capture-failure.json').exists()or any(os.path.lexists(registry/n)for n in('pending-job.json','failure.json','active-session.json')):raise ValueError('V6_CAPTURE_NOT_CLOSED')
 intent_raw=read_private(root/'capture-intent.json');intent=json.loads(intent_raw)
 completion_raw=read_private(root/'selected-capture-complete.json');completion=json.loads(completion_raw)
 outcome_raw=read_private(root/'entry-outcome.json');outcome=json.loads(outcome_raw)
 result=completion.get('result',{})
 exact_result={'status','job_id','captured_jobs','captured_rows','receipt_sha256','exec_id','capture_seconds','read_only','original_jobs','original_rows','migration_started','sql_writes','oss_writes'}
 if (set(intent)!={'format','job_id','nonce','freeze_sha256','read_only'}or set(completion)!={'format','result','read_only','migration_started'}or set(outcome)!={'freeze_sha256','outcome','automatic_retry'}or set(result)!=exact_result
     or intent.get('read_only')is not True or result.get('read_only')is not True or result.get('migration_started')is not False or outcome.get('automatic_retry')is not False
     or any(type(result.get(n))is not int for n in('captured_jobs','captured_rows','original_jobs','original_rows','sql_writes','oss_writes'))
     or type(result.get('capture_seconds'))not in(int,float)or not math.isfinite(result['capture_seconds'])or result['capture_seconds']<0
     or canonical(intent)!=intent_raw or canonical(completion)!=completion_raw or canonical(outcome)!=outcome_raw):raise ValueError('ACTUAL_V6_COMPLETION_REQUIRED')
 if (intent.get('format')!='one-selected-source-intent.v6'or intent.get('job_id')!=JOB or intent.get('nonce')!=freeze['fixed_nonce']or intent.get('freeze_sha256')!=freeze_sha256
     or completion.get('format')!='one-selected-source-completion.v6'or completion.get('read_only')is not True or completion.get('migration_started')is not False
     or result.get('status')!='one_source_baseline_captured'or result.get('job_id')!=JOB or result.get('captured_jobs')!=1 or result.get('captured_rows')!=6364
     or result.get('original_jobs')!=104 or result.get('original_rows')!=660343 or result.get('sql_writes')!=0 or result.get('oss_writes')!=0
     or outcome.get('freeze_sha256')!=freeze_sha256 or outcome.get('outcome')!=result):raise ValueError('ACTUAL_V6_COMPLETION_REQUIRED')
 store=_SelectedStore(root/'results',inventory,INVENTORY_SHA256,guard,manifest=manifest,execution_root=registry)
 original_pin=store.pin
 def pin_store():
  file_pins();original_pin()
  for name,raw in [('capture-intent.json',intent_raw),('selected-capture-complete.json',completion_raw),('entry-outcome.json',outcome_raw)]:
   if read_private(root/name)!=raw:raise ValueError('V6_COMPLETION_CHANGED')
  if any(os.path.lexists(registry/n)for n in('pending-job.json','failure.json','active-session.json'))or os.path.lexists(root/'capture-failure.json'):raise ValueError('V6_CAPTURE_NOT_CLOSED')
  return True
 store.pin=pin_store
 def verified_record():
  pin_store();record=store.validated_record(entry)
  if digest(record)!=result['receipt_sha256']or record['exec_id']!=result['exec_id']or record['nonce']!=freeze['fixed_nonce']:raise ValueError('V6_RESULT_RECEIPT_CHANGED')
  wrapper={'format':WRAPPER_FORMAT,'source_receipt':record,'source_receipt_sha256':digest(record),'manifest_sha256':digest(manifest)}
  verify_owned(registry,manifest,entry,wrapper,kernel_verify,lambda where,n:_read(Path(where)/('session-'+n),'guardian-ticket.json')[1]);check();return record
 try:
  record=verified_record();baseline=record['baseline'];source_doc={'format':FORMAT,'inventory_sha256':INVENTORY_SHA256,'original_jobs':104,'original_rows':660343,'rows':6364,
   'jobs':[{'source_status':entry['source_status'],'scope':copy.deepcopy(entry['scope']),'rows':baseline['rows'],'primary_keys_sha256':baseline['primary_keys_sha256'],'immutable_sha256':baseline['immutable_sha256'],'semantic_sha256':baseline['semantic_sha256']}],
   'origin':{'kind':'owned-v6','receipt_sha256':digest(record),'result_root':str(root/'results'),'capture_manifest_sha256':digest(manifest),'freeze_sha256':freeze_sha256},'read_only':True,'migration_started':False,'restore_verified':False}
  def collect():
   if verified_record()!=record:raise ValueError('V6_SOURCE_BASELINE_CHANGED')
   return copy.deepcopy(source_doc)
  store.collect=collect
  class SourceView:
   __slots__=()
   def pin(self):return pin_store()
   def collect(self):return collect()
   def close(self):return store.close()
  child={n:read_private(root/'code'/n,65536)for n in manifest['code_sha256']}
  if any(hashlib.sha256(child[n]).hexdigest()!=h for n,h in manifest['code_sha256'].items()):raise ValueError('SOURCE_CHILD_CHANGED')
  return {'capture':manifest,'inventory':inventory,'document':source_doc,'document_sha256':digest(source_doc),'baseline_sources':child,'store':SourceView(),'compatibility':docs['compatibility.json'],'freeze_sha256':freeze_sha256,'source_format':FORMAT}
 except BaseException:store.close();raise

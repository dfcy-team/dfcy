import importlib.util,pathlib,tempfile,json,hashlib,unittest
from unittest.mock import patch
import sys,types
if sys.platform=="win32":sys.modules.setdefault("fcntl",types.SimpleNamespace())
p=pathlib.Path(__file__).parents[1]/'ci/v656_runtime.py';sp=importlib.util.spec_from_file_location('v656_runtime',p);m=importlib.util.module_from_spec(sp);sp.loader.exec_module(m)
class Tests(unittest.TestCase):
 def test_draft_binding_refused(self):
  with tempfile.TemporaryDirectory() as d:
   p=pathlib.Path(d)/'b';p.write_text(json.dumps({'status':'DRAFT_NOT_PRODUCTION_READY'}))
   with self.assertRaises(ValueError):m.load(str(p.resolve()),m.sha(p))
 def test_protected_drift_refused(self):
  with patch.object(m,'inspect',return_value={}),patch.object(m,'identity',return_value={'cid':'changed'}):
   with self.assertRaises(RuntimeError):m.protected({'protected_roles':['redis'],'baseline_roles':{'redis':{'cid':'original'}}})
 def test_running_or_wrong_identity_migration_is_not_terminal(self):
  import copy
  c={'candidate_platform_images':{'backend':'child'},'candidate_images':{'backend':'image'},'project':'app','official_run':123}
  x={'Id':'cid','Image':'image','ImageManifestDescriptor':{'digest':'child'},'Config':{'Labels':{'com.docker.compose.project':'app','com.docker.compose.service':'backend','com.docker.compose.oneoff':'True','com.saas.production.v656-run-id':'123'}},'State':{'Running':False,'ExitCode':0,'Status':'exited','StartedAt':'2026-12-05T00:00:00Z','FinishedAt':'2026-12-05T00:01:00Z'}}
  with patch.object(m,'inspect',return_value=x):self.assertEqual(m.migration_terminal(c,'name','cid'),{'cid':'cid','exit_code':0})
  for field,value in [('running',True),('project','other'),('image','other')]:
   bad=copy.deepcopy(x)
   if field=='running':bad['State']['Running']=value
   elif field=='project':bad['Config']['Labels']['com.docker.compose.project']=value
   else:bad['Image']=value
   with patch.object(m,'inspect',return_value=bad):
    with self.assertRaises(RuntimeError):m.migration_terminal(c,'name','cid')
 def test_wrong_image_revision_refused_before_migration(self):
  c={'candidate_images':{'backend':'b','frontend':'f'},'candidate_refs':{'backend':'bref','frontend':'fref'}}
  def image(args,*a,**kw):
   ref=args[3];return json.dumps([{'Id':'b'if ref in ('b','bref')else'f','RepoDigests':[ref],'Config':{'Labels':{'org.opencontainers.image.revision':'wrong'}}}]).encode()
  with patch.object(m.images656,'verify_daemon'),patch.object(m,'run',side_effect=image):
   with self.assertRaisesRegex(RuntimeError,'source revision'):m.candidate_image_gate(c)
 def test_parent_chain_and_new_chain_distinct(self):
  c={'project':'app','project_dir':'/control','env_file':'private','parent_env_file':'parent-private','parent_compose_files':['parent'],'compose_files':['parent','inventory','exports']}
  self.assertEqual(m.compose(c,True)[-2:],['-f','parent']);self.assertEqual(m.compose(c)[-2:],['-f','exports'])
 def test_frontend_metadata_tamper_refused_before_migration(self):
  c={'candidate_images':{'backend':'b','frontend':'f'},'candidate_refs':{'backend':'bref','frontend':'fref'}}
  def execute(args,*a,**kw):
   if args[:2]==['docker','run']:return b'wrong version metadata'
   ref=args[3];bid='b'if ref in('b','bref')else'f'
   return json.dumps([{'Id':bid,'RepoDigests':['bref'if bid=='b'else'fref'],'Config':{'Labels':{'org.opencontainers.image.revision':m.SOURCE,'org.opencontainers.image.version':'2.44.656','com.saas.release-notes-sha256':m.FRONTEND_NOTES_SHA256}}}]).encode()
  with patch.object(m.images656,'verify_daemon'),patch.object(m,'run',side_effect=execute):
   with self.assertRaisesRegex(RuntimeError,'release notes bytes'):m.candidate_image_gate(c)
 def test_frontend_notes_and_backend_map_checked_without_business_mounts(self):
  c={'candidate_images':{'backend':'b','frontend':'f'},'candidate_refs':{'backend':'bref','frontend':'fref'},'migration_files_sha256':{'apps/example/migrations/0001.py':'a'*64}}
  notes=(p.parent/'v656-release-notes.json').read_bytes()
  def execute(args,*a,**kw):
   if args[:2]==['docker','run']:
    self.assertIn('--read-only',args);self.assertIn('none',args);self.assertNotIn('-v',args);return notes
   ref=args[3];bid='b'if ref in('b','bref')else'f'
   return json.dumps([{'Id':bid,'RepoDigests':['bref'if bid=='b'else'fref'],'Config':{'Labels':{'org.opencontainers.image.revision':m.SOURCE,'org.opencontainers.image.version':'2.44.656','com.saas.release-notes-sha256':m.FRONTEND_NOTES_SHA256}}}]).encode()
  with patch.object(m.images656,'verify_daemon'),patch.object(m,'run',side_effect=execute),patch.object(m.subprocess,'run')as proc:
   m.candidate_image_gate(c)
   self.assertIn('none',proc.call_args.args[0]);self.assertEqual(json.loads(proc.call_args.kwargs['input']),c['migration_files_sha256'])
 def test_public_redirect_is_not_accepted_as_health(self):
  flags=['LIVE_READONLY_SYNC_ENABLED','INVENTORY_REMINDERS_ENABLED','OUTREACH_CYCLE_PILOT_ENABLED','MONTHLY_AFFILIATE_REFRESH_ENABLED']
  c={'app_services':['backend'],'candidate_platform_images':{'backend':'child'},'candidate_images':{'backend':'image'},'candidate_commands':{'backend':['server']},'project':'application','health_url':'http://localhost/health'}
  x={'Image':'image','ImageManifestDescriptor':{'digest':'child'},'State':{'Running':True},'Config':{'Labels':{'com.docker.compose.project':'application','com.docker.compose.service':'backend'},'Cmd':['server'],'Env':[key+'=false'for key in flags]}}
  def commands(args,*a,**kw):
   if args[0]=='curl':return b'301'
   return b'cid'if 'ps'in args else b''
  with patch.object(m,'protected'),patch.object(m,'compose',return_value=['compose']),patch.object(m,'inspect',return_value=x),patch.object(m,'run',side_effect=commands):
   with self.assertRaisesRegex(RuntimeError,'exact200'):m.health(c)
if __name__=='__main__':unittest.main()

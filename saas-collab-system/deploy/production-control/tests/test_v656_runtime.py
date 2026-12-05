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
  c={'candidate_images':{'backend':'image'},'project':'app','official_run':123}
  x={'Id':'cid','Image':'image','Config':{'Labels':{'com.docker.compose.project':'app','com.docker.compose.service':'backend','com.docker.compose.oneoff':'True','com.saas.production.v656-run-id':'123'}},'State':{'Running':False,'ExitCode':0,'Status':'exited','StartedAt':'2026-12-05T00:00:00Z','FinishedAt':'2026-12-05T00:01:00Z'}}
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
  with patch.object(m,'run',side_effect=image):
   with self.assertRaisesRegex(RuntimeError,'source revision'):m.candidate_image_gate(c)
 def test_parent_chain_and_new_chain_distinct(self):
  c={'project':'app','project_dir':'/control','env_file':'private','parent_env_file':'parent-private','parent_compose_files':['parent'],'compose_files':['parent','inventory','exports']}
  self.assertEqual(m.compose(c,True)[-2:],['-f','parent']);self.assertEqual(m.compose(c)[-2:],['-f','exports'])
if __name__=='__main__':unittest.main()

"""Exercise the execution state machine, not only its individual validators."""
import contextlib,importlib.util,json,os,pathlib,tempfile,types,unittest
from unittest.mock import patch

@unittest.skipUnless(os.name=='posix','Linux exclusive release lock required')
class Tests(unittest.TestCase):
 def setUp(self):
  p=pathlib.Path(__file__).parents[1]/'ci/v656_runtime.py';s=importlib.util.spec_from_file_location('runtime656execute',p);self.m=importlib.util.module_from_spec(s);s.loader.exec_module(self.m)
  self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);root=pathlib.Path(self.tmp.name);root.chmod(0o700);lock=root/'lock';lock.touch(mode=0o600);st=lock.stat()
  self.c={'operation_root':str(root),'release_lock':str(lock),'release_lock_identity':[st.st_dev,st.st_ino],'official_run':123,'control_sha':'control','manifest_sha256':'manifest','migration_container':'saas-v656-migrate-123','app_services':['backend','frontend']}
  self.events=[]
 @contextlib.contextmanager
 def setup_execution(self,fail_switch=False,unknown=False,fail_before=False):
  m=self.m
  def execute_command(args,*a,**kw):
   if 'run'in args:self.events.append('migration-submit');return b'cid'
   if args[:2]==['docker','wait']:self.events.append('migration-wait');return b'0'
   if 'up'in args:
    self.events.append('application-switch')
    if fail_switch:raise RuntimeError('synthetic switch failure')
   return b''
  def snapshot(c,stage):
   self.events.append('data-'+stage)
   if stage=='before'and fail_before:raise RuntimeError('synthetic before failure')
  def terminal(*a):
   if unknown:raise RuntimeError('unknown Docker state')
   return {'cid':'cid','exit_code':0}
  with contextlib.ExitStack()as stack:
   for name,fn in {'live_admission':lambda c:self.events.append('admission'),'candidate_image_gate':lambda *a:self.events.append('images'),'compose':lambda c,parent=False:['compose-parent'if parent else'compose'],'backup_gate':lambda *a:self.events.append('backup')or{'sha256':'backup'},'quiesce_workers':lambda c:self.events.append('quiesce'),'capture_data':snapshot,'compare_data':lambda *a:self.events.append('comparison'),'run':execute_command,'inspect':lambda *a:{},'migration_terminal':terminal,'health':lambda c:self.events.append('health'),'rollback':lambda c:self.events.append('parent-restore'),'retain_unknown_lock':lambda:(_ for _ in ()).throw(UnknownHeld())}.items():stack.enter_context(patch.object(m,name,side_effect=fn))
   stack.enter_context(patch.object(m.images656,'verify_rendered',return_value={}))
   stack.enter_context(patch.object(m.state656,'snapshot',return_value={'authority':True}))
   stack.enter_context(patch.object(m.state656,'commit',side_effect=lambda *a:self.events.append('metadata-commit')or{}))
   stack.enter_context(patch.object(m.state656,'restore',side_effect=lambda *a:self.events.append('metadata-restore')))
   stack.enter_context(patch.object(m.subprocess,'run',side_effect=lambda *a,**kw:self.events.append('migration-absence')or types.SimpleNamespace(returncode=1,stdout=b'[]\n',stderr=b'error: no such object: saas-v656-migrate-123\n')))
   yield
 def test_success_orders_data_proof_before_application_and_metadata(self):
  with self.setup_execution():self.m.execute('deploy',self.c)
  self.assertEqual(self.events,['admission','migration-absence','images','backup','migration-absence','quiesce','data-before','migration-submit','migration-wait','data-after','comparison','application-switch','health','metadata-commit'])
  self.assertEqual(json.loads((pathlib.Path(self.c['operation_root'])/'runtime-switch-receipt.json').read_bytes())['official_run'],123)
 def test_unknown_absence_prevents_backup_and_all_mutation(self):
  with self.setup_execution(),patch.object(self.m.subprocess,'run',return_value=types.SimpleNamespace(returncode=1,stdout=b'[]',stderr=b'permission denied')):
   with self.assertRaisesRegex(RuntimeError,'not confirmed absent'):self.m.execute('deploy',self.c)
  for event in ('backup','quiesce','migration-submit','application-switch','metadata-commit'):self.assertNotIn(event,self.events)
 def test_known_partial_switch_restores_parent_and_metadata(self):
  with self.setup_execution(fail_switch=True):
   with self.assertRaisesRegex(RuntimeError,'synthetic switch failure'):self.m.execute('deploy',self.c)
  self.assertEqual(self.events[-2:],['parent-restore','metadata-restore'])
  r=json.loads((pathlib.Path(self.c['operation_root'])/'failure-no-retry.json').read_bytes());self.assertTrue(r['parent_app_restored'])
 def test_unknown_migration_never_switches_or_releases_without_hold(self):
  with self.setup_execution(unknown=True):
   with self.assertRaises(UnknownHeld):self.m.execute('deploy',self.c)
  self.assertNotIn('application-switch',self.events);self.assertNotIn('parent-restore',self.events)
  r=json.loads((pathlib.Path(self.c['operation_root'])/'failure-no-retry.json').read_bytes());self.assertIsNone(r['migration_terminal']);self.assertTrue(r['no_retry'])
 def test_pre_migration_failure_restores_quiesced_parent(self):
  with self.setup_execution(fail_before=True):
   with self.assertRaisesRegex(RuntimeError,'synthetic before failure'):self.m.execute('deploy',self.c)
  self.assertNotIn('migration-submit',self.events);self.assertEqual(self.events[-2:],['parent-restore','metadata-restore'])

class UnknownHeld(RuntimeError):pass
if __name__=='__main__':unittest.main()

import hashlib,importlib.util,json,os,pathlib,tempfile,unittest
from unittest.mock import patch

@unittest.skipUnless(os.name=='posix','Linux private metadata semantics')
class Tests(unittest.TestCase):
 def setUp(self):
  p=pathlib.Path(__file__).parents[1]/'ci/v656_state.py';s=importlib.util.spec_from_file_location('state656',p);self.m=importlib.util.module_from_spec(s);s.loader.exec_module(self.m)
  self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);r=pathlib.Path(self.tmp.name);(r/'op').mkdir(mode=0o700)
  parent=json.dumps({'release_sha':'parent'}).encode();self.m.write(r/'current',parent)
  self.c=dict(operation_root=str(r/'op'),current_metadata=str(r/'current'),previous_metadata=str(r/'previous'),current_metadata_sha256=hashlib.sha256(parent).hexdigest(),previous_metadata_sha256=None,parent='parent',source='candidate',official_run=123,control_sha='control',manifest_sha256='manifest',migration_sha256='migration',included_versions=list(range(630,657)),candidate_refs={'backend':'backendref','frontend':'frontendref'},redis_ref='redisref')
 def test_commit_and_restore_without_old_previous(self):
  c=self.c;s=self.m.snapshot(c);self.m.commit(c,s)
  self.assertEqual(json.loads(pathlib.Path(c['current_metadata']).read_bytes())['release_sha'],'candidate')
  self.m.restore(c,s);self.assertEqual(self.m.digest(pathlib.Path(c['current_metadata']).read_bytes()),s['parent_sha256']);self.assertFalse(pathlib.Path(c['previous_metadata']).exists())
 def test_old_previous_preserved(self):
  c=self.c;raw=b'{"release_sha":"older"}';self.m.write(c['previous_metadata'],raw);c['previous_metadata_sha256']=self.m.digest(raw)
  s=self.m.snapshot(c);self.m.commit(c,s);self.m.restore(c,s);self.assertEqual(pathlib.Path(c['previous_metadata']).read_bytes(),raw)
 def test_partial_metadata_commit_can_restore(self):
  c=self.c;s=self.m.snapshot(c);original=self.m.write
  def fail_current(path,raw,exclusive=True):
   if str(path)==c['current_metadata']:raise OSError('synthetic write failure')
   return original(path,raw,exclusive)
  with patch.object(self.m,'write',side_effect=fail_current):
   with self.assertRaises(OSError):self.m.commit(c,s)
  self.m.restore(c,s);self.assertFalse(pathlib.Path(c['previous_metadata']).exists())
 def test_foreign_current_not_overwritten(self):
  c=self.c;s=self.m.snapshot(c);self.m.write(c['current_metadata'],b'{"release_sha":"foreign"}',False)
  with self.assertRaisesRegex(RuntimeError,'foreign metadata'):self.m.restore(c,s)
 def test_existing_snapshot_not_replaced(self):
  s=self.m.snapshot(self.c)
  with self.assertRaises(FileExistsError):self.m.snapshot(self.c)

if __name__=='__main__':unittest.main()

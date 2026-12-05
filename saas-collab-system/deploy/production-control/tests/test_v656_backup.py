import importlib.util,json,os,pathlib,tempfile,unittest,sys
@unittest.skipUnless(os.name=='posix','Linux inherited flock semantics')
class Tests(unittest.TestCase):
 def setUp(self):
  p=pathlib.Path(__file__).parents[1]/'ci/v656_backup.py';s=importlib.util.spec_from_file_location('backup656',p);self.m=importlib.util.module_from_spec(s);s.loader.exec_module(self.m)
 def test_wrong_config_rejected_before_export(self):
  with self.assertRaisesRegex(ValueError,'canonical hash'):self.m.execute({},-1,'wrong')
 def test_same_inherited_description_required(self):
  import fcntl
  with tempfile.TemporaryDirectory()as d:
   p=pathlib.Path(d)/'lock';p.touch(mode=0o600)
   with p.open('r')as owner,p.open('r')as independent:
    s=os.fstat(owner.fileno());expected={'dev':s.st_dev,'inode':s.st_ino};fcntl.flock(owner,fcntl.LOCK_EX|fcntl.LOCK_NB)
    self.m.inherited_release_lock(owner.fileno(),p,expected)
    with self.assertRaisesRegex(RuntimeError,'exclusive release lock missing'):self.m.inherited_release_lock(independent.fileno(),p,expected)
 def test_export_child_receives_lock_descriptor(self):
  with tempfile.TemporaryDirectory()as d:
   p=pathlib.Path(d)/'lock';p.touch(mode=0o600)
   with p.open('r')as f:
    self.m.run_group([sys.executable,'-I','-B','-c','import os,sys;os.fstat(int(sys.argv[1]))',str(f.fileno())],env=dict(os.environ),timeout=10,lock_fds=(f.fileno(),))
 def test_failed_export_rejected(self):
  import subprocess
  with self.assertRaises(subprocess.CalledProcessError):self.m.run_group([sys.executable,'-I','-B','-c','raise SystemExit(7)'],env=dict(os.environ),timeout=10)

if __name__=='__main__':unittest.main()

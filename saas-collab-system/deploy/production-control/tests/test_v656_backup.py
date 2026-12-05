import importlib.util,json,os,pathlib,tempfile,unittest,sys
from unittest.mock import patch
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
 def test_all_three_original_locks_held_before_any_capture_or_export(self):
  import fcntl
  m=self.m
  with tempfile.TemporaryDirectory()as d:
   root=pathlib.Path(d);root.chmod(0o700);paths=[root/name for name in ('release','registration','shared-ledger')]
   for p in paths:p.touch(mode=0o600)
   pins={str(p):{'dev':p.stat().st_dev,'inode':p.stat().st_ino}for p in paths}
   pointer=root/'current';pointer.write_text(json.dumps({'release_sha':'0f02d918cde6d6bce4ea02e04ca8eb5a2eb6dde5'}));program=root/'backup';program.write_bytes(b'placeholder-executable-not-run')
   c={'review_status':'REVIEWED_SINGLE_OFFICIAL_LOCKED_BACKUP','formal_parent':'0f02d918cde6d6bce4ea02e04ca8eb5a2eb6dde5','overlay_commit':'0f02d918cde6d6bce4ea02e04ca8eb5a2eb6dde5','source_commit':'84bd0f9a01e8f0e484625b0fe0ec5014e7deee14','official_run_id':123,'attempt':1,'control_sha':'c'*40,'manifest_sha256':'a'*64,'migration_sha256':'b'*64,'roles':{str(i):{}for i in range(17)},'tables':445,'migration_count':572,'source_checks':{'guard':'hash'},'operation_root':str(root),'formal_pointer':str(pointer),'backup_program':str(program),'protected_files':{str(pointer):m.digest(pointer),str(program):m.digest(program)},'release_lock':str(paths[0]),'release_lock_identity':pins[str(paths[0])],'backup_lock':str(paths[1]),'locks':[str(p)for p in paths],'lock_identities':pins}
   class StopAfterLockProof(RuntimeError):pass
   def capture(_):
    held=set()
    for info in pathlib.Path('/proc/self/fdinfo').iterdir():
     try:lines=info.read_text().splitlines()
     except FileNotFoundError:continue
     for line in lines:
      row=line.split()
      if len(row)>=7 and row[0]=='lock:'and row[2:5]==['FLOCK','ADVISORY','WRITE']:held.add(int(row[6].split(':')[2]))
    self.assertTrue({p.stat().st_ino for p in paths}<=held)
    raise StopAfterLockProof()
   with paths[0].open('r')as owner:
    fcntl.flock(owner,fcntl.LOCK_EX|fcntl.LOCK_NB)
    with patch.object(m,'capture',side_effect=capture):
     with self.assertRaises(StopAfterLockProof):m.execute(c,owner.fileno(),m.canon(c))
    for p in paths[1:]:
     with p.open('r')as f:fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB)

if __name__=='__main__':unittest.main()

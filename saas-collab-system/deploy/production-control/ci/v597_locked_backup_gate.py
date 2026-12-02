#!/usr/bin/env python3
"""V597 hook: invoked by unchanged production-deploy after its exclusive lock."""
import hashlib,json,os,pathlib,subprocess,sys
P=pathlib.Path
ORIGINAL='/opt/saas-collab/release-control/unified/ci-control/bin/production-backup'
ORIGINAL_SHA='37f681539f07f326c534fb276d381593234395458da727e359a82f3b545bf33f'
def sha(p):
 with P(p).open('rb')as f:return hashlib.file_digest(f,'sha256').hexdigest()
def canon(x):return hashlib.sha256(json.dumps(x,sort_keys=True,separators=(',',':')).encode()).hexdigest()
def verify_backup(c):
 backup=P(c['backup_path']);assert backup.is_file() and not backup.is_symlink() and backup.stat().st_size==c['backup_bytes'] and sha(backup)==c['backup_sha256'],'backup identity changed'
def original_backup(args,fd):
 return subprocess.Popen([ORIGINAL,*args],pass_fds=(fd,)).wait()
def locked_ancestor(lock,proc=P('/proc'),deploy_path=None,deploy_sha=None):
 assert deploy_path and deploy_sha and sha(deploy_path)==deploy_sha,'unpinned deployment ancestor'
 st=P(lock).stat();pid=os.getppid();ancestors={}
 while pid>1:
  raw=(proc/str(pid)/'stat').read_text();fields=raw[raw.rfind(')')+2:].split();ancestors[pid]=(proc/str(pid)/'cmdline').read_bytes().split(b'\0');pid=int(fields[1])
 # util-linux flock exits after locking an inherited open-file description.
 # Its stale helper PID may be nonzero or namespace0. fdinfo
 # proves that the SAME inherited description, not another open(), owns WRITE.
 fd=int(os.environ['RELEASE_LOCK_FD']);opened=os.fstat(fd)
 assert (opened.st_dev,opened.st_ino)==(st.st_dev,st.st_ino)
 def lock_record(path):
  for line in path.read_text().splitlines():
   row=line.split()
   if len(row)>=7 and row[0]=='lock:' and row[2:5]==['FLOCK','ADVISORY','WRITE'] and row[5].isdigit():
    major,minor,inode=row[6].split(':')
    if (int(major,16),int(minor,16),int(inode))==(os.major(st.st_dev),os.minor(st.st_dev),st.st_ino):return row[2:]
  raise AssertionError('inherited WRITE lock record missing')
 own=lock_record(proc/'self/fdinfo'/str(fd))
 assert deploy_path and deploy_sha and sha(deploy_path)==deploy_sha,'unpinned deployment ancestor'
 for pid,args in ancestors.items():
  if os.fsencode(deploy_path) not in args:continue
  ancestor=(proc/str(pid)/'fd'/str(fd)).stat()
  assert (ancestor.st_dev,ancestor.st_ino)==(st.st_dev,st.st_ino)
  assert lock_record(proc/str(pid)/'fdinfo'/str(fd))==own
  return fd,pid
 raise AssertionError('exclusive production lock ancestor absent')
def verify(c):
 fd,owner=locked_ancestor(c['lock_path'],deploy_path=c['deploy_program'],deploy_sha=c['deploy_program_sha256'])
 assert sha(ORIGINAL)==ORIGINAL_SHA
 for path,digest in c['protected_files'].items():assert sha(path)==digest,path
 assert json.loads(P(c['formal_pointer']).read_bytes())['release_sha']==c['formal_parent']
 roles={}
 for x in json.loads(subprocess.check_output(['docker','inspect']+list(c['roles']),timeout=30)):
  assert x['State']['Running'] and x['State'].get('Health',{}).get('Status') in (None,'healthy')
  roles[x['Name'].lstrip('/') ]={'cid':x['Id'],'image':x['Image'],'config':canon(x['Config']),'host':canon(x['HostConfig']),'mounts':canon(sorted(x['Mounts'],key=lambda m:m['Destination'])),'started_at':x['State']['StartedAt']}
 assert len(roles)==14 and roles==c['roles'],'14-role binding drift'
 verify_backup(c)
 return fd,owner
def main():
 assert len(sys.argv)==3 and sys.argv[1]=='--release-sha'
 binding=P(__file__).with_suffix('.binding.json');assert not binding.is_symlink() and binding.stat().st_uid==0 and binding.stat().st_mode&0o077==0
 c=json.loads(binding.read_bytes());assert sys.argv[2]==c['candidate_source']
 fd,owner=verify(c);audit=P(c['audit_root'])/('locked-backup-'+sys.argv[2]+'.json');assert audit.parent.is_dir()
 out=os.open(audit,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600)
 with os.fdopen(out,'w')as f:json.dump({'status':'LOCKED_GATE_PASS_BEFORE_REAL_BACKUP','lock_owner':owner,'candidate_source':sys.argv[2],'binding_sha256':sha(binding)},f);f.flush();os.fsync(f.fileno())
 # Fixed original executable, unchanged arguments, inherited same lock; no hook recursion.
 return original_backup(sys.argv[1:],fd)
if __name__=='__main__':sys.exit(main())

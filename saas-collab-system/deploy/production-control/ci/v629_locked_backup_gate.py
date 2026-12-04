#!/usr/bin/env python3
"""V629 hook: invoked by unchanged production-deploy after its exclusive lock."""
import hashlib,json,os,pathlib,subprocess,sys
if __debug__ is False: raise RuntimeError('python -O is forbidden')
P=pathlib.Path
ORIGINAL='/opt/saas-collab/release-control/unified/ci-control/bin/production-backup'
ORIGINAL_SHA='37f681539f07f326c534fb276d381593234395458da727e359a82f3b545bf33f'
def sha(p):
 with P(p).open('rb')as f:return hashlib.file_digest(f,'sha256').hexdigest()
def canon(x):return hashlib.sha256(json.dumps(x,sort_keys=True,separators=(',',':')).encode()).hexdigest()
def readonly_database_probe(backend, expected_tables, expected_nodes, expected_enabled_jobs):
 # Execute only bounded aggregate reads through Django's existing connection.
 code = r'''import json
from django.db import connection
from apps.integrations.models import SyncJob
connection.ensure_connection()
try:
 with connection.cursor() as cursor:
  cursor.execute('SET SESSION TRANSACTION READ ONLY')
  cursor.execute('START TRANSACTION WITH CONSISTENT SNAPSHOT')
  cursor.execute("SELECT COUNT(*) FROM information_schema.tables WHERE table_schema=DATABASE() AND table_type='BASE TABLE'")
  tables=cursor.fetchone()[0]
  cursor.execute('SELECT COUNT(*) FROM django_migrations')
  nodes=cursor.fetchone()[0]
  enabled=SyncJob.objects.filter(is_enabled=True).count()
  result={'tables':tables,'migration_nodes':nodes,'enabled_sync_jobs':enabled}
finally:
 connection.rollback()
 connection.close()
print(json.dumps(result,sort_keys=True))
'''
 result=subprocess.check_output(['docker','exec',backend,'python','manage.py','shell','-c',code],timeout=60,stderr=subprocess.DEVNULL,text=True)
 row=json.loads(result.strip().splitlines()[-1])
 assert row=={'tables':expected_tables,'migration_nodes':expected_nodes,'enabled_sync_jobs':expected_enabled_jobs},'read-only database aggregate mismatch'
 return row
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
  assert x['State']['Running'] and not x['State'].get('OOMKilled',False) and x['State'].get('Health',{}).get('Status') in (None,'healthy')
  destinations=[m['Destination'] for m in x['Mounts']]
  assert len(destinations)==len(set(destinations)),'duplicate mount destination'
  roles[x['Name'].lstrip('/') ]={'cid':x['Id'],'image':x['Image'],'config':canon(x['Config']),'host':canon(x['HostConfig']),'mounts':canon(sorted(x['Mounts'],key=lambda m:m['Destination'])),'started_at':x['State']['StartedAt']}
 assert len(roles)==16 and roles==c['roles'],'16-role pre-deploy baseline binding drift'
 verify_backup(c)
 readonly_database_probe(c['database_backend'],c['expected_tables'],c['expected_nodes'],c['expected_enabled_sync_jobs'])
 return fd,owner
def main():
 import argparse
 parser=argparse.ArgumentParser();parser.add_argument('--check-candidate',action='store_true');parser.add_argument('--release-sha',required=True);parser.add_argument('--backend-image',required=True);parser.add_argument('--frontend-image',required=True);parser.add_argument('--redis-image',required=True);parser.add_argument('--migration-sha256',required=True);parser.add_argument('--manifest-sha256',required=True);args=parser.parse_args()
 binding=P(__file__).with_name('v629-locked-backup-binding.json');assert not binding.is_symlink() and binding.stat().st_uid==0 and binding.stat().st_mode&0o077==0
 c=json.loads(binding.read_bytes());assert c['status']=='FROZEN_REVIEWED'
 for actual,key in [(args.release_sha,'candidate_source'),(args.backend_image,'backend_image'),(args.frontend_image,'frontend_image'),(args.redis_image,'redis_image'),(args.migration_sha256,'migration_sha256'),(args.manifest_sha256,'manifest_sha256')]:
  assert actual and actual==c[key],key+' differs from frozen official artifact'
 if args.check_candidate:return 0
 fd,owner=verify(c);audit_root=P(c['audit_root']);assert audit_root.is_dir() and not audit_root.is_symlink() and audit_root.stat().st_uid==0 and audit_root.stat().st_mode&0o777==0o700
 audit=audit_root/('locked-backup-'+args.release_sha+'.json')
 out=os.open(audit,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600)
 with os.fdopen(out,'w')as f:json.dump({'status':'LOCKED_GATE_PASS_BEFORE_REAL_BACKUP','lock_owner':owner,'candidate_source':args.release_sha,'binding_sha256':sha(binding)},f);f.flush();os.fsync(f.fileno())
 dfd=os.open(audit_root,os.O_RDONLY|os.O_DIRECTORY);os.fsync(dfd);os.close(dfd)
 # Fixed original executable, unchanged arguments, inherited same lock; no hook recursion.
 return original_backup(['--release-sha',args.release_sha],fd)
if __name__=='__main__':sys.exit(main())

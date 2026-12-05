"""Durable CI runtime metadata snapshots. Does not write business ledgers."""
import datetime,hashlib,json,os,pathlib,stat,tempfile
P=pathlib.Path

def digest(raw):return hashlib.sha256(raw).hexdigest()

def private_read(path):
 path=P(path)
 if path.resolve()!=path:raise ValueError('metadata path alias')
 fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW)
 try:
  s=os.fstat(fd)
  if not stat.S_ISREG(s.st_mode) or s.st_uid!=os.getuid() or stat.S_IMODE(s.st_mode)!=0o600:raise ValueError('private metadata')
  with os.fdopen(fd,'rb',closefd=False)as f:return f.read()
 finally:os.close(fd)

def fsync_dir(path):
 fd=os.open(P(path),os.O_RDONLY|os.O_DIRECTORY)
 try:os.fsync(fd)
 finally:os.close(fd)

def write(path,raw,exclusive=True):
 path=P(path)
 if path.parent.resolve()!=path.parent:raise ValueError('metadata parent alias')
 fd,tmp=tempfile.mkstemp(prefix='.v656-state-',dir=path.parent)
 try:
  with os.fdopen(fd,'wb')as f:f.write(raw);f.flush();os.fsync(f.fileno())
  if exclusive:os.link(tmp,path,follow_symlinks=False)
  else:
   if path.exists():private_read(path)
   os.replace(tmp,path)
  fsync_dir(path.parent)
 finally:
  try:os.unlink(tmp)
  except FileNotFoundError:pass

def snapshot(c):
 root=P(c['operation_root']);current=private_read(c['current_metadata'])
 if digest(current)!=c['current_metadata_sha256'] or json.loads(current)['release_sha']!=c['parent']:raise RuntimeError('parent metadata drift')
 previous=P(c['previous_metadata']);exists=previous.exists()
 old=private_read(previous)if exists else None
 if (digest(old)if old is not None else None)!=c['previous_metadata_sha256']:raise RuntimeError('previous metadata drift')
 write(root/'parent-metadata.json',current)
 if old is not None:write(root/'previous-metadata.json',old)
 value={'parent_sha256':digest(current),'previous_existed':exists,'previous_sha256':digest(old)if old is not None else None,'official_run_id':c['official_run'],'control_sha':c['control_sha'],'manifest_sha256':c['manifest_sha256']}
 write(root/'metadata-recovery-authority.json',json.dumps(value,sort_keys=True).encode())
 return value

def commit(c,state):
 root=P(c['operation_root']);parent=private_read(root/'parent-metadata.json')
 if digest(parent)!=state['parent_sha256'] or digest(private_read(c['current_metadata']))!=state['parent_sha256']:raise RuntimeError('metadata commit parent drift')
 previous=P(c['previous_metadata']);prior=private_read(previous)if previous.exists()else None
 if (digest(prior)if prior is not None else None)!=state['previous_sha256']:raise RuntimeError('metadata commit previous drift')
 value={'schema_version':1,'environment':'production','release_sha':c['source'],'backend_image':c['candidate_refs']['backend'],'frontend_image':c['candidate_refs']['frontend'],'redis_image':c['redis_ref'],'migration_sha256':c['migration_sha256'],'manifest_sha256':c['manifest_sha256'],'official_run_id':c['official_run'],'controller_sha':c['control_sha'],'included_versions':c['included_versions'],'action':'deploy','completed_at':datetime.datetime.now(datetime.timezone.utc).isoformat()}
 raw=json.dumps(value,sort_keys=True).encode()
 write(previous,parent,False)
 write(c['current_metadata'],raw,False)
 return {'current_sha256':digest(raw),'previous_sha256':digest(parent)}

def restore(c,state):
 """Called only after the parent application has been restored and is healthy."""
 root=P(c['operation_root']);parent=private_read(root/'parent-metadata.json')
 if digest(parent)!=state['parent_sha256']:raise RuntimeError('parent recovery authority drift')
 current=private_read(c['current_metadata']);v=json.loads(current)
 if digest(current)!=state['parent_sha256'] and (v.get('release_sha')!=c['source'] or v.get('official_run_id')!=c['official_run'] or v.get('manifest_sha256')!=c['manifest_sha256']):raise RuntimeError('foreign metadata; manual recovery required')
 write(c['current_metadata'],parent,False)
 previous=P(c['previous_metadata']);old=private_read(previous)if previous.exists()else None
 allowed={state['parent_sha256'],state['previous_sha256']}
 if (digest(old)if old is not None else None)not in allowed:raise RuntimeError('foreign previous metadata')
 if state['previous_existed']:
  raw=private_read(root/'previous-metadata.json')
  if digest(raw)!=state['previous_sha256']:raise RuntimeError('previous recovery authority drift')
  write(previous,raw,False)
 elif previous.exists():previous.unlink();fsync_dir(previous.parent)

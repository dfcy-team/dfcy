"""Single-use locked backup. Uploaded only after independent review."""
import datetime, fcntl, gzip, hashlib, json, os, pathlib, re, shutil, subprocess, sys, tempfile, signal, time
P = pathlib.Path

def digest(p):
    with P(p).open('rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()

def canon(x):
    return hashlib.sha256(json.dumps(x, sort_keys=True, separators=(',', ':')).encode()).hexdigest()

def publish(p, data):
    p = P(p)
    raw = json.dumps(data, sort_keys=True).encode()
    fd, tmp = tempfile.mkstemp(prefix='.receipt-', dir=p.parent)
    try:
        with os.fdopen(fd, 'wb') as f:
            f.write(raw)
            f.flush()
            os.fsync(f.fileno())
        os.link(tmp, p, follow_symlinks=False)
        fsync_directory(p.parent)
    finally:
        os.unlink(tmp)
        fsync_directory(p.parent)

def fsync_directory(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)

def capture(expected):
    actual = {}
    for x in json.loads(subprocess.check_output(['docker', 'inspect'] + list(expected), timeout=30)):
        assert x['State']['Running'] and x['State'].get('Health', {}).get('Status') in (None, 'healthy')
        assert len({m['Destination'] for m in x['Mounts']}) == len(x['Mounts']), 'Duplicate mount destination'
        actual[x['Name'].lstrip('/')] = {'cid': x['Id'], 'image': x['Image'], 'started_at': x['State']['StartedAt'], 'pid': x['State']['Pid'], 'config': canon(x['Config']), 'host': canon(x['HostConfig']), 'mounts': canon(sorted(x['Mounts'], key=lambda v: v['Destination']))}
    assert actual == expected, 'Runtime changed'
    return actual

def run_group(argv, *, env, timeout, lock_fds=()):
    """Never release caller's locks while an exporter process can still run."""

    def interrupted(signum, frame):
        raise InterruptedError('Exporter interrupted')
    previous = signal.signal(signal.SIGTERM, interrupted)
    previous_int = signal.getsignal(signal.SIGINT)
    try:
        p = subprocess.Popen(argv, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True, pass_fds=tuple(lock_fds))
    except BaseException:
        signal.signal(signal.SIGTERM, previous)
        raise
    try:
        deadline = time.monotonic() + timeout
        rc = p.wait(timeout=timeout)
        if rc:
            raise subprocess.CalledProcessError(rc, argv)
        while group_live(p.pid):
            if time.monotonic() >= deadline:
                raise subprocess.TimeoutExpired(argv, timeout)
            time.sleep(0.1)
    except BaseException:
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        for sig, grace in ((signal.SIGTERM, 10), (signal.SIGKILL, 20)):
            try:
                os.killpg(p.pid, sig)
            except ProcessLookupError:
                pass
            deadline = time.monotonic() + grace
            while time.monotonic() < deadline:
                p.poll()
                if not group_live(p.pid):
                    break
                time.sleep(0.1)
        while group_live(p.pid):
            time.sleep(1)
        p.wait()
        signal.signal(signal.SIGTERM, previous)
        signal.signal(signal.SIGINT, previous_int)
        raise
    signal.signal(signal.SIGTERM, previous)
    signal.signal(signal.SIGINT, previous_int)

def group_live(pgid):
    for item in P('/proc').iterdir():
        if not item.name.isdecimal():
            continue
        try:
            raw = (item / 'stat').read_text()
            fields = raw[raw.rfind(')') + 2:].split()
            if int(fields[2]) == pgid and fields[0] not in ('Z', 'X'):
                return True
        except (FileNotFoundError, ProcessLookupError):
            continue
    return False

import stat

def inherited_release_lock(fd,path,expected):
 st=os.fstat(fd);target=P(path).stat()
 if not stat.S_ISREG(st.st_mode) or (st.st_dev,st.st_ino)!=(target.st_dev,target.st_ino) or (st.st_dev,st.st_ino)!=(expected['dev'],expected['inode']):raise ValueError('inherited release lock identity')
 for line in P('/proc/self/fdinfo/'+str(fd)).read_text().splitlines():
  row=line.split()
  if len(row)>=7 and row[0]=='lock:' and row[2:5]==['FLOCK','ADVISORY','WRITE']:
   major,minor,inode=row[6].split(':')
   if (int(major,16),int(minor,16),int(inode))==(os.major(st.st_dev),os.minor(st.st_dev),st.st_ino):return
 raise RuntimeError('same inherited exclusive release lock missing')

def execute(c,release_fd,expected_sha):
 if sys.flags.optimize or not __debug__:raise RuntimeError('optimized verification forbidden')
 if canon(c)!=expected_sha:raise ValueError('official backup config canonical hash')
 if c['review_status']!='REVIEWED_SINGLE_OFFICIAL_LOCKED_BACKUP' or c['formal_parent']!='0f02d918cde6d6bce4ea02e04ca8eb5a2eb6dde5' or c['overlay_commit']!=c['formal_parent'] or c['source_commit']!='84bd0f9a01e8f0e484625b0fe0ec5014e7deee14':raise ValueError('official backup source binding')
 if type(c['official_run_id'])is not int or c['official_run_id']<=0 or c['attempt']!=1 or not re.fullmatch('[a-f0-9]{40}',c['control_sha']) or any(not re.fullmatch('[a-f0-9]{64}',c[k])for k in ('manifest_sha256','migration_sha256')):raise ValueError('official run fingerprints')
 if len(c['roles'])!=17 or c['tables']!=445 or c['migration_count']!=572 or not c['source_checks']:raise ValueError('parent baseline')
 root=P(c['operation_root'])
 if root.resolve()!=root or root.stat().st_uid!=0 or root.stat().st_mode&0o777!=0o700:raise ValueError('private backup operation')
 if c['formal_pointer'] not in c['protected_files'] or c['backup_program'] not in c['protected_files']:raise ValueError('protected program/pointer')
 inherited_release_lock(release_fd,c['release_lock'],c['release_lock_identity'])
 if c['backup_lock']==c['release_lock']:raise ValueError('separate backup lock required')
 if len(c['locks'])!=3 or len(set(c['locks']))!=3 or c['release_lock']not in c['locks'] or c['backup_lock']not in c['locks']:raise ValueError('complete original three-lock scope required')
 additional_fds=[]
 try:
  for name in c['locks']:
   if name==c['release_lock']:continue
   fd=os.open(name,os.O_RDONLY|os.O_NOFOLLOW);additional_fds.append(fd)
   st=os.fstat(fd);pin=c['lock_identities'][name]
   if not stat.S_ISREG(st.st_mode) or (st.st_dev,st.st_ino)!=(pin['dev'],pin['inode']):raise ValueError('backup shared lock identity')
   fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
  locks=[release_fd,*additional_fds]
  for path, h in c['protected_files'].items():
      assert digest(path) == h, path
  assert json.loads(P(c['formal_pointer']).read_bytes())['release_sha'] == c['formal_parent']
  capture(c['roles'])
  for rel, h in c['source_checks'].items():
      assert hashlib.sha256(subprocess.check_output(['docker', 'exec', 'application-backend-1', 'cat', '/app/' + rel], timeout=15)).hexdigest() == h
  directory = P(c['backup_directory'])
  assert directory.is_dir() and (not directory.is_symlink())
  assert shutil.disk_usage(directory).free >= c['minimum_free_bytes']
  old = {str(p): (p.stat().st_size, p.stat().st_mtime_ns) for p in directory.glob('*.sql.gz') if not p.is_symlink()}
  intent = root / 'backup-intent.json'
  receipt = root / 'backup-terminal.json'
  assert not receipt.exists()
  publish(intent, {'status': 'INTENT_DO_NOT_RETRY', 'config_sha256': expected_sha, 'at': datetime.datetime.now(datetime.timezone.utc).isoformat()})
  try:
      stage = P(tempfile.mkdtemp(prefix='.v656-parent629-backup-', dir=directory))
      stage.chmod(448)
      run_group([c['backup_program'], '--release-sha', c['formal_parent']], env=dict(os.environ, PRODUCTION_BACKUP_DIR=str(stage)), timeout=2400, lock_fds=tuple(locks))
      files = list(stage.glob('*-' + c['formal_parent'] + '.sql.gz'))
      assert len(files) == 1
      dump = files[0]
      assert dump.is_file() and (not dump.is_symlink())
      dump.chmod(384)
      subprocess.run(['gzip', '-t', str(dump)], check=True, timeout=180)
      tables = []
      nodes = []
      footer = False
      with gzip.open(dump, 'rb') as f:
          for line in f:
              if line.startswith(b'CREATE TABLE `'):
                  tables.append(line.split(b'`')[1].decode())
              if line.startswith(b'-- Dump completed on '):
                  footer = True
              if line.startswith(b'INSERT INTO `django_migrations` VALUES '):
                  nodes.extend(re.findall(b"\\(\\d+,'([^']+)','([^']+)','[^']+'\\)", line))
      assert footer and len(tables) == c['tables'] and (canon(sorted(tables)) == c['table_names_sha256'])
      assert len(nodes) == c['migration_count'] and canon([{'app': a.decode(), 'name': n.decode()} for a, n in sorted(nodes)]) == c['applied_nodes_sha256']
      for path, v in old.items():
          p = P(path)
          assert p.is_file() and (p.stat().st_size, p.stat().st_mtime_ns) == v
      for path, h in c['protected_files'].items():
          assert digest(path) == h
      for rel, h in c['source_checks'].items():
          assert hashlib.sha256(subprocess.check_output(['docker', 'exec', 'application-backend-1', 'cat', '/app/' + rel], timeout=15)).hexdigest() == h
      capture(c['roles'])
      target = directory / ('v656-parent629-' + expected_sha[:16] + '-' + c['formal_parent'] + '.sql.gz')
      assert not target.exists()
      with dump.open('rb') as f:
          os.fsync(f.fileno())
      fsync_directory(stage)
      os.link(dump, target, follow_symlinks=False)
      fsync_directory(directory)
      publish(receipt, {'status': 'PASS', 'path': str(target), 'sha256': digest(target), 'bytes': target.stat().st_size, 'tables': len(tables), 'migration_nodes': len(nodes), 'gzip_integrity': 'PASS', 'config_sha256': expected_sha, 'formal_parent': c['formal_parent'], 'overlay_commit': c['overlay_commit'], 'source_commit': c['source_commit'], 'private_stage_retained': True, 'business_writes': 0, 'official_run_id': c['official_run_id'], 'control_sha': c['control_sha'], 'manifest_sha256': c['manifest_sha256'], 'migration_sha256': c['migration_sha256']})
  except BaseException as e:
      publish(receipt, {'status': 'FAILED_DO_NOT_RETRY', 'error_type': type(e).__name__, 'config_sha256': expected_sha})
      raise
  return json.loads(receipt.read_bytes())
 finally:
  for fd in reversed(additional_fds):os.close(fd)

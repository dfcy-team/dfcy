"""Frozen one-job readonly dispatcher; independent of application container IDs."""
import argparse,datetime,fcntl,functools,hashlib,json,os,re,shutil,stat,sys,time
from pathlib import Path

def canonical(value):
    return json.dumps(value,sort_keys=True,separators=(',',':'),ensure_ascii=False,allow_nan=False).encode()

def read(path,limit=1048576):
    if path.resolve(strict=True)!=path:raise ValueError('SOURCE_PATH_CHANGED')
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    try:
        a=os.fstat(fd)
        if not stat.S_ISREG(a.st_mode)or a.st_uid!=0 or a.st_nlink!=1 or a.st_mode&0o077 or a.st_size>limit:raise ValueError('PRIVATE_SOURCE_REQUIRED')
        raw=os.read(fd,limit+1);b=os.fstat(fd);c=path.stat()
        identity=lambda s:(s.st_dev,s.st_ino,s.st_size,s.st_mtime_ns,s.st_ctime_ns)
        if len(raw)!=a.st_size or identity(a)!=identity(b)or identity(b)!=identity(c):raise ValueError('SOURCE_CHANGED')
        return raw
    finally:os.close(fd)

def prepare_window():
    t=datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8))).time()
    return t>=datetime.time(21,15)or t<datetime.time(4,40)

def resources():
    mem=dict(line.split(':',1)for line in Path('/proc/meminfo').read_text().splitlines())
    if int(mem['MemAvailable'].split()[0])*1024<(384+512)*1024**2 or shutil.disk_usage('/').free<20*1024**3:return False
    def sample():
        values=list(map(int,Path('/proc/stat').read_text().splitlines()[0].split()[1:9]));return sum(values),values[3]+values[4]
    first=sample();time.sleep(.25);last=sample();cores=len(os.sched_getaffinity(0))
    return cores>=2 and last[0]>first[0] and cores*(last[1]-first[1])/(last[0]-first[0])>=2

def main():
    parser=argparse.ArgumentParser();parser.add_argument('--root',required=True);parser.add_argument('--pin',required=True)
    args=parser.parse_args();root=Path(args.root)
    if not re.fullmatch('/opt/saas-collab/production/operations/owned-history-worker-v1/[0-9a-f]{32}/source-v5',str(root))or not re.fullmatch('[0-9a-f]{64}',args.pin):raise ValueError('FIXED_SOURCE_CONTEXT_REQUIRED')
    raw=read(root/'host-freeze.json')
    if hashlib.sha256(raw).hexdigest()!=args.pin:raise ValueError('HOST_FREEZE_CHANGED')
    freeze=json.loads(raw)
    if freeze['format']!='owned-source-dispatch-freeze.v1':raise ValueError('FREEZE_FORMAT')
    for name,pin in freeze['code_sha256'].items():
        if Path(name).name!=name or hashlib.sha256(read(root/'code'/name)).hexdigest()!=pin:raise ValueError('HOST_SOURCE_CHANGED')
    docs={}
    for name,pin in freeze['inputs_sha256'].items():
        if name not in ('capture-manifest.json','inventory.json','retained-index.json','compatibility.json','owned-retained-index.json','prior-v3-index.json'):raise ValueError('INPUT_SCOPE')
        data=read(root/name)
        if hashlib.sha256(data).hexdigest()!=pin:raise ValueError('INPUT_CHANGED')
        docs[name]=json.loads(data)
    if set(docs)!={'capture-manifest.json','inventory.json','retained-index.json','compatibility.json','owned-retained-index.json','prior-v3-index.json'}:raise ValueError('INPUT_SET')
    sys.path.insert(0,str(root/'code'))
    from owned_source_proof_v5 import validate_manifest,LOCK_PATHS
    from owned_worker_contract import validate_inspect
    from owned_baseline_session_v5 import OwnedBaselineSession
    from owned_baseline_driver_v5 import execute_one
    from engine_client import EngineClient
    from history_segment_locks import SegmentLocks,LockBusy
    manifest=docs['capture-manifest.json'];validate_manifest(manifest)
    spec=manifest['execution_contract'];engine=EngineClient()
    validate_inspect(spec,engine.inspect_container(spec['container_id']))
    if not prepare_window()or not resources():return dict(status='waiting_for_window_or_resources',exec_started=False,migration_started=False)
    lockfd=os.open(root/'dispatcher.lock',os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW,0o600)
    try:
        st=os.fstat(lockfd)
        if st.st_uid!=0 or st.st_nlink!=1 or st.st_mode&0o077 or not stat.S_ISREG(st.st_mode):raise ValueError('DISPATCHER_LOCK_CHANGED')
        try:fcntl.flock(lockfd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:return dict(status='waiting_for_existing_dispatcher',exec_started=False,migration_started=False)
        try:locks=SegmentLocks(paths=LOCK_PATHS);locks.__enter__()
        except LockBusy:return dict(status='waiting_for_existing_locks',exec_started=False,migration_started=False)
        try:
            if not resources():return dict(status='waiting_for_resources',exec_started=False,migration_started=False)
            sources={name:read(root/'code'/name,65536)for name in manifest['code_sha256']}
            factory=functools.partial(OwnedBaselineSession,owned_spec=spec,
                expected_compatibility=docs['compatibility.json'],schema_source=read(root/'code'/'schema_collector.py',65536),
                contract_source=read(root/'code'/'compatibility_contract.py',65536))
            return execute_one(root,manifest,docs['inventory.json'],sources,locks,engine,
                nonce=__import__('secrets').token_hex(32),session_factory=factory,window=prepare_window,
                qualifier_only=False,retained_index=docs['retained-index.json'],
                index_sha256=freeze['inputs_sha256']['retained-index.json'],
                legacy_root='/opt/saas-collab/production/.replenishment-history-generation2-v1/baseline-input/results',
                owned_index_doc=docs['owned-retained-index.json'],owned_index_pin=freeze['inputs_sha256']['owned-retained-index.json'],prior_v3_doc=docs['prior-v3-index.json'],prior_v3_pin=freeze['inputs_sha256']['prior-v3-index.json'])
        finally:locks.close()
    finally:os.close(lockfd)

if __name__=='__main__':
    try:print(json.dumps(main(),sort_keys=True),flush=True)
    except Exception as exc:
        print(json.dumps(dict(status='stopped',error_type=type(exc).__name__,automatic_retry=False)),flush=True);sys.exit(1)

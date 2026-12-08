"""Sequential source preparation only, with durable unknown-outcome stops."""
import argparse,datetime,hashlib,json,os,re,subprocess,sys,time
from pathlib import Path

def save(path,value):
    raw=json.dumps(value,sort_keys=True,separators=(',',':')).encode();tmp=path.with_suffix('.pending')
    fd=os.open(tmp,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
    with os.fdopen(fd,'wb')as f:f.write(raw);f.flush();os.fsync(f.fileno())
    os.replace(tmp,path);fd=os.open(path.parent,os.O_RDONLY|os.O_DIRECTORY)
    try:os.fsync(fd)
    finally:os.close(fd)

def main():
    a=argparse.ArgumentParser();a.add_argument('--root',required=True);a.add_argument('--pin',required=True);args=a.parse_args();root=Path(args.root)
    raw=(root/'host-freeze.json').read_bytes()
    if hashlib.sha256(raw).hexdigest()!=args.pin:raise ValueError('FREEZE_CHANGED')
    freeze=json.loads(raw)
    for name in ('owned_source_runner_v4.py','owned_source_entry_v4.py'):
        if hashlib.sha256((root/'code'/name).read_bytes()).hexdigest()!=freeze['code_sha256'][name]:raise ValueError('RUNNER_CODE_CHANGED')
    statefile=root/'runner-state.json'
    if statefile.exists():raise ValueError('EXISTING_RUN_NOT_AUTOMATICALLY_RESTARTED')
    state=dict(format='owned-source-runner.v1',status='running',completed_jobs=0,completed_rows=0,freeze_sha256=args.pin,automatic_retry=False)
    save(statefile,state);waiting=None
    while True:
        t=datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8))).time()
        if not(t>=datetime.time(21,15)or t<datetime.time(4,40)):
            state.update(status='window_closed');save(statefile,state);return 0
        try:
            p=subprocess.run([sys.executable,'-I','-B',str(root/'code'/'owned_source_entry_v4.py'),'--root',str(root),'--pin',args.pin],capture_output=True,text=True,timeout=1150)
        except subprocess.TimeoutExpired:
            # subprocess terminates only the entry process, never its guardian.
            # The exact pending/active markers and guardian OFDs remain intact.
            state.update(status='unknown_child_outcome',reason='entry_observation_timeout',automatic_retry=False)
            save(statefile,state);return 1
        lines=[x for x in p.stdout.splitlines()if x.startswith('{')]
        if p.returncode!=0 or len(lines)!=1:
            state.update(status='stopped_requires_diagnosis',child_exit_code=p.returncode,stderr_sha256=hashlib.sha256(p.stderr.encode()).hexdigest());save(statefile,state);return 1
        r=json.loads(lines[0]);status=r.get('status')
        if status=='all_source_baselines_captured'and r.get('source_rows')==660343 and r.get('jobs')==104 and r.get('read_only')is True and r.get('migration_started')is False:
            state.update(status='complete',total_jobs=104,total_rows=660343,baseline_sha256=r['baseline_sha256']);save(statefile,state);return 0
        if status=='one_source_baseline_captured'and r.get('read_only')is True and r.get('migration_started')is False and re.fullmatch('[0-9a-f]{32}',r.get('job_id','')):
            state.update(completed_jobs=state['completed_jobs']+1,completed_rows=state['completed_rows']+r['source_rows'],last_job_id=r['job_id'],last_receipt_sha256=r['receipt_sha256']);save(statefile,state);waiting=None;time.sleep(60);continue
        if status=='waiting_for_window'and r.get('exec_started')is False:
            state.update(status='window_closed');save(statefile,state);return 0
        if status in ('waiting_for_window_or_resources','waiting_for_existing_dispatcher','waiting_for_existing_locks','waiting_for_resources')and r.get('exec_started')is False:
            waiting=time.monotonic()if waiting is None else waiting
            if time.monotonic()-waiting<1800:time.sleep(30);continue
            state.update(status='resource_or_lock_wait_budget_exhausted');save(statefile,state);return 0
        state.update(status='unknown_child_outcome',child_status=status);save(statefile,state);return 1

if __name__=='__main__':sys.exit(main())

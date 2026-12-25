import copy,importlib.util,json,pathlib,pytest
p=pathlib.Path(__file__).resolve().parents[1]/'ci/v629_worker_lifecycle.py';s=importlib.util.spec_from_file_location('lifecycle',p);m=importlib.util.module_from_spec(s);s.loader.exec_module(m)
CID='a'*64;IMAGE='sha256:'+'b'*64;ATTEMPT='12345678-1234-1234-1234-123456789abc';NAME='application-celery-inventory-reports-1'
class FakeDocker:
 def __init__(self,running=True):
  self.service=[CID];self.named=[CID];self.calls=[];self.fail_query=False;self.stuck=False
  self.row={'Id':CID,'Image':IMAGE,'Name':'/'+NAME,'State':{'Running':running},'Config':{'Labels':{'com.docker.compose.project':'application','com.docker.compose.service':'celery-inventory-reports','com.docker.compose.oneoff':'False',m.LABEL:ATTEMPT}}}
 def __call__(self,args):
  self.calls.append(args)
  if args[0]=='ps':
   if self.fail_query:raise RuntimeError('query failed')
   return ('\n'.join(self.named if any(x.startswith('name=')for x in args)else self.service)+'\n'if(self.named if any(x.startswith('name=')for x in args)else self.service)else'').encode()
  if args[0]=='inspect':return json.dumps([self.row]).encode()
  if args[0]=='stop':
   assert args[-1]==CID
   if not self.stuck:self.row['State']['Running']=False
   return CID.encode()
  if args[0]=='rm':
   assert args==['rm',CID] and not self.row['State']['Running'];self.service=[];self.named=[];return CID.encode()
  raise AssertionError(args)
 def mutations(self):return [x for x in self.calls if x[0]in('stop','rm')]
def worker(fake):return m.InventoryWorker('application',NAME,fake)
@pytest.mark.parametrize('running',[True,False])
def test_exact_attempt_cleanup_running_or_stopped(running):
 d=FakeDocker(running);worker(d).cleanup(ATTEMPT,IMAGE)
 assert not d.service and not d.named
 assert [x[0]for x in d.mutations()]==(['stop','rm']if running else['rm'])
def test_zero_containers_is_noop_only_after_two_successful_queries():
 d=FakeDocker();d.service=[];d.named=[];worker(d).cleanup(ATTEMPT,IMAGE);assert len(d.calls)==2 and not d.mutations()
@pytest.mark.parametrize('fault',['query','multiple','name_collision','wrong_image','wrong_name','wrong_attempt','wrong_project','wrong_service','oneoff','wrong_id'])
def test_ambiguous_or_wrong_identity_never_mutates(fault):
 d=FakeDocker()
 if fault=='query':d.fail_query=True
 elif fault=='multiple':d.service+=[('c'*64)]
 elif fault=='name_collision':d.service=[]
 elif fault=='wrong_image':d.row['Image']='sha256:'+'c'*64
 elif fault=='wrong_name':d.row['Name']='/protected-preview'
 elif fault=='wrong_attempt':d.row['Config']['Labels'][m.LABEL]='other'
 elif fault=='wrong_project':d.row['Config']['Labels']['com.docker.compose.project']='protected'
 elif fault=='wrong_service':d.row['Config']['Labels']['com.docker.compose.service']='redis'
 elif fault=='oneoff':d.row['Config']['Labels']['com.docker.compose.oneoff']='True'
 elif fault=='wrong_id':d.row['Id']='c'*64
 with pytest.raises((AssertionError,RuntimeError)):worker(d).cleanup(ATTEMPT,IMAGE)
 assert not d.mutations()
def test_stop_without_confirmed_terminal_state_never_removes():
 d=FakeDocker();d.stuck=True
 with pytest.raises(AssertionError):worker(d).cleanup(ATTEMPT,IMAGE)
 assert [x[0]for x in d.mutations()]==['stop']
def test_preflight_rejects_stopped_and_oneoff_conflicts():
 for running in (False,True):
  d=FakeDocker(running)
  with pytest.raises(AssertionError):worker(d).absent()
  assert not d.mutations()
import subprocess,shutil

def test_child_health_keeps_final_compose_chain_across_env_reload(tmp_path):
 root=tmp_path/'control';(root/'lib').mkdir(parents=True);(root/'config').mkdir()
 source=p.parent.parent/'lib/production-common-v629.sh'
 shutil.copy2(source,root/'lib/production-common-v629.sh')
 (root/'config/control.env').write_text('PRODUCTION_COMPOSE_FILES=/baseline.yml\nPRODUCTION_BACKEND_IMAGE=old\n',encoding='utf8')
 runtime=tmp_path/'runtime.env';runtime.write_text('PRODUCTION_COMPOSE_FILES=/runtime-old.yml\nPRODUCTION_BACKEND_IMAGE=also-old\n',encoding='utf8')
 script=tmp_path/'run.sh';script.write_text('''set -euo pipefail
source "$(dirname "$0")/control/lib/production-common-v629.sh"
resolve_runtime_env_file() { printf '%s\\n' "$(dirname "$0")/runtime.env"; }
secure_mode_400_or_600() { :; }
export PRODUCTION_COMPOSE_FILES=/baseline.yml:/attempt-final.yml
export PRODUCTION_BACKEND_IMAGE=candidate
load_production_env
[[ "$PRODUCTION_COMPOSE_FILES" = /baseline.yml:/attempt-final.yml ]]
[[ "$PRODUCTION_BACKEND_IMAGE" = candidate ]]
printf 'CHILD_ENV_PRESERVED\\n'
''',encoding='utf8')
 result=subprocess.run([shutil.which('bash') if __import__('os').name!='nt' else 'C:/Program Files/Git/bin/bash.exe',str(script)],capture_output=True,encoding='utf8')
 assert result.returncode==0,result.stderr
 assert result.stdout.strip()=='CHILD_ENV_PRESERVED'

@pytest.mark.parametrize('fault',['mkdir','chmod','touch','date','jq'])
def test_audit_failure_in_conditional_cannot_report_rollback_success(tmp_path,fault):
 root=tmp_path/'control';(root/'lib').mkdir(parents=True);(root/'config').mkdir()
 shutil.copy2(p.parent.parent/'lib/production-common-v629.sh',root/'lib/production-common-v629.sh')
 script=tmp_path/'audit.sh'
 body='''set -euo pipefail
source "$(dirname "$0")/control/lib/production-common-v629.sh"
export PRODUCTION_AUDIT_FILE="$(cd "$(dirname "$0")" && pwd)/audit.jsonl"
jq() { builtin printf '%s\\n' '{"status":"success"}'; }
FAULT() { return 1; }
if append_audit auto-rollback success source actor reason; then
  exit 17
fi
builtin printf 'AUDIT_FAILURE_REJECTED\\n'
'''.replace('FAULT()',fault+'()')
 script.write_text(body,encoding='utf8')
 result=subprocess.run([shutil.which('bash') if __import__('os').name!='nt' else 'C:/Program Files/Git/bin/bash.exe',str(script)],capture_output=True,encoding='utf8')
 assert result.returncode==0,result.stderr
 assert result.stdout.strip()=='AUDIT_FAILURE_REJECTED'
 audit=tmp_path/'audit.jsonl'
 assert not audit.exists()or audit.read_bytes()==b''

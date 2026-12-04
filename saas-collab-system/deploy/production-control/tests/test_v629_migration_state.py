import importlib.util,pathlib,json,copy
import pytest
P=pathlib.Path(__file__).resolve().parents[1]/'ci/v629_migration_state.py';spec=importlib.util.spec_from_file_location('migration629',P);m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)
ATTEMPT='11111111-1111-1111-1111-111111111111';CID='a'*64;IMAGE='sha256:'+'b'*64;NAME='v629-migrate-'+ATTEMPT
class Fake:
 def __init__(self):
  self.present=True;self.calls=[];self.row={'Id':CID,'Name':'/'+NAME,'Image':IMAGE,'Config':{'Labels':{'com.docker.compose.project':'application','com.docker.compose.service':'migrate','com.docker.compose.oneoff':'True',m.LABEL:ATTEMPT}},'State':{'Running':False,'Status':'exited','ExitCode':0,'OOMKilled':False,'StartedAt':'2026-12-04T00:00:00Z','FinishedAt':'2026-12-04T00:01:00Z'}}
 def run(self,args):
  self.calls.append(args)
  if args[0]=='ps':return (CID+'\n').encode()if self.present else b''
  if args[0]=='inspect':return json.dumps([self.row]).encode()
  if args[0]=='stop':assert args[-1]==CID;self.row['State'].update(Running=False,Status='exited',ExitCode=143);return b''
  raise AssertionError('unexpected Docker mutation '+repr(args))
 def migration(self):return m.Migration('application',NAME,ATTEMPT,IMAGE,self.run)
def test_terminal_success():
 f=Fake();assert f.migration().success()['cid']==CID;assert all(c[0]in ['ps','inspect']for c in f.calls)
@pytest.mark.parametrize('change',[lambda r:r['Config']['Labels'].update({m.LABEL:'other'}),lambda r:r.update(Image='sha256:'+'c'*64),lambda r:r['Config']['Labels'].update({'com.docker.compose.project':'other'}),lambda r:r['Config']['Labels'].update({'com.docker.compose.service':'backend'}),lambda r:r['Config']['Labels'].update({'com.docker.compose.oneoff':'False'})])
def test_wrong_owner_never_stopped(change):
 f=Fake();change(f.row)
 with pytest.raises(AssertionError):f.migration().stop()
 assert not any(c[0]=='stop'for c in f.calls)
@pytest.mark.parametrize('state',[{'Running':True,'Status':'running'},{'ExitCode':1},{'OOMKilled':True},{'Status':'created','StartedAt':'0001-01-01T00:00:00Z'},{'FinishedAt':'0001-01-01T00:00:00Z'}])
def test_nonterminal_or_failed_never_success(state):
 f=Fake();f.row['State'].update(state)
 with pytest.raises(AssertionError):f.migration().success()
def test_stop_only_owned_full_cid_retains_container():
 f=Fake();f.row['State'].update(Running=True,Status='running');v=f.migration().stop();assert v['running']is False and v['exit_code']==143;assert ['stop','--time','15',CID]in f.calls;assert not any(c[0]=='rm'for c in f.calls)
def test_absence_is_not_success():
 f=Fake();f.present=False;f.migration().absent()
 with pytest.raises(AssertionError):f.migration().success()
def test_query_error_never_stops():
 f=Fake()
 def fail(args):raise RuntimeError('Docker state unknown')
 x=m.Migration('application',NAME,ATTEMPT,IMAGE,fail)
 with pytest.raises(RuntimeError):x.stop()

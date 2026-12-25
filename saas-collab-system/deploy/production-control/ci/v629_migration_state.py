"""Observe or stop only the exact retained one-off V629 migration container."""
import argparse,json,re,subprocess,sys
if sys.flags.optimize:raise RuntimeError('Optimized verification forbidden')
LABEL='com.saas.production.v629-migration-attempt'
class Migration:
 def __init__(self,project,name,attempt,image_id,runner=None):
  assert re.fullmatch('[a-z0-9][a-z0-9_-]*',project)
  assert re.fullmatch('[a-f0-9-]{36}',attempt) and name=='v629-migrate-'+attempt
  assert re.fullmatch('sha256:[a-f0-9]{64}',image_id)
  self.project,self.name,self.attempt,self.image_id=project,name,attempt,image_id
  self.runner=runner or self.run
 @staticmethod
 def run(args):return subprocess.run(['docker',*args],capture_output=True,check=True,timeout=35).stdout
 def ids(self):
  ids=self.runner(['ps','-a','-q','--no-trunc','--filter','name=^/'+self.name+'$']).decode('ascii').splitlines()
  assert len(ids)==len(set(ids)) and all(re.fullmatch('[a-f0-9]{64}',x)for x in ids),'ambiguous migration IDs'
  return ids
 def absent(self):assert not self.ids(),'migration name already exists'
 def observe(self):
  ids=self.ids();assert len(ids)==1,'migration absent or ambiguous; manual disposition required'
  rows=json.loads(self.runner(['inspect',ids[0]]));assert len(rows)==1;v=rows[0];labels=v['Config']['Labels']
  assert v['Id']==ids[0] and v['Name']=='/'+self.name and v['Image']==self.image_id,'migration identity changed'
  assert labels.get('com.docker.compose.project')==self.project and labels.get('com.docker.compose.service')=='migrate'
  assert labels.get('com.docker.compose.oneoff') in ('True','true') and labels.get(LABEL)==self.attempt,'migration ownership changed'
  s=v['State'];assert type(s['Running'])is bool and type(s['ExitCode'])is int and type(s['OOMKilled'])is bool
  return {'cid':v['Id'],'name':self.name,'image':v['Image'],'project':self.project,'attempt':self.attempt,'running':s['Running'],'state_status':s['Status'],'exit_code':s['ExitCode'],'oom_killed':s['OOMKilled'],'started_at':s['StartedAt'],'finished_at':s['FinishedAt']}
 def success(self):
  v=self.observe()
  assert not v['running'] and v['state_status']=='exited' and v['exit_code']==0 and not v['oom_killed'],'migration not terminal success'
  assert all(isinstance(v[k],str) and v[k] and not v[k].startswith('0001')for k in ['started_at','finished_at']),'migration never ran or never finished'
  return v
 def stop(self):
  v=self.observe()
  if v['running']:self.runner(['stop','--time','15',v['cid']])
  after=self.observe();assert after['cid']==v['cid'] and not after['running'],'migration stop unconfirmed'
  return after

def main():
 p=argparse.ArgumentParser();p.add_argument('action',choices=['absent','observe','success','stop']);p.add_argument('--project',required=True);p.add_argument('--name',required=True);p.add_argument('--attempt',required=True);p.add_argument('--image-id',required=True);a=p.parse_args();m=Migration(a.project,a.name,a.attempt,a.image_id)
 if a.action=='absent':m.absent();print(json.dumps({'status':'ABSENT'}))
 else:print(json.dumps(m.stop()if a.action=='stop'else m.success()if a.action=='success'else m.observe()))
if __name__=='__main__':main()

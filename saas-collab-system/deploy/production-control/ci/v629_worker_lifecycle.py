"""Exact-attempt lifecycle for the one newly introduced V629 worker."""
import argparse,json,re,subprocess,sys
if sys.flags.optimize:raise RuntimeError('Optimized verification is forbidden')
SERVICE='celery-inventory-reports'
LABEL='com.saas.production.v629-attempt'
class InventoryWorker:
 def __init__(self,project,name,runner=None):
  assert re.fullmatch('[a-z0-9][a-z0-9_-]*',project)
  assert name==project+'-'+SERVICE+'-1'
  self.project,self.name,self.runner=project,name,runner or self.run
 @staticmethod
 def run(args):
  p=subprocess.run(['docker',*args],capture_output=True,check=True,timeout=30)
  return p.stdout
 def call(self,args):return self.runner(args)
 def ids(self,filters):
  raw=self.call(['ps','-a','-q','--no-trunc',*sum((['--filter',x]for x in filters),[])])
  rows=raw.decode('ascii').splitlines()
  assert all(re.fullmatch('[a-f0-9]{64}',x)for x in rows)and len(rows)==len(set(rows)),'ambiguous Docker identifiers'
  return rows
 def inventories(self):
  return self.ids(['label=com.docker.compose.project='+self.project,'label=com.docker.compose.service='+SERVICE]),self.ids(['name=^/'+self.name+'$'])
 def absent(self):
  service,named=self.inventories();assert not service and not named,'inventory role or container name already exists'
 def inspect(self,cid):
  rows=json.loads(self.call(['inspect',cid]));assert len(rows)==1 and rows[0]['Id']==cid;return rows[0]
 def validate(self,row,cid,attempt,image_id):
  assert row['Id']==cid and row['Name']=='/'+self.name and row['Image']==image_id
  labels=row['Config']['Labels']
  assert labels.get('com.docker.compose.project')==self.project and labels.get('com.docker.compose.service')==SERVICE
  assert labels.get('com.docker.compose.oneoff') in ('False','false') and labels.get(LABEL)==attempt
 def cleanup(self,attempt,image_id):
  assert re.fullmatch('[a-f0-9-]{36}',attempt) and re.fullmatch('sha256:[a-f0-9]{64}',image_id)
  service,named=self.inventories()
  if not service and not named:return
  assert len(service)==1 and named==service,'ambiguous or colliding inventory containers'
  cid=service[0];row=self.inspect(cid);self.validate(row,cid,attempt,image_id)
  if row['State']['Running']:
   self.call(['stop','--time','15',cid]);row=self.inspect(cid);self.validate(row,cid,attempt,image_id)
  assert row['State']['Running'] is False,'worker did not stop'
  self.call(['rm',cid])
  self.absent()
def main():
 p=argparse.ArgumentParser();p.add_argument('action',choices=['absent','cleanup']);p.add_argument('--project',required=True);p.add_argument('--name',required=True);p.add_argument('--attempt');p.add_argument('--image-id');a=p.parse_args();w=InventoryWorker(a.project,a.name)
 if a.action=='absent':w.absent()
 else:w.cleanup(a.attempt,a.image_id)
 print(json.dumps({'status':'PASS','action':a.action,'project':a.project,'service':SERVICE}))
if __name__=='__main__':main()

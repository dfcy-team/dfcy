"""Deterministic V656 build metadata; application Git source remains frozen."""
import argparse,hashlib,json,os,pathlib,subprocess,tempfile
SOURCE='84bd0f9a01e8f0e484625b0fe0ec5014e7deee14'
BASE_SHA='914ef70c45a157004eb6c51ff1ac0d054fa6e56cb1d5f1296aa334e300dd7498'
NOTES_SHA='4c2d28dd3914706dad3e1b10a7c9d8e0dc058ae1870713ecb0282ae8391dd009'
DATA='saas-collab-system/frontend/src/data/releaseNotes.json'
PUBLIC='saas-collab-system/frontend/public/v656-release-notes.json'
def sha(raw):return hashlib.sha256(raw).hexdigest()
def atomic(path,raw):
 fd,tmp=tempfile.mkstemp(prefix='.v656-build-metadata-',dir=path.parent)
 try:
  with os.fdopen(fd,'wb')as f:f.write(raw);f.flush();os.fsync(f.fileno())
  os.chmod(tmp,0o644);os.replace(tmp,path)
  if hasattr(os,'O_DIRECTORY'):
   d=os.open(path.parent,os.O_RDONLY|os.O_DIRECTORY)
   try:os.fsync(d)
   finally:os.close(d)
 finally:
  if os.path.exists(tmp):os.unlink(tmp)
def safe_target(root,relative):
 p=root/relative
 if p.resolve()!=p:raise ValueError('metadata target alias')
 for part in (p,*p.parents):
  if part==root.parent:break
  if part.is_symlink():raise ValueError('metadata target symlink')
 if not p.parent.is_dir():raise ValueError('metadata parent absent')
 return p
def apply_metadata(source_root,notes_raw,read_git=None,artifact=False):
 root=pathlib.Path(source_root).resolve()
 read_git=read_git or (lambda *a:subprocess.check_output(['git','-C',str(root),*a]))
 if read_git('rev-parse','HEAD').decode().strip()!=SOURCE:raise ValueError('frozen application checkout required')
 base=read_git('show',SOURCE+':'+DATA)
 if sha(base)!=BASE_SHA or sha(notes_raw)!=NOTES_SHA:raise ValueError('original and controller metadata bytes')
 notes=json.loads(notes_raw);old=json.loads(base)
 if notes[0]['version']!='2.44.656' or notes[0]['date']!='2026-12-05' or notes[1:]!=old:raise ValueError('exact version/history metadata')
 if read_git('ls-tree','--name-only',SOURCE,'--',PUBLIC).strip():raise ValueError('new metadata static path collides with source')
 changed=set(read_git('diff','--name-only').decode().splitlines())
 if not changed<={DATA}:raise ValueError('unreviewed application working-tree changes')
 data=safe_target(root,DATA);public=safe_target(root,PUBLIC)
 if sha(data.read_bytes())not in (BASE_SHA,NOTES_SHA):raise ValueError('working metadata bytes drift')
 if public.exists()and sha(public.read_bytes())!=NOTES_SHA:raise ValueError('foreign static metadata target')
 atomic(data,notes_raw);atomic(public,notes_raw)
 if set(read_git('diff','--name-only').decode().splitlines())!={DATA}:raise ValueError('metadata-only tracked change required')
 if artifact:atomic(safe_target(root,'v656-release-notes.json'),notes_raw)
 return {'status':'BUILD_METADATA_APPLIED_NOT_DEPLOYED','application_git_sha':SOURCE,'frontend_release_version':'2.44.656','frontend_release_notes_sha256':NOTES_SHA,'metadata_paths':[DATA,PUBLIC],'historical_entries_preserved':len(old)}
if __name__=='__main__':
 p=argparse.ArgumentParser();p.add_argument('--source-root',required=True);p.add_argument('--artifact',action='store_true');a=p.parse_args()
 notes=pathlib.Path(__file__).with_name('v656-release-notes.json').read_bytes()
 print(json.dumps(apply_metadata(a.source_root,notes,artifact=a.artifact),sort_keys=True))

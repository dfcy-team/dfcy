import os,sys,subprocess,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parent))
import delta
from application_paths import classify

class Packaging(unittest.TestCase):
    def test_self_service(self):
        head, base = 'a'*40, 'b'*40
        repo = dict(full_name=delta.REPO)
        for actor in delta.OWNERS:
            pr = dict(user=dict(login=actor), number=1, state='open', draft=False,
                      auto_merge=None, changed_files=2, head=dict(sha=head,repo=repo),
                      base=dict(ref='main',sha=base,repo=repo))
            runs = [dict(name=name,app=dict(slug='github-actions'),head_sha=head,
                         conclusion='success') for name in delta.CHECKS]
            reviews = []
            responses = {'pulls/1':pr, 'pulls/1/reviews?per_page=100':reviews,
                         f'commits/{head}/check-runs?per_page=100':dict(check_runs=runs,total_count=len(runs)),
                         f'commits/{head}/status':dict(total_count=0)}
            with patch.object(delta,'api',side_effect=responses.__getitem__),patch.dict(os.environ,GITHUB_SHA=base,GITHUB_ACTOR=actor):
                self.assertEqual(delta.approval('1',head,application=True),(actor,2,None))
                with self.assertRaisesRegex(ValueError,'approval'): delta.approval('1',head)
                runs[0]['conclusion']='failure'
                with self.assertRaisesRegex(ValueError,'checks'): delta.approval('1',head,application=True)
                runs[0]['conclusion']='success'
                reviews.append(dict(state='CHANGES_REQUESTED',user=dict(login='reviewer')))
                with self.assertRaisesRegex(ValueError,'approval'): delta.approval('1',head,application=True)

    def test_paths(self):
        for path in ('tests/test_rules.py','tests.py','test_rules.py'):
            self.assertEqual(classify('saas-collab-system/backend/apps/influencers/'+path),'evidence')
        for key in ('backend/apps/x/../x.py','backend/apps/x/migrations/0001.py',
                    'frontend/vite.config.js','frontend/src/components/.hidden.js',
                    'deploy/run.py','backend/apps/x/a.py/../x.py'):
            with self.assertRaises(ValueError): classify('saas-collab-system/'+key)

    def test_git(self):
        with tempfile.TemporaryDirectory() as folder:
            def git(*args):
                return subprocess.check_output(['git','-C',folder,*args]).strip()
            git('init','-q')
            root=Path(folder)/'saas-collab-system'
            a=root/'backend/apps/example/views.py'
            b=root/'frontend/src/components/Fixture.vue'
            c=root/'backend/tests/test_fixture.py'
            for f in (a,b,c):f.parent.mkdir(parents=True,exist_ok=True)
            def save():
                git('add','.')
                git('-c','user.name=Fixture','-c','user.email=fixture@example.invalid','commit','-qm','fixture')
                return git('rev-parse','HEAD').decode()
            a.write_bytes(b'old=1')
            base=save()
            a.write_bytes(b'new=2')
            b.write_bytes(b'<template>ok</template>')
            c.write_bytes(b'assert True')
            head=save()
            git('switch','--detach','-q',base)
            def run(*args):
                return subprocess.check_output(['git','-C',folder,*args])
            with patch.object(delta,'git',side_effect=run),patch.object(delta,'approval',return_value=('2422808586-coder',3,42)),patch.dict(os.environ,GITHUB_SHA=base,GITHUB_RUN_ID='123'):
                record=delta.package('1',head,application=True)
                self.assertEqual(record['schema'],2)
                rows={r['kind']:r for r in record['files'].values()}
                self.assertEqual(set(rows),{'backend','frontend','evidence'})
                self.assertEqual(rows['backend']['action'],'M')
                self.assertEqual(rows['frontend']['action'],'A')
                self.assertIsNone(rows['frontend']['before'])
                with self.assertRaises(ValueError):delta.package('1',head)

if __name__=='__main__':unittest.main()

import os,sys,subprocess,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parent))
import delta
from application_paths import classify

class Packaging(unittest.TestCase):
    def test_paths(self):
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

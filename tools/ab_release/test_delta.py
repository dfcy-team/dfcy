import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import delta

class Safety(unittest.TestCase):
    def test_roles(self):
        prefix = "saas-collab-system/backend/apps/"
        delta.scope("B", prefix + "influencers/views.py")
        delta.scope("A", prefix + "inventory/views.py")
        for role, name in [("B","inventory/views.py"), ("A","finance/views.py"),
                           ("B","influencers/../views.py"), ("A","sales/migrations/x.py")]:
            with self.assertRaises(ValueError):
                delta.scope(role, prefix + name)

    def test_sales_module_is_not_a_management_command(self):
        root = "saas-collab-system/backend/apps/sales_management/"
        for name in ("aftersales.py", "return_lookup.py", "tasks.py"):
            delta.scope("A", root + name)
            with self.assertRaises(ValueError):
                delta.scope("B", root + name)
        for name in ("management/commands/run.py", "migrations/0001.py", "models.py",
                     "permissions.py", "payment.py", "config.py", "../views.py"):
            with self.assertRaises(ValueError):
                delta.scope("A", root + name)
        with self.assertRaises(ValueError):
            delta.scope("A", "saas-collab-system/docs/06_release/worker_patch.py")

    def test_approval(self):
        actor = delta.OWNERS.copy().popitem()[0]
        base, head = "1"*40, "2"*40
        ref = dict(repo=dict(full_name=delta.REPO), ref="main", sha=base)
        pr = dict(number=1, state="open", draft=False, auto_merge=None,
                  user=dict(login=actor), base=ref, head=dict(ref, sha=head), changed_files=1)
        review = dict(user=dict(login="torreydy-doo"), state="APPROVED", commit_id=head, id=3)
        checks = [dict(name=n, app=dict(slug="github-actions"), head_sha=head,
                       conclusion="success") for n in delta.CHECKS]
        def validate():
            with patch.dict(os.environ, GITHUB_ACTOR=actor, GITHUB_SHA=base), patch.object(
                delta, "api", side_effect=[pr,[review],dict(total_count=10,check_runs=checks),dict(total_count=0)]):
                return delta.approval("1",head)
        self.assertEqual(validate(), (actor,1,3))
        for obj, key, bad in [(review,"commit_id",base),(pr,"draft",True),(ref,"ref","stack"),
                              (checks[0],"conclusion","failure"),(checks[0],"name","unexpected")]:
            with patch.dict(obj,{key:bad}), self.assertRaises(ValueError):
                validate()

    def test_pinned_stack(self):
        MAIN, PARENT, HEAD, BRANCH, AUTHOR = "a"*40, delta.PARENT, delta.HEAD, delta.BRANCH, delta.AUTHOR
        api={'git/ref/heads/main':{'object':{'sha':MAIN}}}
        for n,head,base,ref in [(778,PARENT,'48c26e8551aa818283a0e3b68c334b673c930e56','fix/discount-live-reconciliation-20261212'),(779,HEAD,PARENT,BRANCH)]:
            repo=dict(full_name=delta.REPO)
            api['pulls/'+str(n)]=dict(number=n,user=dict(login=AUTHOR),state='open',draft=False,auto_merge=None,
              head=dict(sha=head,repo=repo,ref=BRANCH if n==778 else 'fix/discount-runtime-recovery-20261218'),
              base=dict(sha=base,repo=repo,ref=ref),changed_files=3 if n==778 else 25)
            api['pulls/'+str(n)+'/reviews?per_page=100']=[]
            api['commits/'+head+'/status']=dict(total_count=0)
            api['commits/'+head+'/check-runs?per_page=100']=dict(total_count=10,check_runs=[
              dict(name=k,app=dict(slug='github-actions'),head_sha=head,conclusion='success') for k in delta.CHECKS])
        def verify():
            delta.verify_chain(api.__getitem__, MAIN, "A")
        verify()
        for obj, key, value in [
            (api["pulls/778"]["head"], "sha", MAIN),
            (api["pulls/779"]["base"], "ref", "main"),
            (api["pulls/779"]["user"], "login", "unexpected"),
            (api["git/ref/heads/main"]["object"], "sha", HEAD),
            (api["commits/"+PARENT+"/check-runs?per_page=100"]["check_runs"][0], "conclusion", "failure"),
        ]:
            with patch.dict(obj, {key:value}), self.assertRaises(ValueError):
                verify()
        with self.assertRaises(ValueError):
            delta.verify_chain(api.__getitem__, MAIN, "B")


if __name__ == "__main__":
    unittest.main()

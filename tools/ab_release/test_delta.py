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

if __name__ == "__main__":
    unittest.main()

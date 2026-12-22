import unittest

from report import classify, inspect, summary


def change(path, status="modified"):
    return {"filename": "saas-collab-system/" + path, "status": status}


def pr():
    ref = {"sha": "a" * 40, "repo": {"id": 1}, "ref": "main"}
    return {"number": 1, "state": "open", "draft": False, "changed_files": 1,
            "head": dict(ref, ref="feature"), "base": ref}


class TestReport(unittest.TestCase):
    def test_external_patch_and_shared_service(self):
        patch = {"filename": "docs/release/changes.patch", "status": "added"}
        self.assertIn("反向恢复", summary(pr(), [patch]))
        self.assertIn("后台队列", summary(pr(), [change("backend/apps/sales_management/aftersales.py")]))

    def test_module_independent(self):
        for module in ("influencers", "inventory", "new_module"):
            self.assertEqual(classify(change(f"backend/apps/{module}/views.py")), "api")
            self.assertEqual(classify(change(f"frontend/src/views/{module}/Page.vue", "added")), "web")

    def test_review(self):
        for path in ("backend/apps/x/permissions.py", "backend/apps/x/migrations/0001.py",
                     "deploy/20-schedule.conf", "backend/apps/../abc.py", "frontend/src/auth.ts"):
            self.assertEqual(classify(change(path)), "review")
        self.assertEqual(classify(change("backend/apps/x/views.py", "removed")), "review")

    def test_mixed(self):
        files = [change("backend/tests/foo.py"), change("frontend/src/x.vue", "added"),
                 change("backend/apps/x/worker.py")]
        result = summary(dict(pr(), changed_files=3), files)
        for label in ("测试", "前端", "任务", "组合验证", "含新增"):
            self.assertIn(label, result)

    def test_stale(self):
        replies = iter([pr(), [change("docs/foo.md")], dict(pr(), draft=True)])
        with self.assertRaises(ValueError):
            inspect("a/b", 1, read=lambda _: next(replies))

    def test_incomplete(self):
        with self.assertRaises(ValueError):
            summary(pr(), [])


if __name__ == "__main__":
    unittest.main()

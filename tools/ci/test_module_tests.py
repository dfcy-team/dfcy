import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import module_tests as ci


class SelectionTests(unittest.TestCase):
    def test_backend_checks_run_once_across_required_workflows(self):
        workflows = Path(__file__).resolve().parents[2] / ".github/workflows"
        phase2, phase3 = [
            (workflows / f"phase{n}-ci.yml").read_text(encoding="utf8")
            for n in (2, 3)
        ]
        self.assertIn("name: Django and pytest\n", phase2)
        self.assertIn("name: Phase 3 Django, data quality, and pytest\n", phase3)
        self.assertIn("if: needs.repository-guard.outputs.backend == ''\n"
                      "        run: python -m pytest -q\n", phase2)
        self.assertIn("if: needs.repository-guard.outputs.backend != ''", phase2)
        self.assertIn('python -m pytest -q -- "${files[@]}"', phase2)
        self.assertIn("pytest -q ../deploy/production-control/tests/", phase3)
        for command in ("python -m pytest -q\n", "python manage.py check\n",
                        "python manage.py makemigrations --check --dry-run",
                        "python manage.py migrate --noinput", "python manage.py sync_permissions\n",
                        "python manage.py check_phase3_data_quality"):
            self.assertEqual((phase2 + phase3).count(command), 1, command)
        self.assertNotIn("tests/test_phase3_", phase3)

    def test_page_union_requires_individual_coverage(self):
        paths = [ci.ROOT + "frontend/src/views/" + name + "/List.vue"
                 for name in ("influencers", "suppliers")]
        files = dict(self.files)
        self.assertIsNone(ci.select(paths, files, files.__getitem__))
        files["backend/tests/test_suppliers.py"] = ""
        files["frontend/tests/suppliers.spec.js"] = ""
        files["frontend/tests/cross.spec.js"] = "influencers suppliers"
        name, result = ci.select(paths, files, files.__getitem__)
        self.assertEqual(name, "influencers+suppliers")
        self.assertEqual(result["frontend"].count("tests/cross.spec.js"), 1)
        self.assertIn("tests/test_suppliers.py", result["backend"])
        self.assertIn("tests/test_bd_cost.py", result["backend"])
        for extra in ("frontend/src/views/shared/List.vue", "frontend/src/router/index.js",
                      "backend/apps/influencers/models.py", "frontend/src/views/suppliers/permissions.vue"):
            self.assertIsNone(ci.select(paths + [ci.ROOT + extra], files, files.__getitem__))

    def test_timer_requires_exact_template_and_collector(self):
        paths = list(ci.TIMER_INPUTS)
        with patch.object(Path, "is_symlink", return_value=False), patch.object(Path, "read_bytes", return_value=b"edited"):
            self.assertFalse(ci.verified_scope(paths))
        self.assertEqual(ci.verified_scope(paths[:-1]), paths[:-1])
        self.assertIsNone(ci.select(paths[:-1], self.files, self.files.__getitem__))
        tests = {**self.files, "backend/tests/test_target_invites.py": ""}
        result = ci.select([ci.COLLECTOR, ci.ROOT + "backend/tests/test_target_invites.py"], tests, tests.__getitem__)
        self.assertIn("tests/test_target_invites.py", result[1]["backend"])

    def test_workflows_keep_main_pr_and_manual_only(self):
        workflows = Path(__file__).resolve().parents[2] / ".github/workflows"
        for name in ("phase2-ci.yml", "phase3-ci.yml"):
            events = (workflows / name).read_text(encoding="utf8").split("permissions:", 1)[0]
            self.assertIn("  pull_request:", events)
            self.assertIn("  workflow_dispatch:", events)
            self.assertIn("  push:\n    branches:\n      - main", events)
            self.assertNotIn("feature/", events)

    files = {
        "backend/apps/influencers/tests/test_identity.py": "",
        "backend/tests/test_bd_cost.py": "",
        "backend/tests/test_query.py": "from apps.influencers.models import Influencer",
        "backend/tests/test_other.py": "def test_bounded_sample(): pass",
        "frontend/tests/bd-cost.mount.spec.js": "",
        "frontend/tests/cross.spec.js": "import view from '@/views/influencers/Detail.vue'",
        "frontend/src/views/influencers/taskDateTime.spec.js": "",
        "frontend/tests/other.spec.js": "const sample = { creator: 'demo' }",
    }

    def select(self, *files):
        return ci.select([ci.ROOT + p for p in files], self.files, self.files.__getitem__)

    def test_frontend_and_backend_and_shared_tests(self):
        name, suites = self.select(
            "frontend/src/views/influencers/OutreachTaskList.vue",
            "frontend/src/api/influencers.js",
            "backend/apps/influencers/views.py",
            "backend/tests/test_bd_cost.py",
            "backend/apps/influencers/tests/test_identity.py",
        )
        self.assertEqual(name, "influencers")
        self.assertEqual(suites["backend"], [
            "apps/influencers/tests/test_identity.py", "tests/test_bd_cost.py", "tests/test_query.py",
        ])
        self.assertEqual(suites["frontend"], [
            "src/views/influencers/taskDateTime.spec.js", "tests/bd-cost.mount.spec.js",
            "tests/cross.spec.js",
        ])

    def test_not_limited_to_influencers(self):
        files = ["backend/tests/test_gcash.py", "frontend/tests/sales-dashboard.spec.js"]
        paths = ["backend/apps/sales_management/views.py", "frontend/src/views/sales-management/Orders.vue",
                 "frontend/src/api/salesManagement.js"]
        name, _ = ci.select([ci.ROOT + p for p in paths], files, lambda _: "")
        self.assertEqual(name, "sales_management")

    def test_fallback_on_ambiguous_scope(self):
        self.assertIsNone(self.select())
        for path in (
            "backend/apps/influencers/models.py", "backend/apps/influencers/management/commands/import.py",
            "backend/apps/influencers/apps.py", "backend/apps/influencers/__init__.py",
            "backend/apps/influencers/migrations/0001.py", "backend/apps/influencers/country_scopes.py",
            "backend/apps/influencers/tasks.py", "backend/apps/permissions/views.py",
            "backend/apps/common/views.py", "frontend/src/views/influencers/checkPermissions.js",
            "frontend/src/views/influencers/../test.js", "frontend/src/views/unknown/Page.vue",
            "frontend/src/router/index.js", "frontend/package.json", "deploy/influencers/mount_inputs.py",
            "backend/tests/test_other.py", "backend/tests/test_missing.py", "backend/tests/conftest.py",
            "backend/apps/finance/views.py", "backend/tests/test_a\nb.py",
        ):
            with self.subTest(path=path):
                self.assertIsNone(self.select("backend/apps/influencers/views.py", path))
        self.assertIsNone(ci.select([".github/workflows/phase2-ci.yml"], [], lambda _: ""))

    def test_no_empty_suite(self):
        self.assertIsNone(self.select("backend/apps/suppliers/views.py"))
        self.assertIsNone(ci.select(
            [ci.ROOT + "backend/apps/influencers/views.py"],
            ["backend/tests/test_bd_cost.py"], lambda _: "",
        ))

    def test_manual_or_unverified_events_always_full(self):
        for event in ("push", "workflow_dispatch", "merge_group"):
            with patch.dict(os.environ, GITHUB_EVENT_NAME=event, GITHUB_EVENT_PATH=""):
                self.assertIsNone(ci.plan())

    def test_main_requires_exact_parent_and_tip(self):
        event = dict(before="base", after="head", ref="refs/heads/main", forced=False)
        diff = ":100644 100644 a b M\0page.vue\0"
        with patch.object(ci, "git", side_effect=["head", "base", diff]):
            self.assertEqual(ci.changed_files(event, push=True), ["page.vue"])
        for other in (dict(after="moved"), dict(before="other"), dict(forced=True),
                      dict(ref="refs/heads/feature")):
            with patch.object(ci, "git", side_effect=["head", "base", diff]):
                self.assertEqual(ci.changed_files({**event, **other}, push=True), [])
        with patch.object(ci, "git", side_effect=["head", "base other"]):
            self.assertEqual(ci.changed_files(event, push=True), [])

    def test_only_an_additive_link_table_can_use_module_tests(self):
        migration = "backend/apps/influencers/migrations/0070_links.py"
        models = "backend/apps/influencers/models.py"
        old = {models: "class Existing: pass\n", ci.FINGERPRINT: 'MIGRATION_SHA = "' + "a"*64 + '"\n'}
        source = {
            models: old[models] + "class StoreLink(TenantValidatedModel): pass\n",
            ci.FINGERPRINT: old[ci.FINGERPRINT].replace("a", "b"),
            migration: """class Migration(migrations.Migration):
    dependencies = [('influencers', '0069_existing'), ('tenants', '0001'), ('masterdata', '0001')]
    operations = [migrations.CreateModel(
        name='StoreLink',
        fields=[
            ('id', models.BigAutoField(primary_key=True)),
            ('tenant', models.ForeignKey(to='tenants.tenant')),
            ('sample', models.ForeignKey(to='influencers.existing')),
            ('store', models.ForeignKey(to='masterdata.storemaster', related_name='+')),
        ],
        options={'constraints': [models.UniqueConstraint(fields=['sample', 'store'], name='unique_link')]},
    )]
""",
        }
        def verify(data, added=(migration,)):
            return ci.link_scope(data, added, data.__getitem__, old.__getitem__)

        link = verify(source)
        self.assertIsNotNone(link)
        files = {**self.files, "backend/tests/test_production_build_only_history.py": "",
                 "backend/tests/test_migration_graph.py": ""}
        changed = [ci.ROOT + path for path in source]
        changed.append(ci.ROOT + "backend/tests/test_production_build_only_history.py")
        name, suites = ci.select(changed, files, files.__getitem__, link=link)
        self.assertEqual(name, "influencers")
        for test in ("test_bd_cost", "test_migration_graph", "test_production_build_only_history"):
            self.assertIn("tests/" + test + ".py", suites["backend"])
        self.assertNotIn("tests/test_other.py", suites["backend"])
        for path in ("apps/influencers/permissions.py", "apps/finance/views.py"):
            self.assertIsNone(ci.select(changed + [ci.ROOT + "backend/" + path], files,
                                        files.__getitem__, link=link))
        self.assertIsNone(verify(source, ()))
        self.assertIsNone(verify({**source, models: source[models].replace("Existing", "Changed")}))
        self.assertIsNone(verify({**source, ci.FINGERPRINT: source[ci.FINGERPRINT] + "other = 1\n"}))
        self.assertIsNone(verify({**source, migration.replace("0070", "0071"): source[migration]}))
        for before, after in (("CreateModel", "AlterField"), ("StoreLink", "DifferentModel"),
                              ("related_name='+'", "related_name='links'"),
                              ("influencers.existing", "finance.invoice"),
                              ("operations = [", "operations = [migrations.RunPython(run), "),
                              ("'constraints':", "'db_table': 'other', 'constraints':")):
            with self.subTest(after=after):
                self.assertIsNone(verify({**source, migration: source[migration].replace(before, after)}))

    def test_direct_consumers_need_their_own_coverage(self):
        path = "backend/apps/influencers/models.py"
        link = ("influencers", {path})
        data = {
            **self.files,
            "backend/apps/finance/summary_service.py": "from apps.influencers.models import Sample",
            "backend/apps/configcenter/services.py": "from apps.influencers.bd_exchange_rates import rate",
            "backend/tests/test_misc.py": "from apps.finance.other import fixture",
        }
        def select():
            return ci.select([ci.ROOT + path], data, data.__getitem__, link=link)
        self.assertIsNone(select())
        data["backend/tests/test_finance_summary.py"] = ""
        data["backend/tests/test_summary.py"] = "from apps.finance.summary_service import refresh"
        backend = select()[1]["backend"]
        self.assertIn("tests/test_finance_summary.py", backend)
        self.assertIn("tests/test_summary.py", backend)
        self.assertNotIn("tests/test_misc.py", backend)
        data["backend/apps/permissions/adapter.py"] = "from apps.influencers.models import Sample"
        self.assertIsNone(select())

    def test_diff_uses_verified_parents_and_no_truncation(self):
        event = {"pull_request": {"base": {"sha": "base"}, "head": {"sha": "head"}}}
        with patch.object(ci, "git", return_value="stale head") as git:
            self.assertEqual(ci.changed_files(event), [])
            git.assert_called_once()
        paths = [f"test{i}.py" for i in range(400)]
        diff = "".join(f":100644 100644 a b M\0{p}\0" for p in paths)
        with patch.object(ci, "git", side_effect=["base head", diff]):
            self.assertEqual(ci.changed_files(event), paths)

    def test_renames_deletions_modes_and_malformed_diff_force_full(self):
        event = {"pull_request": {"base": {"sha": "base"}, "head": {"sha": "head"}}}
        for diff in (
            ":100644 000000 a b D\0old.py\0:000000 100644 a b A\0new.py\0",
            ":100644 120000 a b T\0symlink.py\0",
            ":000000 160000 a b A\0submodule\0",
            ":100644 100644 a b M\0truncated",
        ):
            with patch.object(ci, "git", side_effect=["base head", diff]):
                self.assertEqual(ci.changed_files(event), [])

    def test_failed_diff_does_not_emit_scoped_outputs(self):
        with patch.object(ci, "plan", side_effect=subprocess.TimeoutExpired("git", 30)):
            with patch("builtins.open") as output:
                ci.main()
                output.assert_not_called()

    def test_workflow_outputs_are_separate_safe_file_lists(self):
        result = self.select("frontend/src/views/influencers/OutreachTaskList.vue")
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "outputs"
            with patch.dict(os.environ, GITHUB_OUTPUT=str(output)), patch.object(ci, "plan", return_value=result):
                ci.main()
            rows = dict(line.split("=", 1) for line in output.read_text().splitlines())
            self.assertEqual({key: value.split() for key, value in rows.items()}, result[1])
        unsafe = {**self.files, "backend/tests/test_bd_bad name.py": ""}
        self.assertIsNone(ci.select([ci.ROOT + "backend/apps/influencers/views.py"], unsafe, unsafe.__getitem__))


if __name__ == "__main__":
    unittest.main()

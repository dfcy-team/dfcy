import hashlib
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

MODULE = Path(__file__).parents[1] / "v583_cloud_build_only.py"
spec = importlib.util.spec_from_file_location("v583", MODULE)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)

def sha(b): return hashlib.sha256(b).hexdigest()
def canonical(v): return json.dumps(v, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()

class ProtocolTests(unittest.TestCase):
    def test_identity_rejects_empty_disconnected_dirty_and_wrong_base_chain(self):
        base = "a" * 40; source = "b" * 40
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td); subprocess.run(["git", "init", "-q", str(repo)], check=True)
            subprocess.run(["git", "-C", str(repo), "-c", "user.name=T", "-c", "user.email=t@x", "commit", "--allow-empty", "-qm", "base"], check=True)
            b = subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"], text=True).strip()
            subprocess.run(["git", "-C", str(repo), "-c", "user.name=T", "-c", "user.email=t@x", "commit", "--allow-empty", "-qm", "source"], check=True)
            s = subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"], text=True).strip()
            tree = subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD^{tree}"], text=True).strip()
            backend=repo/"saas-collab-system/backend"
            for n in range(587):
                p=backend/f"apps/a/migrations/{n:04}.py"; p.parent.mkdir(parents=True,exist_ok=True); p.write_text("# fixture\n")
            migration_hash=hashlib.sha256()
            for p in sorted(backend.glob("apps/*/migrations/*.py")):
                migration_hash.update(p.relative_to(backend).as_posix().encode()); migration_hash.update(p.read_bytes().replace(b"\r\n",b"\n"))
            notes=[{"version":"2.44.583","date":"2026-11-29"}]+[{"version":str(n)} for n in range(80)]
            np=repo/"saas-collab-system/frontend/src/data/releaseNotes.json"; np.parent.mkdir(parents=True); np.write_text(json.dumps(notes))
            permissions=backend/'apps/permissions';permissions.mkdir(parents=True)
            exchange='menu.sales_management.sales_pre_shipment_adjustments.view'
            registry={'menus':[{'code':exchange,'metadata':{'status':'inactive','registry_status':'inactive'}},
                {'code':'menu.sales_management.warehouse_details.view','name':'仓库库存明细查询'}]}
            manifest={'permissions':[{'code':exchange,'lifecycle':'inactive'}],'catalog_hash':'fixture'}
            for name,value in [('menu_registry.json',registry),('permission_manifest.json',manifest),
                               ('frontend_permission_surface.json',{'catalog_hash':'fixture'})]:
                (permissions/name).write_text(json.dumps(value))
            subprocess.run(["git","-C",str(repo),"add","."],check=True)
            subprocess.run(["git","-C",str(repo),"-c","user.name=T","-c","user.email=t@x","commit","--amend","--no-edit","-q"],check=True)
            s=subprocess.check_output(["git","-C",str(repo),"rev-parse","HEAD"],text=True).strip()
            tree=subprocess.check_output(["git","-C",str(repo),"rev-parse","HEAD^{tree}"],text=True).strip()
            ident = {"source_sha":s,"source_tree":tree,"integration_base_933":b,"source_parent_chain":[[s,b]],"source_material_sha256":mod.fingerprint_source(repo),"migration_files":587,"migration_sha256":migration_hash.hexdigest(),"release_notes_sha256":sha(np.read_bytes()),"cloud_history_sha256":sha(canonical(notes[1:])),"cloud_history_count":80,"release_date":"2026-11-29"}
            with patch.object(mod,"INTEGRATION_BASE",b): self.assertTrue(mod.verify_source(repo, ident))
            for chain in ([], [[s, "c"*40]], [["d"*40,b]]):
                bad=dict(ident,source_parent_chain=chain)
                with patch.object(mod,"INTEGRATION_BASE",b), self.assertRaises(ValueError): mod.verify_source(repo,bad)
            (repo/"dirty").write_text("x")
            with patch.object(mod,"INTEGRATION_BASE",b), self.assertRaisesRegex(ValueError,"dirty"): mod.verify_source(repo,ident)

    def test_pr_file_pages_reject_duplicate_omission_and_fingerprint_drift(self):
        rows=[{"filename":f"f{i}","status":"modified","sha":f"{i:040x}"} for i in range(101)]
        records=sorted([dict(filename=r["filename"],status=r["status"],sha=r["sha"],previous_filename=None) for r in rows],key=lambda x:x["filename"])
        ident={"source_sha":"a"*40,"source_ref":"release/v583-cloud-integrated-20261129","source_pr_files_count":101,"source_pr_files_sha256":sha(canonical(records))}
        pr={"state":"open","draft":True,"merged":False,"merged_at":None,"head":{"sha":ident["source_sha"],"ref":ident["source_ref"],"repo":{"full_name":mod.REPOSITORY}},"base":{"ref":"main"},"changed_files":101}
        def fetch(p): return rows[:100] if p.endswith("page=1") else rows[100:] if p.endswith("page=2") else []
        self.assertEqual(len(mod.verify_pr_files(ident,pr,fetch)),101)
        for pages in ([rows[:100], rows[100:]+[rows[0]]],[rows[:100],[]]):
            with self.assertRaises(ValueError): mod.verify_pr_files(ident,pr,lambda p: pages[0] if "page=1" in p else pages[1])

    def test_ci_requires_exact_run_identity_and_named_five(self):
        i={"source_sha":"a"*40,"source_ref":"release/v583-cloud-integrated-20261129","strict_ci_runs":{"phase2-ci.yml":1,"phase3-ci.yml":2},"strict_ci_checks":mod.PHASES}
        def fetch(p):
            if "/jobs?" in p:
                wf="phase2-ci.yml" if "/1/" in p else "phase3-ci.yml"
                wf="phase2-ci.yml" if "/1/attempts/" in p else "phase3-ci.yml"
                return {"total_count":5,"jobs":[{"name":n,"status":"completed","conclusion":"success"} for n in mod.PHASES[wf]]}
            rid=int(p.rsplit("/",1)[1]); wf="phase2-ci.yml" if rid==1 else "phase3-ci.yml"
            return {"id":rid,"head_sha":i["source_sha"],"path":".github/workflows/"+wf,"head_branch":i["source_ref"],"event":"workflow_dispatch","run_attempt":1,"status":"completed","conclusion":"success"}
        mod.verify_ci(i,fetch)
        with self.assertRaises(ValueError): mod.verify_ci(i,lambda p: dict(fetch(p),conclusion="failure") if "/2" in p else fetch(p))

    def test_annotated_approval_double_snapshot_detects_object_or_payload_change(self):
        c="b"*40;s="a"*40; name="v583-cloud-build-approval/"+c; obj="c"*40
        msg=json.dumps({"scope":"V583_BUILD_ARTIFACTS_ONLY","source_sha":s,"control_sha":c,"run_id":9,"attempt":1,"production_cutover_authorized":False})
        values={"git/ref/tags/"+name:{"ref":"refs/tags/"+name,"object":{"type":"tag","sha":obj}},"git/tags/"+obj:{"tag":name,"object":{"type":"commit","sha":c},"message":msg}}
        self.assertEqual(mod.approval_snapshot(c,s,9,values.__getitem__),obj)
        with self.assertRaises(ValueError): mod.approval_snapshot(c,s,9,lambda p: dict(values[p],message=msg.replace('"attempt": 1','"attempt": 2')))
        with self.assertRaises(ValueError): mod.approval_snapshot(c,s,9,lambda p: {**values[p],"object":{"type":"tag","sha":"d"*40}} if p.startswith("git/ref") else values.get(p,{}))

    def test_manifest_bundle_and_completed_admission_are_end_to_end_checked(self):
        i={"source_sha":"a"*40,"source_tree":"b"*40,"migration_sha256":"c"*64,"release_notes_sha256":"d"*64,
           "cloud_baseline_receipt_sha256":mod.CLOUD_BASELINE_SHA}
        c="e"*40; tag="f"*40; runid=77
        name="v583-cloud-build-approval/"+c
        msg=json.dumps({"scope":"V583_BUILD_ARTIFACTS_ONLY","source_sha":i["source_sha"],"control_sha":c,"run_id":runid,"attempt":1,"production_cutover_authorized":False})
        api={"git/ref/tags/"+name:{"ref":"refs/tags/"+name,"object":{"type":"tag","sha":tag}},"git/tags/"+tag:{"tag":name,"object":{"type":"commit","sha":c},"message":msg}}
        fetch=api.__getitem__
        with tempfile.TemporaryDirectory() as td:
            d=Path(td); (d/"prepublish-admission.json").write_text(json.dumps({"status":"PASS_BEFORE_REGISTRY_WRITE","source_sha":i["source_sha"],"control_sha":c,"run_id":runid,"attempt":1,"approval_tag_object_sha":tag}))
            (d/"image-readback.json").write_text(json.dumps({"status":"PASS_IMMUTABLE_IMAGE_CONTENT_READBACK","network":"none","production_used":False,"RELEASE_SHA":i["source_sha"],"RELEASE_MIGRATION_SHA":i["migration_sha256"],"RELEASE_NOTES_SHA":i["release_notes_sha256"],"BACKEND_IMAGE":"ghcr.io/dfcy-team/dfcy/saas-collab-backend@sha256:"+"1"*64,"FRONTEND_IMAGE":"ghcr.io/dfcy-team/dfcy/saas-collab-frontend@sha256:"+"2"*64,"REQUESTED_REDIS":mod.REDIS}))
            (d/"redis-version.txt").write_text("Redis server v=7.2.0")
            receipt=mod.manifest_bundle(i,d,c,str(runid),"sha256:"+"1"*64,"sha256:"+"2"*64,fetch)
            run={"id":runid,"status":"completed","conclusion":"success","path":mod.WORKFLOW,"event":"workflow_dispatch","head_sha":c,"head_branch":"main","run_attempt":1}
            self.assertEqual(mod.verify_completed_bundle(i,d,run,c,fetch),receipt)
            (d/"build-only-receipt.json").write_text((d/"build-only-receipt.json").read_text().replace('BUILT_NOT_DEPLOYED','DEPLOYED'))
            with self.assertRaises(ValueError): mod.verify_completed_bundle(i,d,run,c,fetch)

    def test_workflows_pin_both_checkouts_paths_permissions_and_hold(self):
        import yaml
        root=MODULE.parents[4]
        control=yaml.load((root/".github/workflows/v583-cloud-control-checks.yml").read_text(),Loader=yaml.BaseLoader)
        build=yaml.load((root/".github/workflows/v583-cloud-artifacts-build-only.yml").read_text(),Loader=yaml.BaseLoader)
        checks=(root/".github/workflows/v583-cloud-control-checks.yml").read_text()
        self.assertIn("tests/**",checks)
        steps=build["jobs"]["validate"]["steps"]
        checkouts=[x for x in steps if x.get("uses","").startswith("actions/checkout")]
        self.assertEqual(len(checkouts),2)
        self.assertIn("github.sha",str(checkouts[0])); self.assertIn("inputs.release_sha",str(checkouts[1]))
        self.assertIn("business/saas-collab-system/backend",(root/".github/workflows/v583-cloud-artifacts-build-only.yml").read_text())
        raw=(root/".github/workflows/v583-cloud-artifacts-build-only.yml").read_text()
        for marker in ("actions: read","pull-requests: read","GH_TOKEN","prepublish","manifest","HOLD.json","upload-artifact@v4","network none","saas-collab-system/backend"):
            self.assertIn(marker,raw)
        self.assertIn("prepublish-admission",(MODULE.parent/"v583_cloud_build_only.py").read_text(encoding='utf-8'))

    def test_frontend_quality_explicitly_preserves_production_mode(self):
        import yaml
        root = MODULE.parents[4]
        workflow = yaml.safe_load((root / ".github/workflows/v583-cloud-artifacts-build-only.yml").read_text(encoding="utf-8"))
        quality = workflow["jobs"]["frontend-quality"]
        steps = [step for step in quality["steps"] if "npm run build" in step.get("run", "")]
        self.assertEqual(len(steps), 1)
        env = steps[0].get("env", {})
        self.assertEqual(env.get("VITE_USE_MOCK"), "false")
        self.assertIsInstance(env["VITE_USE_MOCK"], str)
        self.assertEqual(env.get("VITE_API_BASE_URL"), "")
        self.assertIn("--ignore-scripts --engine-strict", steps[0]["run"])
        self.assertIn("--audit-level=low", steps[0]["run"])
        frontend = next(step for step in workflow["jobs"]["build"]["steps"] if step.get("id") == "frontend")
        self.assertIn("VITE_USE_MOCK=false", frontend["with"]["build-args"])
        self.assertIn("VITE_API_BASE_URL=", frontend["with"]["build-args"])

    def test_load_identity_pending_and_invalid_contracts_fail_closed(self):
        valid={"schema_version":1,"status":"approved","source_approval":"approved",
            "source_sha":"a"*40,"source_tree":"b"*40,"controller_base":"c"*40,
            "integration_base_933":mod.INTEGRATION_BASE,"source_pr":670,
            "source_ref":"release/v583-cloud-integrated-20261129","source_pr_files_count":1431,
            "strict_ci_runs":{"phase2-ci.yml":1,"phase3-ci.yml":2},"strict_ci_checks":mod.PHASES,
            "migration_files":587,"release_version":"2.44.583","redis_image":mod.REDIS,
            "release_date":"2026-11-29","cloud_history_count":80,
            "production_cutover_authorized":False,"source_pr_do_not_merge":True,"exchange_menu_inactive":True,
            "source_parent_chain":[["a"*40,mod.INTEGRATION_BASE]]}
        for key in ("source_material_sha256","migration_sha256","release_notes_sha256",
                    "cloud_history_sha256","source_pr_files_sha256","cloud_baseline_receipt_sha256"):
            valid[key]="d"*64
        invalid=[{"status":"pending"},{"source_approval":"pending"},{"source_ref":"main"},
            {"migration_files":586},{"production_cutover_authorized":True},{"source_pr_do_not_merge":False},
            {"exchange_menu_inactive":False},
            {"redis_image":"redis:latest"},{"source_parent_chain":[]},
            {"source_parent_chain":[["a"*40,"e"*40]]},
            {"strict_ci_runs":{"phase2-ci.yml":1,"phase3-ci.yml":1}}]
        with tempfile.TemporaryDirectory() as td:
            p=Path(td)/"identity.json";p.write_text(json.dumps(valid))
            self.assertEqual(mod.load_identity(p),valid)
            for change in invalid:
                with self.subTest(change=change):
                    p.write_text(json.dumps(dict(valid,**change)))
                    with self.assertRaises(ValueError):mod.load_identity(p)
            script=Path(td)/"controller.py";script.write_bytes(MODULE.read_bytes())
            (Path(td)/"v583-cloud-build-only-identity.json").write_text('{"status":"pending"}')
            result=subprocess.run([__import__('sys').executable,str(script),'validate',
                '--source-root',td,'--control-root',td],capture_output=True,text=True)
            self.assertNotEqual(result.returncode,0)
            self.assertIn('identity pending',result.stderr)

    def test_runtime_independent_control_and_single_attempt_are_enforced(self):
        c="e"*40;s="a"*40
        env={"GITHUB_REPOSITORY":mod.REPOSITORY,"GITHUB_REF":"refs/heads/main",
            "GITHUB_RUN_ATTEMPT":"1","APPROVED_CONTROL_SHA":c,"OWNER_APPROVED_CONTROL_SHA":c,
            "GITHUB_SHA":c,"REQUESTED_SHA":s,"REQUESTED_REDIS":mod.REDIS,"GITHUB_RUN_ID":"77"}
        identity={"source_sha":s,"release_date":mod.datetime.now(mod.timezone(mod.timedelta(hours=8))).date().isoformat(),
            "controller_base":"b"*40,"cloud_baseline_receipt_sha256":mod.CLOUD_BASELINE_SHA}
        with patch.object(mod,'git',return_value=c),patch.object(mod.subprocess,'run'), \
                patch.object(mod,'verify_source'),patch.object(mod,'verify_github_admission') as api:
            with patch.dict(os.environ,env,clear=True):
                self.assertEqual(mod.runtime(identity,Path('.'),Path('.')),(c,'77'))
                api.assert_called_once()
            for bad in ({"GITHUB_RUN_ATTEMPT":"2"},{"OWNER_APPROVED_CONTROL_SHA":"f"*40},
                        {"GITHUB_REF":"refs/heads/other"},{"REQUESTED_SHA":"c"*40},
                        {"REQUESTED_REDIS":"redis:latest"}):
                with self.subTest(bad=bad),patch.dict(os.environ,dict(env,**bad),clear=True),self.assertRaises(ValueError):
                    mod.runtime(identity,Path('.'),Path('.'))

    def test_approval_wait_never_retries_nonmissing_errors_or_extends_window(self):
        from urllib.error import HTTPError
        def missing(path):raise HTTPError('https://example.invalid',404,'not yet created',{},None)
        def denied(path):raise HTTPError('https://example.invalid',403,'denied',{},None)
        with self.assertRaises(HTTPError):mod.wait_approval({'source_sha':'a'*40},'b'*40,77,0,missing)
        with self.assertRaises(HTTPError):mod.wait_approval({'source_sha':'a'*40},'b'*40,77,600,denied)
        with self.assertRaises(ValueError):mod.wait_approval({'source_sha':'a'*40},'b'*40,77,601,missing)

    def test_cloud_baseline_is_actual_bound_receipt_not_just_hex(self):
        identity={'cloud_baseline_receipt_sha256':mod.CLOUD_BASELINE_SHA}
        result=mod.verify_cloud_baseline(identity)
        self.assertEqual(result['migration_records'],566)
        self.assertEqual(result['python_files'],1614)
        self.assertFalse(result['production_probe_performed_by_build'])
        with self.assertRaises(ValueError):mod.verify_cloud_baseline({'cloud_baseline_receipt_sha256':'a'*64})
        with tempfile.TemporaryDirectory() as td:
            bad=Path(td)/'baseline.json';bad.write_text('{"writes":0}')
            with self.assertRaises(ValueError):mod.verify_cloud_baseline(identity,bad)

    def test_artifact_origin_binds_real_api_id_zip_digest_and_extracted_bytes(self):
        import zipfile
        identity={'source_sha':'a'*40};run={'id':77}
        name='production-cloud-v583-build-only-'+identity['source_sha']+'-77-1'
        with tempfile.TemporaryDirectory() as td:
            parent=Path(td);root=parent/'extracted';root.mkdir();archive=parent/'artifact.zip'
            (root/'evidence.json').write_bytes(b'{"verified":true}')
            with zipfile.ZipFile(archive,'w') as z:z.write(root/'evidence.json','evidence.json')
            row={'id':42,'name':name,'expired':False,'workflow_run':{'id':77},
                'digest':'sha256:'+sha(archive.read_bytes())}
            def fetch(p):
                self.assertEqual(p,'actions/runs/77/artifacts?per_page=100')
                return {'total_count':1,'artifacts':[row]}
            self.assertEqual(mod.verify_artifact_archive(identity,run,42,archive,root,fetch)['artifact_id'],42)
            for change in ({'id':43},{'expired':True},{'name':'wrong'},{'workflow_run':{'id':78}},
                           {'digest':None},{'digest':'sha256:'+'f'*64}):
                with self.subTest(change=change),self.assertRaises(ValueError):
                    mod.verify_artifact_archive(identity,run,42,archive,root,
                        lambda p:{'total_count':1,'artifacts':[dict(row,**change)]})
            (root/'evidence.json').write_bytes(b'{"verified":false}')
            with self.assertRaisesRegex(ValueError,'extracted bytes'):
                mod.verify_artifact_archive(identity,run,42,archive,root,fetch)
            (root/'evidence.json').write_bytes(b'{"verified":true}')
            (root/'extra').write_text('not in archive')
            with self.assertRaisesRegex(ValueError,'extra or missing'):
                mod.verify_artifact_archive(identity,run,42,archive,root,fetch)

    def test_artifact_origin_rejects_path_traversal_even_with_matching_archive_hash(self):
        import zipfile
        identity={'source_sha':'a'*40};run={'id':77}
        with tempfile.TemporaryDirectory() as td:
            p=Path(td);root=p/'extracted';root.mkdir();archive=p/'unsafe.zip'
            with zipfile.ZipFile(archive,'w') as z:z.writestr('../outside.json','no')
            row={'id':42,'name':'production-cloud-v583-build-only-'+identity['source_sha']+'-77-1',
                'expired':False,'workflow_run':{'id':77},'digest':'sha256:'+sha(archive.read_bytes())}
            with self.assertRaisesRegex(ValueError,'unsafe ZIP'):
                mod.verify_artifact_archive(identity,run,42,archive,root,
                    lambda p:{'total_count':1,'artifacts':[row]})

if __name__ == "__main__": unittest.main()

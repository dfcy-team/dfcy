"""Fail-closed local source identity gate for cumulative V583."""
import hashlib
import base64
import json
import subprocess
import sys
import datetime
import urllib.request
from pathlib import Path

IDENTITY = Path(__file__).with_name("v583-cumulative-source-identity.json")
APP = "933f2ef30f20d94c40806bfcb7a0dabcc880a7bf"
PARENT = "178d4ce1878c81e3e32dcd0ca84209347b0565ed"
CONTROL_BASE = "9ad3d34ef07eb33cce524aacdca0490eb9e232ff"
EXPECTED_BASELINE_SHA = "faf1195ac6c72ebe4e6061af0042098d4677fcc6eb2db492bd35e4718f46d9c3"
HISTORICAL_CHECKPOINT_SHA = EXPECTED_BASELINE_SHA
EXPECTED_FX_CHECKPOINT_SHA = "6707cf0b35f377a62a7bc5ed55aad0a4c577d75784b336a5869c86d33b4696f6"
EXPECTED_DISPATCH_BASELINE_SHA = "e383b3acb0f5cc1585f87b13fdd65c5e1906daf8e4e3dd931b79dd2ba6707213"
EXPECTED_AFFILIATE_BRIDGE_RECEIPT_SHA = "9b24e89809d49e76bd93258ec67d9a9130fa7b96a606b1084c3fbad66eb2ca6f"
EXPECTED_FX_BRIDGE_RECEIPT_SHA = "3170a889df6b85b075ae40018f5c049b1304249722b412befeb5cd44ddd28503"
SOURCE_PR = 668
SOURCE_BRANCH = "release/v562-v583-vm-20261128"
SOURCE_RUNS = {"phase2-ci.yml": 46166630465, "phase3-ci.yml": 46166639518}
MYSQL_IMAGE_ID = "sha256:8dbcf531a03aade657e181b9cf2f1d1803ce621a1d55610cb44cb531ab7d7db6"
EXPECTED_JOBS = {
    "phase2-ci.yml": {"Repository safety and file guard", "Django and pytest", "Frontend build observation gate", "Docker Compose configuration", "RPA samples and required documents"},
    "phase3-ci.yml": {"Repository safety and forbidden file guard", "Phase 3 Django, data quality, and pytest", "Frontend build without dependency lifecycle scripts", "Docker Compose placeholder configuration", "RPA samples and Phase 3 documents"},
}
EXPECTED_COUNTS = {"before_tables": 439, "after_tables": 441, "before_nodes": 558,
                   "after_nodes": 560, "projected_old_tables": 436, "projected_old_rows": 3590089,
                   "ddl_operations": 3, "changed_nodes": 2, "replay_count": 0,
                   "constraint_violations": 0, "mismatched_chunks": 0,
                   "new_table_rows": 0, "permission_delta": 8, "content_type_delta": 2,
                   "tests_total": 265, "tests_passed": 265, "tests_failed": 0,
                   "tests_errors": 0, "tests_skipped": 0, "production_writes": 0,
                   "external_calls": 0, "oom_kills": 0, "restarts": 0}
EXPECTED_FLAGS = ("rbac_preserved", "custom_permissions_preserved", "new_boolean_false_nonnull",
                  "restored_snapshot_bound", "after_snapshot_bound", "migration_artifact_bound",
                  "test_manifest_bound", "junit_bound", "log_proof_bound", "private_image_ids_bound",
                  "container_caps_bound", "ownership_verified", "both_new_tables_empty")
EXPECTED_RESULT_KEYS = {"tests.xml", "tests.log", "tests-proof.json", "migration-proof.json",
                        "restored-before-snapshot.json", "migrated-after-snapshot.json", "verify-final-proof.json"}
EXPECTED_CONTEXTS = {
    "Repository safety and file guard", "Django and pytest", "Frontend build observation gate",
    "Docker Compose configuration", "RPA samples and required documents",
    "Repository safety and forbidden file guard", "Phase 3 Django, data quality, and pytest",
    "Frontend build without dependency lifecycle scripts", "Docker Compose placeholder configuration",
    "RPA samples and Phase 3 documents",
}
EXPECTED_GOVERNANCE_API_HASHES = {
    "protection": "b066a0488ce15b9e4ac59fc7462bc6516681c7dcc758b2e40ed8b559e41166aa",
    "ruleset_listing": "4f53cda18c2baa0c0354bb5f9a3ecbe5ed12ab4d8e11ba873c2f11161202b945",
    "ruleset_details": "4f53cda18c2baa0c0354bb5f9a3ecbe5ed12ab4d8e11ba873c2f11161202b945",
    "effective_rules": "4f53cda18c2baa0c0354bb5f9a3ecbe5ed12ab4d8e11ba873c2f11161202b945",
}


def canonical_seal(value):
    body = {k: v for k, v in value.items() if k not in ("seal_sha256", "identity_pinned_sha256")}
    return sha(json.dumps(body, sort_keys=True, separators=(",", ":")).encode())


def proof_body_sha(value):
    body = {k: v for k, v in value.items() if k != "proof_sha256"}
    raw = (json.dumps(body, sort_keys=True, indent=2, ensure_ascii=True) + "\n").encode("utf-8")
    return sha(raw)


def validate_actual_proofs(identity, receipts):
    """Validate only path-free, sealed aggregate receipts; never accept status-only stubs."""
    require(identity.get("schema_version") == 1, "unsupported V583 contract schema")
    require(identity.get("status") == "READY" and set(receipts) == {"baseline", "backup", "rehearsal", "source_ci"},
            "actual V583 proof set is pending or incomplete")
    expected = {"source_sha": APP, "source_tree": identity["tree"], "parent_sha": PARENT,
                "archive_sha256": identity["archive"]["sha256"], "archive_bytes": identity["archive"]["bytes"]}
    for kind, receipt in receipts.items():
        require(receipt.get("schema_version") == 1 and receipt.get("status") == "READY", f"{kind} proof not READY")
        require(receipt.get("seal_sha256") == canonical_seal(receipt), f"{kind} proof seal invalid")
        require(identity.get("proof_receipt_sha256", {}).get(kind) == receipt["seal_sha256"],
                f"{kind} proof is not pinned by source identity")
        raw_digest = receipt.get("raw_receipt_sha256", "")
        require(len(raw_digest) == 64 and all(c in "0123456789abcdef" for c in raw_digest),
                f"{kind} raw receipt byte digest missing")
        require(identity.get("raw_receipt_sha256", {}).get(kind) == raw_digest,
                f"{kind} raw receipt is not independently pinned")
        require(all(receipt.get(k) == v for k, v in expected.items()), f"{kind} proof source/archive binding mismatch")
    baseline, backup, rehearsal, ci = (receipts[k] for k in ("baseline", "backup", "rehearsal", "source_ci"))
    require(baseline.get("read_only") is True and baseline.get("writes") == 0 and baseline.get("external_calls") == 0,
            "baseline must be a sealed read-only snapshot")
    require(baseline.get("tables") == 439 and baseline.get("nodes") == 558 and baseline.get("roles") == 14,
            "baseline schema/runtime/role counts mismatch")
    require(baseline.get("snapshot_sha256") == EXPECTED_BASELINE_SHA and baseline.get("parent_source_sha") == PARENT,
            "baseline snapshot hash/source binding mismatch")
    require(len(baseline.get("rbac_sha256", "")) == 64 and len(baseline.get("custom_permissions_sha256", "")) == 64,
            "baseline RBAC/custom permission seals missing")
    require(backup.get("gzip_valid") is True and backup.get("atomic_no_replace") is True and backup.get("retained") is True
            and backup.get("bytes", 0) > 0 and backup.get("checkpoint_sha256") == rehearsal.get("checkpoint_sha256"),
            "backup checkpoint/retention proof mismatch")
    require(backup.get("bytes") == 566318032 and backup.get("archive_sha256") == expected["archive_sha256"]
            and backup.get("content_sha256") == "7e649785f9a956635e03efec92db8ddaf13d0441254ab4531715708578b92c5c"
            and backup.get("raw_receipt_sha256") == "faff38b6d6af47a9c59d4cd368b4febdd2bc16e4a5e9eacfd6a8a37ede6a18f1"
            and backup.get("checkpoint_sha256") == "faf1195ac6c72ebe4e6061af0042098d4677fcc6eb2db492bd35e4718f46d9c3",
            "actual LF backup/archive/checkpoint binding mismatch")
    require(rehearsal.get("cleanup_complete") is True and rehearsal.get("production_db_used") is False
            and rehearsal.get("raw_rows_exported") is False and rehearsal.get("runtime_unchanged") is True,
            "rehearsal/cleanup safety proof incomplete")
    for key, value in EXPECTED_COUNTS.items():
        require(rehearsal.get(key) == value, f"rehearsal aggregate mismatch: {key}")
    require(all(rehearsal.get(flag) is True for flag in EXPECTED_FLAGS), "rehearsal exact artifacts/permissions/runtime proof incomplete")
    hashes = rehearsal.get("results_sha256", {})
    require(set(hashes) == EXPECTED_RESULT_KEYS and all(len(x) == 64 and all(c in "0123456789abcdef" for c in x) for x in hashes.values()),
            "canonical snapshot/migration/test/cleanup result hashes incomplete")
    require(rehearsal.get("checkpoint_sha256") == backup.get("checkpoint_sha256")
            and rehearsal.get("backup_sha256") == backup.get("content_sha256")
            and rehearsal.get("archive_sha256") == expected["archive_sha256"]
            and rehearsal.get("migration_sha256") == identity.get("migration_sha256"),
            "rehearsal cross-artifact digest binding mismatch")
    migration, tests, final = rehearsal.get("migration"), rehearsal.get("tests"), rehearsal.get("verify_final")
    require(isinstance(migration, dict) and isinstance(tests, dict) and isinstance(final, dict), "actual migration/test/final projections missing")
    require((migration.get("source_sha"), migration.get("source_tree"), migration.get("parent_sha"), migration.get("migration_sha256"))
            == (APP, identity["tree"], PARENT, identity.get("migration_sha256")), "migration proof source/digest mismatch")
    require(migration.get("before", {}).get("tables") == 439 and migration.get("before", {}).get("nodes") == 558
            and migration.get("after", {}).get("tables") == 441 and migration.get("after", {}).get("nodes") == 560
            and migration.get("before", {}).get("rows") == 3590089
            and migration.get("after", {}).get("rows") == 3590089
            and migration.get("new_nodes") == [["finance", "0021_scheduled_summary_snapshots"], ["influencers", "0054_outreach_pause_source"]]
            and migration.get("expected_ddl_operations") == 3 and migration.get("schema_diff_count") == 0
            and migration.get("constraint_violations") == 0 and migration.get("replay_changed") == 0
            and migration.get("mismatched_chunks") == [] and migration.get("roles_unchanged") is True
            and migration.get("content_types_added") == 2 and migration.get("auth_permissions_added") == 8
            and migration.get("role_grants_changed") == 0 and migration.get("new_tables_empty") is True
            and migration.get("paused_from_pending_nonzero_or_null") == 0
            and final.get("roles_sha256") == baseline.get("rbac_sha256")
            and rehearsal.get("custom_permissions_sha256") == baseline.get("custom_permissions_sha256")
            and migration.get("protected_old_tables") == 436 and migration.get("old_projected_hashes_equal") is True,
            "migration semantic projection mismatch")
    require(tests.get("source_sha") == APP and tests.get("source_tree") == identity["tree"]
            and tests.get("migration_sha256") == identity.get("migration_sha256")
            and tests.get("tests") == {"tests": 265, "failures": 0, "errors": 0, "skipped": 0}, "exact 265-test proof mismatch")
    dependency = tests.get("pymupdf_test_only", {})
    require(dependency.get("version") == "1.26.6"
            and dependency.get("wheel_sha256") == "7777d0b7124c2ebc94849536b6a1fb85d158df3b9d873935e63036559391534c"
            and dependency.get("isolated_dependency_directory_verified") is True
            and dependency.get("offline") is True
            and dependency.get("production_requirements_changed") is False
            and len(dependency.get("import_path_sha256", "")) == 64
            and final.get("pymupdf_test_only_sha256") == sha(json.dumps(dependency, sort_keys=True, separators=(",", ":")).encode()),
            "actual private test dependency provenance is missing or not cross-bound")
    require(final.get("source_sha") == APP and final.get("source_tree") == identity["tree"] and final.get("parent_sha") == PARENT
            and final.get("migration_sha256") == identity.get("migration_sha256")
            and final.get("checkpoint_sha256") == backup.get("checkpoint_sha256")
            and final.get("backup_sha256") == backup.get("content_sha256")
            and final.get("business_rows") == 3590089
            and set(final.get("files_sha256", {})) == {"tests.xml", "tests.log", "tests-proof.json", "migration-proof.json", "restored-before-snapshot.json", "migrated-after-snapshot.json"}
            and all(rehearsal["results_sha256"].get(n) == h for n, h in final.get("files_sha256", {}).items())
            and rehearsal["results_sha256"].get("verify-final-proof.json") == final.get("proof_sha256"),
            "final proof/artifact hash cross-binding mismatch")
    require(migration.get("proof_sha256") == proof_body_sha(migration)
            and tests.get("proof_sha256") == proof_body_sha(tests)
            and final.get("proof_sha256") == proof_body_sha(final), "canonical proof body digest mismatch")
    expected_cases = "c48b444a71cdf8b7606deb224a3cf47770b6e5fe52bfa7416a7177c9e6de4c98"
    require(tests.get("expected_testcases_sha256") == expected_cases and final.get("expected_testcases_sha256") == expected_cases
            and tests.get("junit_sha256") == rehearsal["results_sha256"].get("tests.xml")
            and tests.get("log_sha256") == rehearsal["results_sha256"].get("tests.log")
            and tests.get("proof_sha256") == rehearsal["results_sha256"].get("tests-proof.json")
            and migration.get("proof_sha256") == rehearsal["results_sha256"].get("migration-proof.json")
            and tests.get("nodeids_sha256") == "bda89fff662c1db2f93a77761ff254b8c6af55a1daaecad543d81c9f24ff3456"
            and final.get("tests_junit_sha256") == rehearsal["results_sha256"].get("tests.xml")
            and final.get("before_snapshot_sha256") == migration.get("before_snapshot_sha256")
            and final.get("after_snapshot_sha256") == migration.get("after_snapshot_sha256")
            and migration.get('before_snapshot_sha256') == rehearsal['results_sha256'].get('restored-before-snapshot.json')
            and migration.get('after_snapshot_sha256') == rehearsal['results_sha256'].get('migrated-after-snapshot.json')
            and final.get('tests_proof_sha256') == tests.get('proof_sha256')
            and final.get('migration_proof_sha256') == migration.get('proof_sha256'),
            "exact 265-node manifest/JUnit/log/snapshot aliases mismatch")
    require(rehearsal.get("removed_container_ids_count") == 2 and rehearsal.get("image_ids_private") is True,
            "rehearsal container/image closure mismatch")
    require(rehearsal.get("mysql_image_id") == MYSQL_IMAGE_ID
            and len(rehearsal.get("dependency_runtime_image_id", "")) == 71
            and rehearsal.get("dependency_runtime_image_id", "").startswith("sha256:")
            and baseline.get("runtime_image_id") == rehearsal.get("dependency_runtime_image_id"),
            "private migration/runtime image ID binding mismatch")
    require(rehearsal.get("resource_limits", {}).get("minimum_available_mib") == 1664
            and rehearsal.get("resource_limits", {}).get("swap_disabled") is True
            and set(rehearsal.get("terminal", {})) == set(rehearsal.get("cleanup_results", {}))
            and len(rehearsal.get("terminal", {})) == 2
            and all(v.get("status") == "running" and v.get("oom_killed") is False and v.get("restart_count") == 0
                    for v in rehearsal["terminal"].values())
            and all(v.get("identity_verified") is True and v.get("health_ok") is True
                    and v.get("remove_attempted") is True and v.get("removed") is True
                    for v in rehearsal["cleanup_results"].values())
            and len(rehearsal.get("removed_container_ids_sha256", "")) == 64,
            "container caps, terminal state, ownership, and cleanup closure mismatch")
    require(ci.get("phase2_run_id") == SOURCE_RUNS["phase2-ci.yml"] and ci.get("phase3_run_id") == SOURCE_RUNS["phase3-ci.yml"],
            "source CI run IDs differ from frozen exact attempts")
    return True


def validate_dispatch_projections(identity):
    """Validate separately sealed current baseline and the reviewed FX-only delta."""
    baseline = identity.get("dispatch_baseline")
    bridge = identity.get("fx_delta_bridge")
    affiliate = identity.get("affiliate_delta_bridge")
    require(isinstance(baseline, dict) and isinstance(bridge, dict) and isinstance(affiliate, dict),
            "fresh dispatch baseline or chained FX/affiliate delta bridge is missing")
    require(baseline.get("seal_sha256") == canonical_seal(baseline),
            "fresh dispatch baseline seal invalid")
    require(identity.get("dispatch_baseline_seal_sha256") == baseline.get("seal_sha256"),
            "fresh dispatch baseline seal is not pinned by source identity")
    require(baseline.get("status") == "READY" and baseline.get("source_sha") == APP
            and baseline.get("parent_source_sha") == PARENT
            and baseline.get("snapshot_sha256") == EXPECTED_DISPATCH_BASELINE_SHA
            and all(len(baseline.get(k, "")) == 64 for k in ("database_sha256", "rbac_sha256", "runtime_sha256"))
            and (baseline.get("tables"), baseline.get("nodes"), baseline.get("protected_business_tables"), baseline.get("protected_business_rows"))
                == (439, 558, 436, 3590091),
            "fresh dispatch baseline projection mismatch")
    require(bridge.get("status") == "PASS" and bridge.get("seal_sha256") == canonical_seal(bridge),
            "FX delta bridge is not separately sealed PASS")
    require(identity.get("fx_delta_bridge_seal_sha256") == bridge.get("seal_sha256"),
            "FX delta bridge seal is not pinned by source identity")
    require(len(EXPECTED_FX_BRIDGE_RECEIPT_SHA) == 64
            and bridge.get("raw_receipt_sha256") == EXPECTED_FX_BRIDGE_RECEIPT_SHA
            and identity.get("fx_delta_bridge_raw_receipt_sha256") == EXPECTED_FX_BRIDGE_RECEIPT_SHA,
            "FX bridge raw receipt SHA is not pinned after independent review")
    require(bridge.get("old_snapshot_sha256") == HISTORICAL_CHECKPOINT_SHA
            and bridge.get("new_snapshot_sha256") == EXPECTED_FX_CHECKPOINT_SHA
            and bridge.get("source_sha") == APP and bridge.get("parent_source_sha") == PARENT
            and bridge.get("other_business_tables_unchanged") == 434
            and bridge.get("country_rows") == 56 and bridge.get("country_other_fields_unchanged") is True
            and bridge.get("daily_old_rows") == 46 and bridge.get("daily_old_rows_unchanged") is True
            and bridge.get("daily_appended_rows") == 2
            and bridge.get("allowed_rate_fields") == ["cny_exchange_rate", "exchange_rate_date", "exchange_rate_source", "exchange_rate_updated_at"]
            and bridge.get("auto_increment_delta") == 2
            and bridge.get("rbac_runtime_ledgers_unchanged") is True
            and bridge.get("migrations_fx_disjoint") is True,
            "FX delta bridge projection mismatch")
    require(affiliate.get("status") == "PASS" and affiliate.get("seal_sha256") == canonical_seal(affiliate)
            and identity.get("affiliate_delta_bridge_seal_sha256") == affiliate.get("seal_sha256")
            and affiliate.get("raw_receipt_sha256") == EXPECTED_AFFILIATE_BRIDGE_RECEIPT_SHA
            and identity.get("affiliate_delta_bridge_raw_receipt_sha256") == EXPECTED_AFFILIATE_BRIDGE_RECEIPT_SHA
            and affiliate.get("provenance_sha256") == "d96932ac7c8eb08656b55ac35791b978530312467bf01226456c08d9e2b8f7fd"
            and type(affiliate.get("writer_changed_row_count")) is int and affiliate.get("writer_changed_row_count") == 1
            and affiliate.get("writer_source_predicate") == "source=bd_settlement_v2_history"
            and affiliate.get("writer_task_terminal_states") == ["received", "succeeded"]
            and affiliate.get("writer_task_ids") == ["e5c2de72-154c-4b75-ac01-22c7d773027c", "9dfdd5a5-4dc1-48d8-97b5-58814310e983"]
            and affiliate.get("writer_file_sha256") == {'apps/influencers/attribution.py': '4ec324ee8d6215d72e836599d3cc18823952e95de941ee7816532f9be8571f92', 'apps/influencers/tasks.py': '31812507bb59c9d31cb0bc53d910a4e8f217dbcad4ad3fd5611a7aff1372e7be', 'config/settings/base.py': '70b4453e792c658ac2606d09da22c3bafbd1e259fbf7acf1468f20286ab05f2c'}
            and affiliate.get("old_snapshot_sha256") == EXPECTED_FX_CHECKPOINT_SHA
            and affiliate.get("new_snapshot_sha256") == EXPECTED_DISPATCH_BASELINE_SHA
            and affiliate.get("source_sha") == APP and affiliate.get("parent_source_sha") == PARENT
            and affiliate.get("table") == "influencers_affiliateimportstate" and affiliate.get("rows") == 3
            and affiliate.get("changed_columns") == {"cursor": 1, "updated_at": 1}
            and affiliate.get("other_fields_unchanged") is True
            and affiliate.get("other_business_tables_unchanged") == 435
            and affiliate.get("schema_rbac_runtime_ledgers_unchanged") is True
            and affiliate.get("actual_scheduled_writer_verified") is True
            and affiliate.get("database_writes_by_verification") == 0
            and affiliate.get("business_rows_exported") is False,
            "affiliate cursor bridge projection mismatch")
    old = identity.get("proofs", {}).get("baseline", {})
    require(old.get("snapshot_sha256") == HISTORICAL_CHECKPOINT_SHA
            and baseline.get("database_sha256") != old.get("database_sha256")
            and baseline.get("rbac_sha256") == old.get("rbac_sha256")
            and baseline.get("runtime_sha256") == old.get("runtime_sha256"),
            "new dispatch baseline is not cross-bound to immutable historical proof")
    return baseline


def validate_github_evidence(api, run_id, source_sha, control_sha, today, governance=None, dispatch_inputs=None):
    """api is an injected read-only GET function, allowing deterministic synthetic tests."""
    repo = "dfcy-team/dfcy"
    run = api(f"repos/{repo}/actions/runs/{run_id}")
    require(run.get("repository", {}).get("full_name") == repo and run.get("path") == ".github/workflows/developer-a-production-release.yml" and run.get("event") == "workflow_dispatch"
            and run.get("head_branch") == "main" and run.get("head_sha") == control_sha and run.get("run_attempt") == 1
            and run.get("status") in ("in_progress", "completed")
            and (run.get("status") == "in_progress" or run.get("conclusion") == "success"), "official control run identity invalid")
    require(dispatch_inputs is not None and dispatch_inputs.get("release_sha") == source_sha
            and dispatch_inputs.get("expected_control_sha") == control_sha
            and dispatch_inputs.get("expected_baseline_sha") == EXPECTED_DISPATCH_BASELINE_SHA
            and dispatch_inputs.get("action") == "deploy" and dispatch_inputs.get("transport") == "ssh",
            "official deploy inputs do not bind current controller and R2")
    unique = api(f"repos/{repo}/actions/workflows/developer-a-production-release.yml/runs?head_sha={control_sha}&event=workflow_dispatch")
    runs = [r for r in unique.get("workflow_runs", []) if str(r.get("id")) == str(run_id)]
    require(unique.get("total_count") == 1 and len(runs) == 1 and runs[0].get("run_attempt") == 1,
            "official controller dispatch is absent, duplicated, or rerun")
    main = api(f"repos/{repo}/commits/main")
    require(main.get("sha") == control_sha and [p.get("sha") for p in main.get("parents", [])] == [CONTROL_BASE], "current main lacks exact sole control-base parent")
    if governance:
        associated = api(f"repos/{repo}/commits/{control_sha}/pulls")
        require(len(associated) == 1, "current controller must map to exactly one merged pull request")
        cp = api(f"repos/{repo}/pulls/{associated[0].get('number')}")
        require(cp.get('head',{}).get('repo',{}).get('full_name') == cp.get('base',{}).get('repo',{}).get('full_name') == repo,
                'control PR repository identity invalid')
        require(cp.get("state") == "closed" and cp.get("merged") is True and cp.get("draft") is False
                and cp.get("merge_commit_sha") == control_sha
                and cp.get("base", {}).get("ref") == "main", "control PR is not the exact normally merged PR")
        control_pr = cp["number"]
        files = api(f"repos/{repo}/pulls/{control_pr}/files?per_page=100")
        expected_files = {".github/workflows/developer-a-production-release.yml",
                          "saas-collab-system/deploy/production-control/ci/verify_v583_cumulative_source.py",
                          "saas-collab-system/deploy/production-control/ci/v583-cumulative-source-identity.json"}
        require({x.get("filename") for x in files} == expected_files and len(files) == 3,
                "control PR diff is not exactly the three authorized files")
        head = cp.get("head", {}).get("sha")
        checks = api(f"repos/{repo}/commits/{head}/check-runs?per_page=100")
        rows = checks.get("check_runs", [])
        require(checks.get("total_count") == 10 and len(rows) == 10
                and {(c.get("name"), c.get("app", {}).get("id")) for c in rows} == {(n, 15368) for n in EXPECTED_CONTEXTS}
                and all(c.get("status") == "completed" and c.get("conclusion") == "success" and c.get("head_sha") == head for c in rows),
                "control PR must have exactly one successful authorized check per required context")
    pr = api(f"repos/{repo}/pulls/{SOURCE_PR}")
    require(pr.get('head',{}).get('repo',{}).get('full_name') == pr.get('base',{}).get('repo',{}).get('full_name') == repo,
            'source PR repository identity invalid')
    require(pr.get("state") == "open" and pr.get("draft") is True and pr.get("head", {}).get("sha") == source_sha
            and pr.get("head", {}).get("ref") == SOURCE_BRANCH and pr.get("base", {}).get("ref") == "main",
            "source PR 668 draft identity invalid")
    require(today >= "2026-11-28", "deployment predates immutable source registration")
    for workflow, expected_id in SOURCE_RUNS.items():
        matches = api(f"repos/{repo}/actions/workflows/{workflow}/runs?head_sha={source_sha}&event=workflow_dispatch")
        rows = [r for r in matches.get("workflow_runs", []) if r.get("id") == expected_id]
        require(matches.get("total_count") == 1 and len(rows) == 1, f"{workflow} run missing or duplicated")
        r = rows[0]
        require(r.get("repository", {}).get("full_name") == repo and r.get("path") == ".github/workflows/" + workflow
                and r.get("event") == "workflow_dispatch" and r.get("head_sha") == source_sha and r.get("head_branch") == SOURCE_BRANCH and r.get("run_attempt") == 1
                and r.get("status") == "completed" and r.get("conclusion") == "success", f"{workflow} run identity invalid")
        jobs = api(f"repos/{repo}/actions/runs/{expected_id}/attempts/1/jobs?per_page=100")
        require(jobs.get("total_count") == 5 and len(jobs.get("jobs", [])) == 5
                and {j.get("name") for j in jobs["jobs"]} == EXPECTED_JOBS[workflow]
                and all(j.get("run_id") == expected_id and j.get("head_sha") == source_sha and j.get("run_attempt") == 1
                        and j.get("status") == "completed" and j.get("conclusion") == "success" for j in jobs["jobs"]),
                f"{workflow} exact five jobs not all successful")
    return True


def validate_governance(receipt, control_sha):
    require(receipt.get("schema_version") == 1 and receipt.get("status") == "CAPTURED_AUTHORIZED_READ_NOT_FINAL_MERGE_APPROVAL"
            and receipt.get("issuer") == "independent_authorized_readonly" and receipt.get("captured_at")
            and isinstance(receipt.get("api_response_sha256"), dict) and set(receipt["api_response_sha256"]) == {"protection", "ruleset_listing", "ruleset_details", "effective_rules"}
            and all(len(x) == 64 for x in receipt["api_response_sha256"].values())
            and receipt["api_response_sha256"] == EXPECTED_GOVERNANCE_API_HASHES
            and receipt.get("control_base_sha") == CONTROL_BASE and receipt.get("repository") == "dfcy-team/dfcy"
            and receipt.get("branch") == "main" and receipt.get("mutations") == 0,
            "pinned independent precommit governance snapshot absent/unsealed")
    require(receipt.get("strict_required_checks") is True and receipt.get("admins_enforced") is True
            and receipt.get("linear_history") is True and receipt.get("effective_bypass_actors") == [],
            "precommit branch protection/admin/linear/bypass policy invalid")
    protection = receipt.get("protection", {})
    checks = protection.get("required_status_checks", {}).get("checks", [])
    contexts = protection.get("required_status_checks", {}).get("contexts", [])
    require(receipt.get("control_base_sha") == CONTROL_BASE and set(contexts) == EXPECTED_CONTEXTS and len(contexts) == 10
            and protection.get("required_status_checks", {}).get("strict") is True
            and {(x.get("context"), x.get("app_id")) for x in checks} == {(x, 15368) for x in EXPECTED_CONTEXTS}
            and protection.get("enforce_admins", {}).get("enabled") is True
            and protection.get("required_linear_history", {}).get("enabled") is True
            and protection.get("allow_force_pushes", {}).get("enabled") is False
            and protection.get("allow_deletions", {}).get("enabled") is False
            and protection.get("required_pull_request_reviews", {}).get("dismiss_stale_reviews") is True
            and protection.get("required_pull_request_reviews", {}).get("required_approving_review_count") == 0
            and receipt.get("rulesets") == [] and receipt.get("effective_rules") == [],
            "control PR identity or exact ten required contexts missing")
    return True


def github_api(token):
    def get(path):
        request = urllib.request.Request("https://api.github.com/" + path,
            headers={"Authorization": "Bearer " + token, "Accept": "application/vnd.github+json",
                     "X-GitHub-Api-Version": "2022-11-28"})
        with urllib.request.urlopen(request, timeout=20) as response:
            require(response.status == 200, "GitHub read API returned non-200")
            return json.loads(response.read())
    return get


def today_beijing():
    return datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8))).date().isoformat()


def validate_dispatch_age(pre, run_created_at):
    """Fresh at server dispatch time; a long quality/build job does not expire it."""
    def parsed(value):
        stamp = datetime.datetime.fromisoformat(value.replace('Z', '+00:00'))
        require(stamp.tzinfo is not None, 'preflight timestamps require timezone')
        return stamp
    started, completed, dispatched = (parsed(x) for x in (
        pre.get('started_at', ''), pre.get('completed_at', ''), run_created_at))
    require(started <= completed <= dispatched and 0 <= (dispatched-completed).total_seconds() < 600,
            'actual preflight was not completed within 600 seconds before unique dispatch')
    require(dispatched.astimezone(datetime.timezone(datetime.timedelta(hours=8))).date().isoformat()
            == pre.get('planned_deployment_date'), 'preflight and actual dispatch Beijing day differ')
    return True


def validate_dispatch_contract(identity, pre, control_sha, run_id, attempt, expected_preflight_sha, now=None, dispatch_inputs=None):
    day = (now or today_beijing())
    require(identity.get("policy", {}).get("source_registered_date") == "2026-11-28" and day >= "2026-11-28",
            "source registration date invalid")
    require(pre.get("status") == "READY" and pre.get("planned_deployment_date") == day
            and pre.get("source_sha") == APP and pre.get("control_sha") == control_sha
            and pre.get("dispatch_nonce") and sha(json.dumps(pre, sort_keys=True, separators=(",", ":")).encode()) == expected_preflight_sha
            and str(run_id).isdigit() and int(attempt) == 1,
            "fresh preflight does not bind today's source/controller and unique dispatch attempt")
    dispatch_baseline = validate_dispatch_projections(identity)
    require(pre.get("baseline_sha256") == EXPECTED_DISPATCH_BASELINE_SHA
            and pre.get("backup_sha256") == "7e649785f9a956635e03efec92db8ddaf13d0441254ab4531715708578b92c5c"
            and pre.get("checkpoint_sha256") == HISTORICAL_CHECKPOINT_SHA
            and pre.get("archive_sha256") == "ce73a19816a677b646b453472b08b9cef84a02163ca336830834005114df09b5"
            and pre.get("roles") == 14 and pre.get("space_preflight_passed") is True
            and len(pre.get("runtime_readback_sha256", "")) == 64,
            "fresh preflight does not bind actual baseline/backup/archive/runtime/space evidence")
    require(pre.get("redis_image") and "@sha256:" in pre["redis_image"]
            and len(pre["redis_image"].rsplit("@sha256:", 1)[-1]) == 64,
            "preflight does not pin the approved immutable Redis image")
    require(pre['redis_image'] == 'redis@sha256:6ab0b6e7381779332f97b8ca76193e45b0756f38d4c0dcda72dbb3c32061ab99'
            and pre.get('runtime_readback_sha256') == pre.get('runtime_sha256'),
            'Redis or runtime-readback alias differs from actual approved parent')
    require(pre.get('read_only') is True and pre.get('database_writes') == 0 and pre.get('external_calls') == 0
            and pre.get('database_sha256') == dispatch_baseline.get('database_sha256')
            and pre.get('runtime_sha256') == dispatch_baseline.get('runtime_sha256')
            and pre.get('rbac_sha256') == dispatch_baseline.get('rbac_sha256')
            and all(len(pre.get(k, '')) == 64 for k in ('database_sha256', 'runtime_sha256', 'rbac_sha256', 'fresh_snapshot_sha256'))
            and pre.get('tables') == 439 and pre.get('nodes') == 558
            and pre.get('protected_business_tables') == 436 and pre.get('protected_business_rows') == 3590091,
            'fresh preflight aggregate readback differs from the approved actual parent')
    require(pre.get('memory_available_bytes',0) >= 1664*1024*1024
            and pre.get('root_free_bytes',0) >= 30*2**30
            and len(pre.get('resource_receipt_sha256','')) == 64,
            'actual dispatch-boundary VM capacity evidence missing or insufficient')
    require(dispatch_inputs is not None and dispatch_inputs.get("redis_image") == pre.get("redis_image")
            and dispatch_inputs.get("expected_baseline_sha") == EXPECTED_DISPATCH_BASELINE_SHA,
            "dispatch Redis image differs from approved preflight")
    require(identity.get("status") == "READY", "actual production evidence is not READY")
    return True


def validate_current_invocation(run_id, control_sha, preflight_sha, inputs, env):
    require(str(run_id) == env.get("GITHUB_RUN_ID") and control_sha == env.get("GITHUB_SHA")
            and env.get("GITHUB_RUN_ATTEMPT") == "1", "current GitHub run/controller/attempt context mismatch")
    require(inputs.get("action") == "deploy" and inputs.get("transport") == "ssh"
            and inputs.get("release_sha") == APP and inputs.get("expected_control_sha") == control_sha
            and inputs.get("expected_baseline_sha") == EXPECTED_DISPATCH_BASELINE_SHA
            and inputs.get("v583_preflight_sha256") == preflight_sha,
            "current dispatch inputs do not bind the V583 release/preflight")
    return True


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def git(*args):
    return subprocess.check_output(["git", *args], stderr=subprocess.PIPE).decode().strip()


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def blob(rev, path):
    return subprocess.check_output(["git", "cat-file", "blob", f"{rev}:{path}"], stderr=subprocess.PIPE)


def blob_hashes(rev, paths):
    refs = list(dict.fromkeys(f"{rev}:{p}" for p in paths))
    raw = subprocess.check_output(["git", "cat-file", "--batch"], input=("\n".join(refs) + "\n").encode(), stderr=subprocess.PIPE)
    result, pos = {}, 0
    for ref in refs:
        end = raw.index(b"\n", pos)
        header = raw[pos:end].split()
        require(len(header) == 3 and header[1] == b"blob", "missing expected blob " + ref)
        size = int(header[2]); start = end + 1; stop = start + size
        require(raw[stop:stop + 1] == b"\n", "truncated blob batch")
        result[ref.split(":", 1)[1]] = sha(raw[start:stop]); pos = stop + 1
    return result


def migration_digest(rev, paths):
    refs = list(dict.fromkeys(f"{rev}:{p}" for p in paths))
    raw = subprocess.check_output(["git", "cat-file", "--batch"], input=("\n".join(refs) + "\n").encode(), stderr=subprocess.PIPE)
    digest = hashlib.sha256(); pos = 0
    for ref in refs:
        end = raw.index(b"\n", pos); header = raw[pos:end].split(); size = int(header[2])
        start = end + 1; stop = start + size
        relative = ref.split("saas-collab-system/backend/", 1)[1]
        digest.update(relative.encode()); digest.update(raw[start:stop]); pos = stop + 1
    return digest.hexdigest()


def rendered_menu(revision):
    root = "saas-collab-system/frontend/src/"
    text = blob(revision, root + "router/menu.js").decode()
    for relative, path in [("../utils/apiAccessAdmin.js", "utils/apiAccessAdmin.js"), ("./menuRegistry.js", "router/menuRegistry.js")]:
        require(text.count("'" + relative + "'") == 1, "reviewed menu import changed")
        uri = "data:text/javascript;base64," + base64.b64encode(blob(revision, root + path)).decode()
        text = text.replace("'" + relative + "'", json.dumps(uri))
    uri = "data:text/javascript;base64," + base64.b64encode(text.encode()).decode()
    js = "const m=await import(" + json.dumps(uri) + ");const v=a=>a.map(x=>({label:x.label??null,title:x.title??null,path:x.path??null,icon:x.icon??null,children:Array.isArray(x.children)?v(x.children):[]}));process.stdout.write(JSON.stringify(v(m.menuItems)))"
    return json.loads(subprocess.check_output(["node", "--input-type=module"], input=js.encode(), timeout=30))


def menu_shape(value):
    return sorted((x["label"], x["title"], x["path"], x["icon"], menu_shape(x["children"])) for x in value)


def menu_orders(value, parent="root", out=None):
    out = {} if out is None else out
    out[parent] = [x["path"] or x["label"] for x in value]
    for item in value:
        key = item["path"] or item["label"]
        if item["children"]:
            menu_orders(item["children"], key, out)
    return out


def validate_menu_delta(parent, current):
    before, after = menu_orders(parent), menu_orders(current)
    require(set(before) == set(after), "menu parent layout changed")
    changed = [key for key in before if before[key] != after[key]]
    require(len(changed) == 1, "registered menu order changed outside the exact authorized move")
    key = changed[0]; old, new = before[key], after[key]
    target = "/inventory/cost-ledger"
    require(target in old and target in new and old.index(target) + 2 == new.index(target)
            and [x for x in old if x != target] == [x for x in new if x != target]
            and new[new.index(target) - 1] == "/inventory/warehouse-details"
            and old[old.index(target) + 1] == "/inventory/workbench",
            "menu order delta is not the authorized inventory cost ledger move")


def main():
    identity = json.loads(IDENTITY.read_text(encoding="utf-8"))
    source = identity
    require(source["source_sha"] == APP and source["parent_sha"] == PARENT, "V583 source identity constants mismatch")
    require(git("rev-parse", APP) == APP and git("rev-parse", f"{APP}^{{tree}}") == source["tree"], "exact frozen source/tree unavailable or mismatched")
    intermediate = "ab7b21cfa5aedd4ff72176c4e1c28766240693b0"
    prior = "94fbdce77841911fbf6c83707593e53881c6924b"
    require(git("rev-parse", f"{APP}^") == prior and git("rev-parse", f"{prior}^") == intermediate
            and git("rev-parse", f"{intermediate}^") == PARENT, "R3 source parent topology mismatch")
    expected_commits = [intermediate, prior, APP]
    actual_commits = git("rev-list", "--first-parent", "--reverse", f"{PARENT}..{APP}").splitlines()
    require(actual_commits == expected_commits and source["commits"] == expected_commits and source["commit_count"] == 3,
            "R3 source must be the exact ordered three-commit chain")
    require(git("rev-parse", "HEAD") == APP, "HEAD must be the exact frozen V583 source")
    paths = source["files"]
    require(len(paths) == 125, "frozen source path inventory count mismatch")
    changed = git("diff", "--name-only", "--no-renames", PARENT, APP).splitlines()
    require(len(changed) == 125 and set(changed) == set(paths), "Git diff path set differs from frozen 125-path identity")
    preserved = source["menu_layout_preserved_files"]
    source_hashes = blob_hashes(APP, {**paths, **preserved})
    require(all(source_hashes[p] == digest for p, digest in paths.items()), "production source bytes differ from full hash map")
    inventory = source["runtime_inventory"]
    require(inventory["source_sha"] == APP and inventory["source_tree_sha"] == source["tree"] and inventory["production_files"] == 1676, "runtime inventory identity/count mismatch")
    backend_paths = inventory["files"]
    backend_hashes = blob_hashes(APP, backend_paths)
    require(len(backend_paths) == 1676 and all(backend_hashes[p] == digest for p, digest in backend_paths.items()), "full backend production inventory differs")
    archive = source["archive"]
    require(archive["source_sha"] == APP and archive["tree"] == source["tree"] and archive["archive"] == "candidate-source583-r3-fixtures-lf.tar.gz" and archive["sha256"] == "ce73a19816a677b646b453472b08b9cef84a02163ca336830834005114df09b5" and archive["bytes"] == 27846614 and archive["git_lf_archive"] is True and archive["rehearsal_or_deploy_executed"] is False, "frozen R3 LF archive binding mismatch")
    require(identity["menu_router_layout_preserved"] is True, "menu/router/layout preservation receipt missing")
    require(len(preserved) == 2 and all(source_hashes[p] == digest for p, digest in preserved.items()), "menu/layout preservation identity mismatch")
    parent_preserved = blob_hashes(PARENT, preserved)
    require(parent_preserved == preserved, "R3 must preserve the exact parent router/layout bytes")
    parent_menu, source_menu = rendered_menu(PARENT), rendered_menu(APP)
    require(menu_shape(parent_menu) == menu_shape(source_menu), "registered menu identity changed beyond ordering")
    validate_menu_delta(parent_menu, source_menu)
    migrations = git("ls-tree", "-r", "--name-only", APP, "saas-collab-system/backend").splitlines()
    migrations = sorted(p for p in migrations if "/migrations/" in p and p.endswith(".py"))
    require(len(migrations) == source["migration_files"] == 571, "V583 migration inventory must contain exactly 571 files")
    actual = sorted(source["new_migration_paths"])
    require(actual == sorted([
        "saas-collab-system/backend/apps/finance/migrations/0021_scheduled_summary_snapshots.py",
        "saas-collab-system/backend/apps/influencers/migrations/0054_outreach_pause_source.py",
    ]) and identity["migration_paths"] == actual, "V583 exact new migration paths mismatch")
    old = git("ls-tree", "-r", "--name-only", PARENT, "saas-collab-system/backend").splitlines()
    old = sorted(p for p in old if "/migrations/" in p and p.endswith(".py"))
    require(len(old) == 569 and sorted(set(migrations) - set(old)) == actual, "migration path delta must be exactly the two reviewed files")
    require(blob_hashes(PARENT, old) == blob_hashes(APP, old) and source["historical_migrations_byte_identical"] is True, "historical migration bytes changed")
    migration_paths = [p for p in migrations if p.count("/") == 5]
    old_migration_paths = [p for p in old if p.count("/") == 5]
    require(len(migration_paths) == 571 and len(old_migration_paths) == 569
            and migration_digest(APP, migration_paths) == identity["migration_sha256"]
            and migration_digest(PARENT, old_migration_paths) == identity["parent_migration_sha256"],
            "build-algorithm full and parent migration aggregate digest mismatch")
    notes = json.loads(blob(APP, "saas-collab-system/frontend/src/data/releaseNotes.json"))
    parent_notes = json.loads(blob(PARENT, "saas-collab-system/frontend/src/data/releaseNotes.json"))
    require(notes[1:] == parent_notes, "V583 release notes must prepend one note to exact parent history")
    require(source["scope"]["application_versions"] == [int(x.rsplit(".", 1)[1]) for x in identity["included_versions"]], "cumulative application version set mismatch")
    require(notes[0].get("version") == "2.44.583" and notes[0].get("date") == identity["release_date"], "V583 release note identity mismatch")
    require(identity.get("status") in ("SOURCE_ONLY_PENDING_REAL_PROOFS", "READY"), "production proof state is not recognized")
    for key in ("baseline", "backup", "rehearsal", "source_ci"):
        require(identity.get(key, {}).get("status") in ("PENDING", "READY"), f"actual {key} proof state invalid")
    if identity.get("status")=="READY":
        validate_actual_proofs(identity,identity["proofs"])
        validate_dispatch_projections(identity)
    print("V583 exact source gate PASS")


if __name__ == "__main__":
    try:
        if "--verify-github" in sys.argv:
            import argparse
            parser = argparse.ArgumentParser()
            parser.add_argument("--verify-github", action="store_true")
            parser.add_argument("--run-id", required=True)
            parser.add_argument("--control-sha", required=True)
            parser.add_argument("--preflight-sha", required=True)
            args = parser.parse_args()
            token = __import__("os").environ.get("GH_API_TOKEN") or __import__("os").environ.get("GITHUB_TOKEN")
            require(bool(token), "GitHub read token missing")
            identity = json.loads(IDENTITY.read_text(encoding="utf-8"))
            gov = identity.get("control_governance", {})
            preflight = json.loads(__import__("os").environ["V583_PREFLIGHT_RECEIPT_JSON"])
            event = json.loads(Path(__import__("os").environ["GITHUB_EVENT_PATH"]).read_text(encoding="utf-8"))
            event_inputs = event.get("inputs", {})
            validate_current_invocation(args.run_id, args.control_sha, args.preflight_sha, event_inputs, __import__("os").environ)
            validate_governance(gov, args.control_sha)
            api = github_api(token)
            validate_github_evidence(api, args.run_id, APP, args.control_sha, today_beijing(), gov, event_inputs)
            validate_dispatch_age(preflight, api(f'repos/dfcy-team/dfcy/actions/runs/{args.run_id}')['created_at'])
            validate_actual_proofs(identity, identity.get("proofs", {}))
            validate_dispatch_contract(identity, preflight, args.control_sha, args.run_id,
                __import__("os").environ.get("GITHUB_RUN_ATTEMPT", "0"), args.preflight_sha,
                dispatch_inputs=event_inputs)
            print("V583 live GitHub and freshness contract PASS")
        elif "--freshness-only" in sys.argv:
            import argparse
            parser = argparse.ArgumentParser()
            parser.add_argument("--freshness-only", action="store_true")
            parser.add_argument("--control-sha", required=True)
            parser.add_argument("--run-id", required=True)
            parser.add_argument("--preflight-sha", required=True)
            args = parser.parse_args()
            identity = json.loads(IDENTITY.read_text(encoding="utf-8"))
            preflight = json.loads(__import__("os").environ["V583_PREFLIGHT_RECEIPT_JSON"])
            event_inputs = json.loads(Path(__import__("os").environ["GITHUB_EVENT_PATH"]).read_text()).get("inputs", {})
            validate_current_invocation(args.run_id, args.control_sha, args.preflight_sha, event_inputs, __import__("os").environ)
            validate_dispatch_contract(identity, preflight, args.control_sha, args.run_id,
                __import__("os").environ.get("GITHUB_RUN_ATTEMPT", "0"), args.preflight_sha,
                dispatch_inputs=event_inputs)
            print("V583 fresh preflight date/source/controller/run/attempt PASS")
        else:
            main()
    except Exception as exc:
        print(f"V583 source gate FAIL: {exc}", file=sys.stderr)
        raise SystemExit(1)

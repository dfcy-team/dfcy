"""Exact-source allowlist contract for the isolated historical build path."""
import os
from hashlib import sha256
from pathlib import Path
import subprocess
import sys

import pytest

from scripts.production_build_only import (
    V330_SOURCE_MIGRATION_SHA, V330_SOURCE_SHA, V330_SOURCE_TREE, V315_BASELINE_MIGRATION_SHA,
    GITHUB_ACTIONS_APP_ID, HISTORICAL_MIGRATION_SHA, HISTORICAL_TARGETS, MIGRATION_SHA,
    expected_testcases, make_manifest, verify_github_release_evidence, verify_junit,
    validate_historical_source, validate_v330_source, validate_v330_controller, migration_digest,
)


@pytest.mark.parametrize("release_sha,tree_sha", HISTORICAL_TARGETS.items())
def test_allows_only_registered_release_and_exact_tree(release_sha, tree_sha):
    assert validate_historical_source(
        release_sha, tree_sha, HISTORICAL_MIGRATION_SHA
    )["tree_sha"] == tree_sha


@pytest.mark.parametrize("release_sha,tree_sha,migration_sha", [
    ("1" * 40, "2" * 40, HISTORICAL_MIGRATION_SHA),
    (next(iter(HISTORICAL_TARGETS)), "2" * 40, HISTORICAL_MIGRATION_SHA),
    (next(iter(HISTORICAL_TARGETS)), HISTORICAL_TARGETS[next(iter(HISTORICAL_TARGETS))], "3" * 64),
])
def test_rejects_unregistered_sha_wrong_tree_or_wrong_migration(release_sha, tree_sha, migration_sha):
    with pytest.raises(ValueError, match="Unapproved historical source"):
        validate_historical_source(release_sha, tree_sha, migration_sha)


def test_v384_manifest_requires_exact_cloud_pair():
    source = "6ec185c9f6805f87737e8695c5799ae197fb24f0"
    migration = "c0647e94edbdb112acf840fb46376a595f8305233b6f9d099ecd6885279586c0"
    def build(sha, digest):
        return make_manifest("dfcy-team/dfcy", sha, "sha256:" + "a" * 64, "sha256:" + "b" * 64,
                             "redis@sha256:6ab0b6e7381779332f97b8ca76193e45b0756f38d4c0dcda72dbb3c32061ab99",
                             digest)
    assert build(source, migration)["migration_sha256"] == migration
    for sha, digest in [("1" * 40, migration), (source, MIGRATION_SHA), (source, "0" * 64)]:
        with pytest.raises(ValueError, match="Unapproved"):
            build(sha, digest)


def test_historical_manifest_requires_exact_registered_sha_and_migration():
    sha = next(iter(HISTORICAL_TARGETS))
    manifest = make_manifest("dfcy-team/dfcy", sha, "sha256:" + "a" * 64,
                             "sha256:" + "b" * 64,
                             "redis@sha256:6ab0b6e7381779332f97b8ca76193e45b0756f38d4c0dcda72dbb3c32061ab99",
                             HISTORICAL_MIGRATION_SHA)
    assert manifest["migration_sha256"] == HISTORICAL_MIGRATION_SHA
    with pytest.raises(ValueError):
        make_manifest("dfcy-team/dfcy", "1" * 40, "sha256:" + "a" * 64,
                      "sha256:" + "b" * 64,
                      "redis@sha256:6ab0b6e7381779332f97b8ca76193e45b0756f38d4c0dcda72dbb3c32061ab99",
                      HISTORICAL_MIGRATION_SHA)


def test_v330_source_requires_exact_sha_tree_and_source_migration():
    assert validate_v330_source(
        V330_SOURCE_SHA, V330_SOURCE_TREE, V330_SOURCE_MIGRATION_SHA
    )["migration_sha256"] == V330_SOURCE_MIGRATION_SHA
    for sha, tree, migration in [
        ("1" * 40, V330_SOURCE_TREE, V330_SOURCE_MIGRATION_SHA),
        (V330_SOURCE_SHA, "2" * 40, V330_SOURCE_MIGRATION_SHA),
        (V330_SOURCE_SHA, V330_SOURCE_TREE, "3" * 64),
    ]:
        with pytest.raises(ValueError, match="Unapproved V330 source"):
            validate_v330_source(sha, tree, migration)


def test_v330_manifest_requires_registered_source_migration():
    manifest = make_manifest(
        "dfcy-team/dfcy", V330_SOURCE_SHA, "sha256:" + "a" * 64,
        "sha256:" + "b" * 64,
        "redis@sha256:6ab0b6e7381779332f97b8ca76193e45b0756f38d4c0dcda72dbb3c32061ab99",
        V330_SOURCE_MIGRATION_SHA,
    )
    assert manifest["git_sha"] == V330_SOURCE_SHA
    assert manifest["migration_sha256"] == V330_SOURCE_MIGRATION_SHA
    with pytest.raises(ValueError):
        make_manifest(
            "dfcy-team/dfcy", "1" * 40, "sha256:" + "a" * 64,
            "sha256:" + "b" * 64,
            "redis@sha256:6ab0b6e7381779332f97b8ca76193e45b0756f38d4c0dcda72dbb3c32061ab99",
            V330_SOURCE_MIGRATION_SHA,
        )


def test_v384_insert_manifest_exact_pair():
    sha = "d8c28d8cfed9a97f372b5b91074d3b22461110bb"
    migration = "c0647e94edbdb112acf840fb46376a595f8305233b6f9d099ecd6885279586c0"
    def create(source, fingerprint):
        return make_manifest("dfcy-team/dfcy", source, "sha256:" + "a" * 64,
                             "sha256:" + "b" * 64,
                             "redis@sha256:6ab0b6e7381779332f97b8ca76193e45b0756f38d4c0dcda72dbb3c32061ab99",
                             fingerprint)
    manifest = create(sha, migration)
    assert (manifest["release_sha"], manifest["migration_sha256"]) == (sha, migration)
    for source, fingerprint in [(sha, MIGRATION_SHA), (sha, "0" * 64), ("1" * 40, migration)]:
        with pytest.raises(ValueError, match="migration baseline"):
            create(source, fingerprint)


def test_v330_controller_approval_requires_external_exact_sha():
    with pytest.raises(ValueError, match="Unapproved V330 build controller"):
        validate_v330_controller("a" * 40, None)
    assert validate_v330_controller("b" * 40, "b" * 40) == "b" * 40
    with pytest.raises(ValueError, match="Unapproved V330 build controller"):
        validate_v330_controller("c" * 40, "b" * 40)


def test_old_v317_batch_actions_have_no_workflow_or_dispatch_entry():
    root = Path(__file__).resolve().parents[3]
    workflow = (root / ".github/workflows/developer-a-production-release.yml").read_text(encoding="utf-8")
    dispatch = (root / "saas-collab-system/deploy/production-control/bin/developer-a-ci-dispatch").read_text(encoding="utf-8")
    allowed = workflow.split("case \"$action\" in", 1)[1].split(";;", 1)[0]
    choices = workflow.split("options:", 1)[1].split("transport:", 1)[0]
    assert "batch317-320" not in allowed and "batch317-320" not in choices
    assert "preflight-batch317-320)" not in dispatch


def test_junit_gate_requires_same_complete_collected_nodeid_set(tmp_path):
    expected = tmp_path / "suite.nodeids"
    expected.write_text("tests/example_test.py::test_one\ntests/example_test.py::TestGroup::test_two\n")
    assert expected_testcases(expected) == {
        ("tests.example_test", "test_one"),
        ("tests.example_test.TestGroup", "test_two"),
    }
    import xml.etree.ElementTree as ET
    root = ET.Element("testsuites")
    suite = ET.SubElement(root, "testsuite")
    ET.SubElement(suite, "testcase", classname="tests.example_test", name="test_one")
    ET.SubElement(suite, "testcase", classname="tests.example_test.TestGroup", name="test_two")
    report = tmp_path / "suite.xml"
    ET.ElementTree(root).write(report)
    assert verify_junit(report, expected, "fixture") == 2
    ET.SubElement(suite, "testcase", classname="tests.example_test", name="unexpected")
    ET.ElementTree(root).write(report)
    with pytest.raises(ValueError):
        verify_junit(report, expected, "fixture")
    suite.remove(suite.findall("testcase")[-1])
    suite.findall("testcase")[0].append(ET.Element("skipped"))
    ET.ElementTree(root).write(report)
    with pytest.raises(ValueError):
        verify_junit(report, expected, "fixture")


def branch_evidence():
    branch = {
        "name": "main", "protected": True,
        "protection": {"required_status_checks": {
            "checks": [{"app_id": GITHUB_ACTIONS_APP_ID, "context": "Build / tests"}],
            "contexts": ["Build / tests"],
        }},
    }
    checks = {"total_count": 1, "check_runs": [{
        "id": 10, "name": "Build / tests", "app": {"id": GITHUB_ACTIONS_APP_ID},
        "head_sha": "a" * 40, "status": "completed", "conclusion": "success",
    }]}
    return branch, checks


def test_github_validation_accepts_actual_branch_and_check_runs_payloads():
    branch, checks = branch_evidence()
    result = verify_github_release_evidence(branch, checks, "a" * 40)
    assert result == {"protected": True, "required_checks": 1, "release_sha": "a" * 40}


@pytest.mark.parametrize("mutate", [
    lambda b, c: b.update(protected=False),
    lambda b, c: b["protection"].update(required_status_checks=None),
    lambda b, c: b["protection"]["required_status_checks"]["checks"][0].update(app_id=1),
    lambda b, c: c["check_runs"][0]["app"].update(id=1),
    lambda b, c: c["check_runs"][0].update(head_sha="b" * 40),
    lambda b, c: c["check_runs"][0].update(status="in_progress"),
    lambda b, c: c["check_runs"][0].update(conclusion="failure"),
    lambda b, c: c.update(total_count=2),
    lambda b, c: (c["check_runs"].append({**c["check_runs"][0], "id": 11, "conclusion": "failure"}), c.update(total_count=2)),
])
def test_github_validation_rejects_invalid_protection_or_required_check_state(mutate):
    branch, checks = branch_evidence()
    mutate(branch, checks)
    with pytest.raises(ValueError):
        verify_github_release_evidence(branch, checks, "a" * 40)


def test_controller_helper_imports_from_repo_root_and_fingerprints_business_tree():
    repo_root = Path(__file__).resolve().parents[3]
    controller_backend = repo_root / "saas-collab-system" / "backend"
    env = os.environ.copy()
    env["PYTHONPATH"] = str(controller_backend)
    completed = subprocess.run(
        [sys.executable, "-c", (
            "from pathlib import Path; from scripts.production_build_only import migration_digest; "
            "print(migration_digest(Path('saas-collab-system/backend')))"
        )], cwd=repo_root, env=env, check=True, capture_output=True, text=True,
    )
    current_digest = migration_digest(controller_backend)
    assert completed.stdout.strip() == current_digest
    historical_digest = sha256()
    for path in sorted(controller_backend.glob("apps/*/migrations/*.py")):
        relative = path.relative_to(controller_backend).as_posix()
        if relative in {
            # VM 370 alignment migrations postdate this frozen archive.
            "apps/commerce/migrations/0008_order_source_details.py",
            "apps/commerce/migrations/0010_merge_local_order_fields_vm_v289.py",
            "apps/commerce/migrations/0011_salesorder_internal_sync_batch_and_more.py",
            "apps/commerce/migrations/0012_refundreturnitem_source_details.py",
            "apps/finance/migrations/0006_warehouse_fee_registration.py",
            "apps/finance/migrations/0007_warehouse_fee_permissions.py",
            "apps/finance/migrations/0008_warehouse_bill_uploads.py",
            "apps/finance/migrations/0009_businesssyncidentity_businesssyncsource_and_more.py",
            "apps/finance/migrations/0010_warehouse_fee_pending_warehouse.py",
            "apps/finance/migrations/0011_platform_wallet.py",
            "apps/finance/migrations/0012_financial_summary_batch.py",
            "apps/finance/migrations/0013_financesummaryinput.py",
            "apps/finance/migrations/0014_financesummarycalculation.py",
            "apps/integrations/migrations/0052_warehouse_api_attempt.py",
            "apps/integrations/migrations/0053_lazadaapisnapshot.py",
            "apps/integrations/migrations/0054_merge_lazada_warehouse.py",
            "apps/integrations/migrations/0055_lazadaadvertisingdailyspend.py",
            "apps/integrations/migrations/0056_merge_lazada_ads_warehouse.py",
            "apps/integrations/migrations/0058_merge_local_increment_vm370.py",
            "apps/integrations/migrations/0059_shopee_advertising_order_index.py",
            "apps/integrations/migrations/0060_gmv_max_audit_lookup_index.py",
            # The fee and warehouse dependency chain postdates this archive.
            "apps/finance/migrations/0015_warehouse_bill_format_rule.py",
            "apps/finance/migrations/0016_generic_bill_format_rules.py",
            "apps/finance/migrations/0017_archive_bill_format_rules.py",
            "apps/finance/migrations/0018_alter_warehousebillformatrule_is_active.py",
            "apps/finance/migrations/0019_financesummaryautomationcheck.py",
            "apps/finance/migrations/0020_summary_checkpoint_covering.py",
            "apps/finance/migrations/0021_scheduled_summary_snapshots.py",
            "apps/finance/migrations/0031_warehouse_booking_reference.py",
            "apps/finance/migrations/0033_bill_revision.py",
            "apps/finance/migrations/0034_actual_bill_plan.py",
            "apps/finance/migrations/0035_actual_temu_policy.py",
            "apps/integrations/migrations/0059_developer_warehouse_account.py",
            "apps/integrations/migrations/0060_best_ecapi_platform.py",
            "apps/integrations/migrations/0061_best_platform_master.py",
            "apps/integrations/migrations/0062_merge_warehouse_gmv_branches.py",
            "apps/integrations/migrations/0063_spu_certificate.py",
            "apps/integrations/migrations/0063_video_notification_outbox.py",
            "apps/integrations/migrations/0064_merge_video_spu.py",
            "apps/masterdata/migrations/0023_platform_connector_fields.py",
            "apps/masterdata/migrations/0024_backfill_platform_connectors.py",
            "apps/masterdata/migrations/0025_inventory_observation_settings.py",
            "apps/masterdata/migrations/0026_inventory_abc.py",
            "apps/masterdata/migrations/0027_inventory_abc_composite.py",
            "apps/masterdata/migrations/0028_alter_inventoryabcentry_evidence.py",
            "apps/sales_management/migrations/0008_order_warehouse_lookup.py",
            "apps/sales_management/migrations/0009_order_warehouse_schedule.py",
            "apps/sales_management/migrations/0010_aftersales_warehouse_return_no.py",
            "apps/sales_management/migrations/0011_operating_order_deleted_status.py",
            "apps/sales_management/migrations/0012_warehouse_outbound_line.py",
            "apps/sales_management/migrations/0013_expand_outbound_identity.py",
            "apps/sales_management/migrations/0014_fill_outbound_identity_preserving_rows.py",
            "apps/sales_management/migrations/0015_enforce_outbound_identity.py",
            "apps/sales_management/migrations/0016_warehouse_lookup_requested_index_cloud.py",
            "apps/tenants/migrations/0003_payment_approval.py",
            "apps/tenants/migrations/0004_alter_tenant_payment_approval_required_and_more.py",
            "apps/listings/migrations/0006_platformproductdetail_platform_image_source.py",
            "apps/masterdata/migrations/0019_daily_exchange_rate_snapshot.py",
            "apps/masterdata/migrations/0022_merge_local_fx_vm370.py",
            "apps/sales_management/migrations/0006_registration_and_aftersales.py",
            "apps/sales_management/migrations/0007_registration_and_aftersales_permissions.py",
            "apps/sales_management/migrations/0023_gcash_brand_scope.py",
            "apps/sales_reviews/migrations/__init__.py",
            "apps/sales_reviews/migrations/0001_initial.py",
            "apps/sales_reviews/migrations/0002_reviewpolicy_reviewtranslation_reviewcase_and_more.py",
            "apps/sales_reviews/migrations/0003_review_first_seen.py",
            "apps/sales_reviews/migrations/0004_case_escalation.py",
            "apps/sales_reviews/migrations/0005_review_videos.py",
            "apps/sales_reviews/migrations/0006_minute_schedule.py",
            "apps/sales_reviews/migrations/0007_review_aftersales.py",
            "apps/sales_reviews/migrations/0008_corrected_topics.py",
            "apps/sales_reviews/migrations/0009_defaults.py",
            "apps/sales_reviews/migrations/0010_after_required.py",
            "apps/sales_reviews/migrations/0011_review_mapping.py",
            "apps/sales_reviews/migrations/0012_confirmed_removal.py",
            "apps/sales_reviews/migrations/0013_reply_restricted.py",
            "apps/sales_reviews/migrations/0014_delivery_controls.py",
            "apps/integrations/migrations/0054_daily_ads_shared_raw.py",
            "apps/permissions/migrations/0054_role_permissions_customized.py",
            "apps/listings/migrations/0005_platformproductdetail_platform_image_url.py",
            "apps/reports/migrations/0013_export_storage_metadata.py",
            "apps/products/migrations/0028_legacy_import_spu_group.py",
            "apps/supply_chain/migrations/0031_settlementrevision_payee_allocations_payeeaccount.py",
            "apps/supply_chain/migrations/0032_payment_records.py",
            "apps/supply_chain/migrations/0033_payment_applications.py",
            "apps/supply_chain/migrations/0034_payment_vouchers.py",
            "apps/supply_chain/migrations/0035_payment_reversal_snapshot.py",
            "apps/supply_chain/migrations/0036_domestic_carrier_fields.py",
            "apps/supply_chain/migrations/0037_payment_purpose.py",
            "apps/supply_chain/migrations/0038_payment_item_profiles.py",
            "apps/supply_chain/migrations/0039_fee_item_breakdown.py",
            "apps/supply_chain/migrations/0040_inbound_payment_owner.py",
            "apps/supply_chain/migrations/0041_payment_terms_adjustments.py",
            "apps/supply_chain/migrations/0042_freightcompany_payment_reminder_days_and_more.py",
            "apps/supply_chain/migrations/0043_payment_terms_kind_idempotency.py",
            "apps/supply_chain/migrations/0044_batch_freight_terms_snapshot.py",
            "apps/supply_chain/migrations/0045_domestic_terms_snapshot.py",
            "apps/supply_chain/migrations/0046_payment_terms_ranges.py",
            "apps/supply_chain/migrations/0047_purchase_contracts.py",
            "apps/supply_chain/migrations/0048_purchase_contract_signatures.py",
            "apps/supply_chain/migrations/0049_payment_requests.py",
            "apps/supply_chain/migrations/0050_payment_item_tax_rate.py",
            "apps/supply_chain/migrations/0051_contract_payable_tax.py",
            "apps/supply_chain/migrations/0052_contract_tax_cost_treatment.py",
            "apps/integrations/migrations/0055_product_mapping_history.py",
            "apps/products/migrations/0029_productskualias_identity_correction_source.py",
            # V358 developer-center migrations postdate this frozen archive.
            "apps/integrations/migrations/0056_developer_apps.py",
            "apps/integrations/migrations/0057_developer_requested_expiry.py",
            "apps/permissions/migrations/0055_register_developer_app_permissions.py",
            # TK video migrations postdate the archived release fingerprint.
            "apps/influencers/migrations/0041_video_nullable_metrics_and_receipts.py",
            "apps/influencers/migrations/0042_video_reported_ctor.py",
            "apps/influencers/migrations/0043_video_native_click_ratio.py",
            "apps/influencers/migrations/0044_influencer_archive_soft_delete.py",
            "apps/influencers/migrations/0044_outreachtask_dispatch_requirements.py",
            "apps/influencers/migrations/0045_influencer_shopee_platform.py",
            "apps/influencers/migrations/0046_affiliate_awaiting_payment.py",
            "apps/influencers/migrations/0047_influencer_username_alias.py",
            "apps/influencers/migrations/0048_requirement_feedback.py",
            "apps/influencers/migrations/0049_requirement_images.py",
            "apps/influencers/migrations/0050_outreach_paused_choice.py",
            "apps/influencers/migrations/0051_tiktok_product_performance.py",
            "apps/influencers/migrations/0052_outreach_pause_source.py",
            "apps/influencers/migrations/0053_tiktok_video_evidence_oss.py",
            "apps/influencers/migrations/0054_requirement_progress.py",
            "apps/influencers/migrations/0055_requirement_evaluation.py",
            "apps/influencers/migrations/0056_requirement_dispatch.py",
            "apps/influencers/migrations/0057_requirement_image_position.py",
            "apps/influencers/migrations/0058_requirement_documents.py",
            "apps/influencers/migrations/0059_requirement_assignee.py",
            "apps/influencers/migrations/0061_outreach_cycle_snapshot.py",
            "apps/influencers/migrations/0062_outreach_cycle_sent_evidence.py",
            "apps/influencers/migrations/0063_system_requirement_source.py",
            "apps/influencers/migrations/0064_requirement_workflow.py",
            "apps/influencers/migrations/0065_creator_product_style.py",
            "apps/influencers/migrations/0066_outreach_draft.py",
            "apps/influencers/migrations/0067_outreach_delivery.py",
            "apps/influencers/migrations/0068_outreach_crm.py",
            "apps/influencers/migrations/0069_archive_gmv_snapshot.py",
            "apps/integrations/migrations/0065_influencer_collection_receipts.py",
            "apps/supply_chain/migrations/0053_fee_item_query_projection.py",
            "apps/supply_chain/migrations/0054_contract_history.py",
            "apps/supply_chain/migrations/0055_contract_signature_versions.py",
            "apps/masterdata/migrations/0021_seed_russia.py",
            "apps/supply_chain/migrations/0056_supply_payment_batches.py",
            # Freight container records postdate this frozen archive.
            "apps/supply_chain/migrations/0057_freightchannel_container_records.py",
            "apps/permissions/migrations/0055_payment_flow_manage_permission.py",
            "apps/permissions/migrations/0056_merge_20261103_0536.py",
            "apps/workflows/migrations/0004_approval_designated_reviewer.py",
            "apps/workflows/migrations/0005_paymentapprovalflow.py",
            "apps/workflows/migrations/0006_paymentapprovalflow_department_keys_and_more.py",
            "apps/masterdata/migrations/0019_suppliermaster_payment_reminder_days_and_more.py",
            "apps/masterdata/migrations/0020_supplier_default_tax_rate.py",
        }:
            continue
        historical_digest.update(relative.encode())
        historical_digest.update(path.read_bytes().replace(b"\r\n", b"\n"))
    assert historical_digest.hexdigest() == HISTORICAL_MIGRATION_SHA
    assert current_digest != HISTORICAL_MIGRATION_SHA
    assert current_digest == MIGRATION_SHA
    release_sha, tree_sha = next(iter(HISTORICAL_TARGETS.items()))
    with pytest.raises(ValueError, match="Unapproved historical source"):
        validate_historical_source(release_sha, tree_sha, current_digest)

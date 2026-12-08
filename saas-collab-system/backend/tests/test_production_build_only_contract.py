"""Offline fail-closed contract tests; no registry or database connection."""
from pathlib import Path
from hashlib import sha256
import xml.etree.ElementTree as ET

import pytest

from scripts.production_build_only import (
    BASELINE_SHA, MIGRATION_SHA, REDIS_IMAGE, REPOSITORY,
    make_manifest, migration_digest, verify_reports, verify_sales_reports,
    verify_sync_workspace_report,
)


def valid_args():
    return [REPOSITORY, BASELINE_SHA, "sha256:" + "a" * 64,
            "sha256:" + "b" * 64, REDIS_IMAGE, MIGRATION_SHA]


def write_suites(directory, counts=(9, 132, 6), skip=False):
    for name, count in zip(("lock-scope", "related-regression", "preflight-rejection"), counts):
        root = ET.Element("testsuites")
        suite = ET.SubElement(root, "testsuite", tests=str(count))
        for index in range(count):
            case = ET.SubElement(suite, "testcase", name=f"synthetic-{index}")
            if skip and index == 0:
                ET.SubElement(case, "skipped")
        ET.ElementTree(root).write(directory / f"{name}.xml")


def write_sales_evidence(directory, count=85, skip=False, **index_overrides):
    root = ET.Element("testsuites")
    suite = ET.SubElement(root, "testsuite", tests=str(count))
    for number in range(count):
        case = ET.SubElement(suite, "testcase", name=f"sales-{number}")
        if skip and number == 0:
            ET.SubElement(case, "skipped")
    ET.ElementTree(root).write(directory / "sales-regression.xml")
    index = {
        "status": "pass", "migration": "commerce.0006_salesorder_currency_catalog_idx",
        "index": "idx_sales_order_currency", "columns": ["tenant_id", "currency"],
        "forward_and_reverse_checked": True, "rows_unchanged": True,
        "production_database_used": False, "fresh_migration_chain_validated": False,
        "schema_mode": "synthetic current-model schema",
    }
    index.update(index_overrides)
    (directory / "index-migration.json").write_text(__import__("json").dumps(index), encoding="utf-8")


def test_production_manifest_keeps_existing_contract():
    manifest = make_manifest(*valid_args())
    assert manifest["schema_version"] == 1
    assert manifest["git_sha"] == BASELINE_SHA
    assert manifest["release_sha"] == manifest["git_sha"]
    assert manifest["backend_image"].endswith("@sha256:" + "a" * 64)
    assert manifest["compose_sha256"] == "owner-controlled-on-target"


@pytest.mark.parametrize("index,bad", [
    (0, "another/repository"), (1, "main"), (1, "A" * 40),
    (2, "sha256:short"), (3, "latest"), (4, "redis:latest"), (5, "c" * 64),
    (5, "6cea988b041da684449c38b590f30e9252bfd72d10dea7caae027a30f5bd2ea8"),
])
def test_manifest_rejects_unapproved_or_movable_inputs(index, bad):
    args = valid_args()
    args[index] = bad
    with pytest.raises(ValueError):
        make_manifest(*args)


def test_archive_migrations_cannot_reuse_registered_release():
    archived_migration_sha = "21eadb03414e1baa9fc71a9e5f56126e2a885bac790c476334deb9b36b1f9838"
    root = Path(__file__).resolve().parents[1]
    unregistered_migrations = {
        # V657-V675 forward files are outside this immutable historical archive.
        'apps/discounts/migrations/0001_initial.py',
        'apps/discounts/migrations/0002_item_discount_item_spu.py',
        'apps/discounts/migrations/0003_item_promotion_status.py',
        'apps/discounts/migrations/0004_activity_items_available.py',
        'apps/discounts/migrations/__init__.py',
        'apps/inventory_notifications/migrations/0006_reminder_recipient_mode.py',
        'apps/permissions/migrations/0059_v675_inventory_discounts_definitions.py',
        'apps/products/migrations/0038_productspuassignment.py',

        # V555 forward VM index node also postdates this historical archive.
        "apps/commerce/migrations/0014_v555_sales_query_indexes_vm.py",
        # V543-V546 new migration files postdate this frozen archive.
        "apps/finance/migrations/0018_alter_warehousebillformatrule_is_active.py",
        "apps/finance/migrations/0019_financesummaryautomationcheck.py",
        "apps/finance/migrations/0020_summary_checkpoint_covering.py",
        "apps/issue_tracking/migrations/0001_initial.py",
        "apps/issue_tracking/migrations/0002_configurationaudit.py",
        "apps/issue_tracking/migrations/0003_menurule_scope.py",
        "apps/issue_tracking/migrations/__init__.py",

        "apps/sales_management/migrations/0013_warehouse_lookup_requested_index.py",
        "apps/influencers/migrations/0052_tiktok_product_performance_vm.py",
        "apps/influencers/migrations/0053_tiktok_video_evidence_oss.py",
        "apps/supply_chain/migrations/0086_payment_voucher_content_oss.py",
        "apps/integrations/migrations/0071_feishu_native_approval.py",
        "apps/integrations/migrations/0072_finance_handoff.py",
        "apps/integrations/migrations/0073_automatic_refresh_commit_recovery.py",
        "apps/supply_chain/migrations/0081_domestic_expense_groups.py",
        "apps/supply_chain/migrations/0082_domestic_expense_payments.py",
        "apps/supply_chain/migrations/0083_wms_document_links.py",
        "apps/supply_chain/migrations/0084_payment_fx_snapshots.py",
        "apps/supply_chain/migrations/0085_receipt_difference_decisions.py",
        "apps/workflows/migrations/0007_paymentapprovalflow_finance_handler.py",

        # Local increments and alignment-only merge nodes are not archived releases.
        "apps/alerts/migrations/0008_inventory_warning_snapshot.py",
        "apps/masterdata/migrations/0025_inventory_observation_settings.py",
        "apps/masterdata/migrations/0026_inventory_abc.py",
        "apps/products/migrations/0032_productsku_first_sale_date.py",
        "apps/sales_management/migrations/0011_operating_order_deleted_status.py",
        "apps/supply_chain/migrations/0079_replenishment_sku_policies.py",
        "apps/supply_chain/migrations/0080_optional_fee_revision_reason.py",
        "apps/integrations/migrations/0061_creator_video_capability_choices.py",
        "apps/integrations/migrations/0062_developer_platform_scope.py",
        "apps/integrations/migrations/0063_developer_endpoint_rollback_default.py",
        "apps/influencers/migrations/0046_affiliate_awaiting_payment.py",
        "apps/integrations/migrations/0064_native_collection_receipts.py",
        'apps/integrations/migrations/0066_warehouse_order_lookup_jobs_vm.py',
        'apps/supply_chain/migrations/0074_inbound_cancelled_status.py',
        'apps/supply_chain/migrations/0075_manual_partial_inbounds.py',
        'apps/supply_chain/migrations/0076_shipment_payable_tax.py',
        'apps/supply_chain/migrations/0077_supplier_deposit_ledger.py',
        'apps/supply_chain/migrations/0078_freight_channel_load_type.py',
        "apps/finance/migrations/0015_warehouse_bill_format_rule.py",
        "apps/flash_sales/migrations/__init__.py",
            "apps/flash_sales/migrations/0001_initial.py",
        "apps/flash_sales/migrations/0002_permissions.py",
        "apps/flash_sales/migrations/0003_dispatch_watermark.py",
        "apps/flash_sales/migrations/0004_slot_reservation_history.py",
        "apps/flash_sales/migrations/0005_plan_deleted_at.py",
        "apps/integrations/migrations/0059_developer_warehouse_account.py",
        "apps/integrations/migrations/0060_best_ecapi_platform.py",
        "apps/integrations/migrations/0061_best_platform_master.py",
        "apps/integrations/migrations/0062_merge_warehouse_gmv_branches.py",
        "apps/integrations/migrations/0065_merge_warehouse_native_collection.py",
        "apps/masterdata/migrations/0023_platform_connector_fields.py",
        "apps/masterdata/migrations/0024_backfill_platform_connectors.py",
        "apps/sales_management/migrations/0008_order_warehouse_lookup.py",
        "apps/sales_management/migrations/0009_order_warehouse_schedule.py",
        "apps/sales_management/migrations/0010_aftersales_warehouse_return_no.py",
        "apps/supply_chain/migrations/0072_payee_account_deleted.py",
        "apps/supply_chain/migrations/0060_shipment_inbound_counted_at.py",
        "apps/supply_chain/migrations/0060_paymentplanrecord.py",
        "apps/supply_chain/migrations/0061_paymentclassification.py",
        "apps/supply_chain/migrations/0061_payment_request_attachments.py",
        "apps/supply_chain/migrations/0062_payableclassificationrecord.py",
        "apps/supply_chain/migrations/0063_paymentcurrencyconfirmation.py",
        "apps/supply_chain/migrations/0064_paymentrequest_currency.py",
        "apps/supply_chain/migrations/0065_payment_plan_request_links.py",
        "apps/supply_chain/migrations/0066_merge_payment_plans_attachments.py",
        "apps/supply_chain/migrations/0062_inbound_notification.py",
        "apps/supply_chain/migrations/0067_merge_payment_plans_inbound_notification.py",
        "apps/supply_chain/migrations/0063_inbound_extra_received_skus.py",
        "apps/supply_chain/migrations/0064_inbound_extra_unit_price.py",
        "apps/supply_chain/migrations/0068_merge_inbound_extra_and_payment_plans.py",
        "apps/supply_chain/migrations/0071_fee_revision_cost_exchange.py",
        "apps/commerce/migrations/0011_salesorder_internal_sync_batch_and_more.py",
        "apps/commerce/migrations/0012_refundreturnitem_source_details.py",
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
        "apps/listings/migrations/0006_platformproductdetail_platform_image_source.py",
        "apps/listings/migrations/0005_platformproductdetail_platform_image_url.py",
        "apps/masterdata/migrations/0019_daily_exchange_rate_snapshot.py",
        "apps/masterdata/migrations/0022_merge_local_fx_vm370.py",
        "apps/commerce/migrations/0008_order_source_details.py",
        "apps/commerce/migrations/0010_merge_local_order_fields_vm_v289.py",
        "apps/finance/migrations/0006_warehouse_fee_registration.py",
        "apps/finance/migrations/0007_warehouse_fee_permissions.py",
        "apps/finance/migrations/0008_warehouse_bill_uploads.py",
        "apps/sales_management/migrations/0006_registration_and_aftersales.py",
        "apps/sales_management/migrations/0007_registration_and_aftersales_permissions.py",
        "apps/sales_management/migrations/0002_operating_permissions.py",
        "apps/sales_management/migrations/0003_operatingorder_campaign_operatingorder_demand_end_and_more.py",
        "apps/sales_management/migrations/0004_supply_summary_permission.py",
        "apps/commerce/migrations/0006_salesorder_delivered_at_utc.py",
        "apps/commerce/migrations/0009_merge_tiktok_delivery_main.py",
        "apps/influencers/migrations/0027_tiktok_creator_profile_snapshot.py",
        "apps/influencers/migrations/0028_tiktok_dataset_staging.py",
        "apps/influencers/migrations/0030_merge_platform_accounts_and_tiktok_staging.py",
        "apps/influencers/migrations/0038_tiktok_video_unknown_type.py",
        "apps/influencers/migrations/0039_affiliate_payment_unknown.py",
        "apps/influencers/migrations/0040_merge_tiktok_api_main.py",
        "apps/integrations/migrations/0036_tiktokadsadvertisermapping_tiktokadsdailyspend_and_more.py",
        "apps/integrations/migrations/0042_merge_tiktok_pilot_20261007.py",
        "apps/integrations/migrations/0043_internal_api_tiktok_token_store.py",
        "apps/integrations/migrations/0044_syncjob_affiliate_order.py",
        "apps/integrations/migrations/0045_adsoauthsession.py",
        "apps/integrations/migrations/0046_syncjob_ads_mapping.py",
        "apps/integrations/migrations/0046_syncjob_ads_mapping_compatible.py",
        "apps/integrations/migrations/0047_merge_tiktok_main_integration.py",
        "apps/integrations/migrations/0048_alter_syncjob_resource_type.py",
        # Later releases add migrations outside this historical build-only baseline.
        # It must not alter the archived hash or make its manifest reusable.
        "apps/integrations/migrations/0049_feishubusinessreminder_and_more.py",
        "apps/integrations/migrations/0050_tiktok_shop_binding.py",
        "apps/integrations/migrations/0051_ads_authorization_cleanup.py",
        "apps/integrations/migrations/0052_alter_historysyncsegment_status.py",
        "apps/integrations/migrations/0053_syncrawenvelope_external_payload.py",
        "apps/integrations/migrations/0054_daily_ads_shared_raw.py",
        "apps/tenants/migrations/0002_department_leader_and_more.py",
        "apps/integrations/migrations/0045_feishu_binding_session.py",
        "apps/integrations/migrations/0046_history_task_controls_detail_state.py",
        "apps/permissions/migrations/0052_history_task_recovery_description.py",
        "apps/permissions/migrations/0053_register_sales_realtime_board_menu.py",
        "apps/permissions/migrations/0054_role_permissions_customized.py",
        "apps/finance/migrations/0005_finance_query_indexes.py",
        "apps/influencers/migrations/0028_influencer_platform_account.py",
        "apps/influencers/migrations/0029_primary_identity_indexes.py",
        "apps/influencers/migrations/0031_influence_archive_associations.py",
        "apps/influencers/migrations/0032_profile_reference_plain_text.py",
        "apps/influencers/migrations/0033_affiliate_estimated_commission_base.py",
        "apps/influencers/migrations/0034_affiliate_settlement_status.py",
        "apps/influencers/migrations/0035_seed_bd_exchange_rates.py",
        "apps/influencers/migrations/0036_affiliate_actual_ads_commission.py",
        "apps/influencers/migrations/0037_bd_exchange_rates_direct_save.py",
        "apps/influencers/migrations/0038_affiliate_business_identity.py",
        "apps/influencers/migrations/0039_sample_business_numbers.py",
        "apps/alerts/migrations/0003_inventory_alert_followup.py",
        "apps/alerts/migrations/0004_inventorydecisionassessment.py",
        "apps/alerts/migrations/0005_inventorydecisionrow_inventorydecisionview_and_more.py",
        "apps/alerts/migrations/0006_inventorydecisionassessment_membership_id_and_more.py",
        "apps/alerts/migrations/0007_remove_inventorydecisionrow_idx_inventory_row_state_and_more.py",
        "apps/commerce/migrations/0007_inventorysnapshot_provided_quantity_fields.py",
        "apps/commerce/migrations/0008_inventorysnapshot_latest_cover_idx.py",
        "apps/masterdata/migrations/0015_suppliermaster_city_suppliermaster_factory_address_and_more.py",
        "apps/masterdata/migrations/0016_supplier_payment_terms.py",
        "apps/masterdata/migrations/0017_warehouse_business_metadata.py",
        "apps/masterdata/migrations/0018_archive_code_rule.py",
        "apps/reports/migrations/0010_reportanalysisjob.py",
        "apps/reports/migrations/0011_reportaggregateblock.py",
        "apps/reports/migrations/0012_worker_active.py",
        "apps/reports/migrations/0013_export_storage_metadata.py",
        "apps/products/migrations/0028_legacy_import_spu_group.py",
        "apps/supply_chain/migrations/0031_settlementrevision_payee_allocations_payeeaccount.py",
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
        "apps/integrations/migrations/0059_shopee_advertising_order_index.py",
        "apps/integrations/migrations/0060_gmv_max_audit_lookup_index.py",
        "apps/products/migrations/0030_productsku_product_type.py",
        "apps/permissions/migrations/0055_register_developer_app_permissions.py",
        # TK video migrations postdate the archived release fingerprint.
        "apps/influencers/migrations/0041_video_nullable_metrics_and_receipts.py",
        "apps/influencers/migrations/0042_video_reported_ctor.py",
        "apps/influencers/migrations/0043_video_native_click_ratio.py",
        "apps/influencers/migrations/0050_requirement_feedback.py",
        "apps/influencers/migrations/0051_requirement_images.py",
        "apps/influencers/migrations/0047_outreach_paused_choice.py",
        "apps/influencers/migrations/0048_influencer_username_alias.py",
        "apps/influencers/migrations/0049_outreachtask_dispatch_requirements.py",
        "apps/masterdata/migrations/0027_inventory_abc_composite.py",
        "apps/sales_management/migrations/0012_warehouse_outbound_line.py",
        "apps/tenants/migrations/0003_payment_approval.py",
        "apps/commerce/migrations/0013_salesorder_cancellation_pending.py",
        "apps/finance/migrations/0016_generic_bill_format_rules.py",
        "apps/finance/migrations/0017_archive_bill_format_rules.py",
        "apps/flash_sales/migrations/0006_notification_disabled.py",
        "apps/supply_chain/migrations/0053_fee_item_query_projection.py",
        "apps/supply_chain/migrations/0054_contract_history.py",
        "apps/supply_chain/migrations/0055_contract_signature_versions.py",
        "apps/masterdata/migrations/0021_seed_russia.py",
        "apps/supply_chain/migrations/0056_supply_payment_batches.py",
        # Freight container records postdate this frozen archive.
        "apps/supply_chain/migrations/0057_freightchannel_container_records.py",
        "apps/supply_chain/migrations/0058_shipment_discount_adjustment.py",
            "apps/supply_chain/migrations/0059_fee_revision_quantity_method.py",
            "apps/products/migrations/0031_empty_bundle_skus_to_standard.py",
            "apps/influencers/migrations/0044_influencer_archive_soft_delete.py",
            "apps/influencers/migrations/0045_influencer_shopee_platform.py",
        "apps/permissions/migrations/0055_payment_flow_manage_permission.py",
        "apps/permissions/migrations/0056_merge_20261103_0536.py",
        "apps/workflows/migrations/0004_approval_designated_reviewer.py",
        "apps/workflows/migrations/0005_paymentapprovalflow.py",
        "apps/workflows/migrations/0006_paymentapprovalflow_department_keys_and_more.py",
        "apps/masterdata/migrations/0019_suppliermaster_payment_reminder_days_and_more.py",
        "apps/masterdata/migrations/0020_supplier_default_tax_rate.py",
        "apps/sales_management/migrations/0001_initial.py",
        "apps/sales_management/migrations/0005_salesninesnapshot.py",
        "apps/supply_chain/migrations/0001_initial.py",
        "apps/supply_chain/migrations/0002_register_permissions.py",
        "apps/supply_chain/migrations/0003_purchaseline_is_active_supplierproductprice_and_more.py",
        "apps/supply_chain/migrations/0004_procurement_menu.py",
        "apps/supply_chain/migrations/0005_boxinfoattachment_is_active_shipmentline_is_active_and_more.py",
        "apps/supply_chain/migrations/0006_supplier_shipments_menu.py",
        "apps/supply_chain/migrations/0007_inbound_receipt_fields.py",
        "apps/supply_chain/migrations/0008_internal_stock_receipts.py",
        "apps/supply_chain/migrations/0009_logistics_menu.py",
        "apps/supply_chain/migrations/0010_dispatchbatch_status_and_more.py",
        "apps/supply_chain/migrations/0011_operatingallocation_operating_line_and_more.py",
        "apps/supply_chain/migrations/0012_costversion_costentry_costadjustment_feerecord_and_more.py",
        "apps/supply_chain/migrations/0013_costs_menu.py",
        "apps/supply_chain/migrations/0014_alter_costentry_clearance_fee_and_more.py",
        "apps/supply_chain/migrations/0015_notificationthrottle_and_more.py",
        "apps/supply_chain/migrations/0016_notifications_permissions.py",
        "apps/supply_chain/migrations/0017_alter_notificationoutbox_blocked_reason.py",
        "apps/supply_chain/migrations/0018_dispatchbatch_carrier_quote_snapshots.py",
        "apps/supply_chain/migrations/0019_supplier_shipment_delivery_modes.py",
        "apps/supply_chain/migrations/0020_archive_navigation.py",
        "apps/supply_chain/migrations/0021_document_number_rules.py",
        "apps/supply_chain/migrations/0022_number_rules_menu.py",
        "apps/supply_chain/migrations/0023_freight_channels_planned_warehouses.py",
        "apps/supply_chain/migrations/0024_warehouse_archive_menu.py",
        "apps/supply_chain/migrations/0025_dispatchbatch_expected_warehouse_date_and_more.py",
        "apps/supply_chain/migrations/0026_dispatch_line_allocations.py",
        "apps/supply_chain/migrations/0027_paymentvoucher.py",
        "apps/supply_chain/migrations/0028_dashboard_menu.py",
        "apps/supply_chain/migrations/0029_replenishment_strategy.py",
        "apps/supply_chain/migrations/0030_replenishmentcalculationjob_and_more.py",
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
        "apps/integrations/migrations/0059_shopee_advertising_order_index.py",
        "apps/integrations/migrations/0060_gmv_max_audit_lookup_index.py",
        "apps/products/migrations/0030_productsku_product_type.py",
        "apps/permissions/migrations/0055_register_developer_app_permissions.py",
        # TK video migrations postdate the archived release fingerprint.
        "apps/influencers/migrations/0041_video_nullable_metrics_and_receipts.py",
        "apps/influencers/migrations/0042_video_reported_ctor.py",
        "apps/influencers/migrations/0043_video_native_click_ratio.py",
        "apps/influencers/migrations/0050_requirement_feedback.py",
        "apps/influencers/migrations/0051_requirement_images.py",
        "apps/supply_chain/migrations/0053_fee_item_query_projection.py",
        "apps/supply_chain/migrations/0054_contract_history.py",
        "apps/supply_chain/migrations/0055_contract_signature_versions.py",
        "apps/masterdata/migrations/0021_seed_russia.py",
        "apps/supply_chain/migrations/0056_supply_payment_batches.py",
        # Freight container records postdate this frozen archive.
        "apps/supply_chain/migrations/0057_freightchannel_container_records.py",
        "apps/supply_chain/migrations/0058_shipment_discount_adjustment.py",
            "apps/supply_chain/migrations/0059_fee_revision_quantity_method.py",
            "apps/products/migrations/0031_empty_bundle_skus_to_standard.py",
            "apps/influencers/migrations/0044_influencer_archive_soft_delete.py",
            "apps/influencers/migrations/0045_influencer_shopee_platform.py",
        "apps/permissions/migrations/0055_payment_flow_manage_permission.py",
        "apps/permissions/migrations/0056_merge_20261103_0536.py",
        "apps/workflows/migrations/0004_approval_designated_reviewer.py",
        "apps/workflows/migrations/0005_paymentapprovalflow.py",
        "apps/workflows/migrations/0006_paymentapprovalflow_department_keys_and_more.py",
        "apps/masterdata/migrations/0019_suppliermaster_payment_reminder_days_and_more.py",
        "apps/masterdata/migrations/0020_supplier_default_tax_rate.py",
        "apps/supply_chain/migrations/__init__.py",
        "apps/demo_sync/migrations/__init__.py",
        "apps/demo_sync/migrations/0001_initial.py",
        "apps/demo_sync/migrations/0002_register_permissions.py",
        "apps/demo_sync/migrations/0003_importedsnapshotreceipt.py",
        "apps/demo_sync/migrations/0004_snapshotbatch_heartbeat_at.py",
        # Registered V547–V554 forward migrations postdate this frozen archive.
        'apps/integrations/migrations/0074_v551_webhook_order_identity_vm.py',
        'apps/products/migrations/0033_monthly_product_cost_v4.py',
        'apps/products/migrations/0034_monthly_product_cost_version.py',
        'apps/products/migrations/0035_monthly_cost_amounts_nullable.py',
        'apps/products/migrations/0036_monthly_cost_unknown_closing_amount.py',
        'apps/products/migrations/0037_monthly_cost_adjustments_and_reconciliation.py',
        'apps/supply_chain/migrations/0087_arrival_unreceived_reminder_days.py',
        # Forward pause provenance and snapshot metadata postdate the frozen archive.
        'apps/influencers/migrations/0054_outreach_pause_source.py',
        'apps/finance/migrations/0021_scheduled_summary_snapshots.py',
        # V586/V590 forward nodes are not part of the frozen historical archive.
        'apps/supply_chain/migrations/0088_dispatch_cancel_preserve_logistics.py',
        'apps/supply_chain/migrations/0089_inbound_todo_recipients.py',
        'apps/supply_chain/migrations/0090_supplier_deposit_vouchers.py',

        # V608–V629 forward nodes are excluded from this frozen historical archive.
        'apps/commerce/migrations/0020_warehouse_document_observations.py',
        'apps/commerce/migrations/0021_warehousecatalogueitem.py',
        'apps/integrations/migrations/0073_hualei_wms_platform.py',
        'apps/integrations/migrations/0074_merge_hualei_aftersales.py',
        'apps/integrations/migrations/0075_align_live_readonly_resources.py',
        'apps/integrations/migrations/0076_hualei_document_resources.py',
        'apps/integrations/migrations/0077_alter_syncjob_resource_type.py',
        # V630-V656 forward nodes postdate this immutable historical archive.
        'apps/inventory_notifications/migrations/__init__.py',
        'apps/commerce/migrations/0022_order_state_search_indexes_vm.py',
        'apps/commerce/migrations/0023_order_package_presence_index_vm.py',
        'apps/commerce/migrations/0024_platformstockbatch_platformregionalstock_and_more.py',
        'apps/commerce/migrations/0025_platformstockbatch_is_published_and_more.py',
        'apps/commerce/migrations/0026_platformstockcatalogitem.py',
        'apps/commerce/migrations/0027_published_inventory_batches_vm.py',
        'apps/influencers/migrations/0054_requirement_progress.py',
        'apps/influencers/migrations/0055_requirement_evaluation.py',
        'apps/influencers/migrations/0056_requirement_dispatch.py',
        'apps/influencers/migrations/0057_merge_requirement_and_outreach_pause.py',
        'apps/influencers/migrations/0058_outreach_cycle_snapshot.py',
        'apps/influencers/migrations/0059_outreach_cycle_sent_evidence.py',
        'apps/integrations/migrations/0078_aftersales_event_provenance_vm.py',
        'apps/integrations/migrations/0079_wb_ozon_platform_choices.py',
        'apps/inventory_notifications/migrations/0001_initial.py',
        'apps/inventory_notifications/migrations/0002_register_settings_permissions.py',
        'apps/inventory_notifications/migrations/0003_delivery_first_attempt_at.py',
        'apps/inventory_notifications/migrations/0004_delivery_provider_target_digest.py',
        'apps/inventory_notifications/migrations/0005_reportspucase.py',
        'apps/masterdata/migrations/0028_warehousemaster_owner_store_and_more.py',
        'apps/masterdata/migrations/0029_platformwarehouselocation_provider_location_type.py',
        'apps/permissions/migrations/0058_inventory_followup_lot_definitions_vm.py',
        'apps/reports/migrations/0014_tiktokcommissiondaysnapshot.py',
        'apps/reports/migrations/0015_tiktokadvertisingdaysnapshot.py',
        'apps/reports/migrations/0016_tiktokweeklycapturerun.py',
        'apps/reports/migrations/0017_tiktokadvertisingreporttotals.py',
        'apps/sales_management/migrations/0014_inventory_followup_vm.py',
        'apps/sales_management/migrations/0015_inventory_lot_evidence_vm.py',
        # Forward GMV constraint is absent from this historical archive.
        'apps/integrations/migrations/0080_syncjob_gmv_subject_vm.py',
        'apps/permissions/migrations/0057_inventory_age_turnover_menu.py',
        'apps/supply_chain/migrations/0091_historical_shipment_tax_revision.py',
    }
    assert all((root / name).is_file() for name in unregistered_migrations)
    registered_digest = sha256()
    for path in sorted(root.glob("apps/*/migrations/*.py")):
        name = path.relative_to(root).as_posix()
        if name not in unregistered_migrations:
            registered_digest.update(name.encode())
            contents = path.read_bytes().replace(b"\r\n", b"\n")
            if name == "apps/development/migrations/0002_product_sales_summary_view.py":
                # Preserve the archived bytes while allowing only the reviewed
                # transaction metadata fix, never a view SQL or state change.
                reviewed_metadata = (
                    b"class Migration(migrations.Migration):\n"
                    b"    # MySQL cannot execute view DDL inside RunPython's default transaction.\n"
                    b"    atomic = False\n"
                )
                assert contents.count(reviewed_metadata) == 1
                contents = contents.replace(
                    reviewed_metadata, b"class Migration(migrations.Migration):\n", 1
                )
            registered_digest.update(contents)
    assert registered_digest.hexdigest() == archived_migration_sha
    current_digest = migration_digest(root)
    assert current_digest != archived_migration_sha
    args = valid_args()
    args[-1] = current_digest
    with pytest.raises(ValueError, match="Unapproved"):
        make_manifest(*args)


@pytest.mark.parametrize("line_endings", [(b"\n", b"\n"), (b"\r\n", b"\r\n"), (b"\r\n", b"\n")])
def test_migration_digest_is_checkout_line_ending_independent(tmp_path, line_endings):
    sources = {
        "apps/alpha/migrations/0001_initial.py": b"# alpha\noperations = []\n",
        "apps/zeta/migrations/0001_initial.py": b"# zeta\noperations = []\n",
    }
    expected = sha256()
    for (name, source), ending in zip(sources.items(), line_endings):
        path = tmp_path / name
        path.parent.mkdir(parents=True)
        path.write_bytes(source.replace(b"\n", ending))
        expected.update(name.encode())
        expected.update(source)
    assert migration_digest(tmp_path) == expected.hexdigest()


@pytest.mark.parametrize("change", ["source", "path", "additional_migration"])
def test_migration_digest_still_detects_source_and_migration_set_changes(tmp_path, change):
    path = tmp_path / "apps/alpha/migrations/0001_initial.py"
    path.parent.mkdir(parents=True)
    path.write_bytes(b"# alpha\noperations = []\n")
    original = migration_digest(tmp_path)
    if change == "source":
        path.write_bytes(b"# alpha\noperations = ['changed']\n")
    elif change == "path":
        path.rename(path.with_name("0002_initial.py"))
    else:
        path.with_name("0002_next.py").write_bytes(b"operations = []\n")
    assert migration_digest(tmp_path) != original


def test_migration_digest_rejects_missing_source(tmp_path):
    with pytest.raises(ValueError, match="Missing migration source"):
        migration_digest(tmp_path)


def test_advertising_migration_registration_matches_source():
    import json
    from hashlib import sha256

    root = Path(__file__).resolve().parents[1]
    registration = json.loads((root.parent / "docs/06_release/shopee_ads_migration_registration_20261010.json").read_text())
    assert registration["migration_sha256"] == MIGRATION_SHA
    assert [row["name"].split(".")[1][:4] for row in registration["migrations"]] == ["0042", "0043", "0044"]
    for row in registration["migrations"]:
        assert sha256((root / row["path"]).read_bytes().replace(b"\r\n", b"\n")).hexdigest() == row["sha256"]


def test_migration_digest_is_stable_across_source_line_endings(tmp_path):
    path = tmp_path / "apps/example/migrations/0001_initial.py"
    path.parent.mkdir(parents=True)
    path.write_bytes(b"first\nsecond\n")
    expected = migration_digest(tmp_path)
    path.write_bytes(b"first\r\nsecond\r\n")
    assert migration_digest(tmp_path) == expected
    path.write_bytes(b"first\nchanged\n")
    assert migration_digest(tmp_path) != expected


def test_complete_real_mysql_reports(tmp_path):
    write_suites(tmp_path)
    assert verify_reports(tmp_path)["suites"]["lock-scope"]["passed"] == 9


def test_complete_sales_mysql_reports(tmp_path):
    write_sales_evidence(tmp_path)
    result = verify_sales_reports(tmp_path)
    assert result["testcases"] == 85
    assert result["index_migration"]["forward_and_reverse_checked"] is True


def write_sync_workspace_report(directory, count=128, skip=False):
    root = ET.Element("testsuites")
    suite = ET.SubElement(root, "testsuite", tests=str(count))
    for number in range(count):
        case = ET.SubElement(suite, "testcase", name=f"sync-workspace-{number}")
        if skip and number == 0:
            ET.SubElement(case, "skipped")
    ET.ElementTree(root).write(directory / "sync-workspace-regression.xml")


def test_complete_sync_workspace_mysql_report():
    import tempfile
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory)
        write_sync_workspace_report(path)
        report = verify_sync_workspace_report(path)
        assert report["testcases"] == 128
        assert report["production_database_used"] is False
        assert "not fresh migration or formal acceptance" in report["limitation"]


@pytest.mark.parametrize("count,skip", [(127, False), (129, False), (128, True)])
def test_sync_workspace_gate_rejects_wrong_count_or_skips(tmp_path, count, skip):
    write_sync_workspace_report(tmp_path, count, skip)
    with pytest.raises(ValueError):
        verify_sync_workspace_report(tmp_path)


def test_sync_workspace_gate_rejects_missing_or_malformed_xml(tmp_path):
    with pytest.raises(ValueError):
        verify_sync_workspace_report(tmp_path)
    (tmp_path / "sync-workspace-regression.xml").write_text("<bad", encoding="utf-8")
    with pytest.raises(ValueError):
        verify_sync_workspace_report(tmp_path)


@pytest.mark.parametrize("count,overrides", [
    (84, {}), (86, {}), (85, {"rows_unchanged": False}),
    (85, {"columns": ["currency", "tenant_id"]}),
    (85, {"forward_and_reverse_checked": False}),
    (85, {"forward_and_reverse_checked": 1}),
    (85, {"rows_unchanged": 1}),
    (85, {"production_database_used": True}),
    (85, {"fresh_migration_chain_validated": True}),
    (85, {"schema_mode": "fresh migration chain"}),
    (85, {"migration": "commerce.0005_old"}),
])
def test_sales_gate_rejects_missing_or_mismatched_evidence(tmp_path, count, overrides):
    write_sales_evidence(tmp_path, count, **overrides)
    with pytest.raises(ValueError):
        verify_sales_reports(tmp_path)


def test_sales_gate_rejects_skipped_tests_or_missing_index_report(tmp_path):
    write_sales_evidence(tmp_path, skip=True)
    with pytest.raises(ValueError):
        verify_sales_reports(tmp_path)
    write_sales_evidence(tmp_path)
    (tmp_path / "index-migration.json").unlink()
    with pytest.raises(ValueError):
        verify_sales_reports(tmp_path)


def test_sales_gate_rejects_malformed_index_report(tmp_path):
    write_sales_evidence(tmp_path)
    (tmp_path / "index-migration.json").write_text("{invalid", encoding="utf-8")
    with pytest.raises(ValueError):
        verify_sales_reports(tmp_path)


@pytest.mark.parametrize("counts,skip", [((0, 132, 6), False), ((9, 131, 6), False), ((9, 132, 6), True), ((9, 132, 0), False)])
def test_mysql_gate_rejects_missing_or_skipped_cases(tmp_path, counts, skip):
    write_suites(tmp_path, counts, skip)
    with pytest.raises(ValueError):
        verify_reports(tmp_path)


def test_build_only_workflow_cannot_deploy():
    root = Path(__file__).resolve().parents[3]
    text = (root / ".github/workflows/production-artifacts-build-only.yml").read_text()
    assert "workflow_dispatch:" in text
    assert "needs: [validate, quality, mysql-lock, mysql-sales, mysql-sync-workspace]" in text
    assert "SYNTHETIC_SALES_TEST_ONLY: 'true'" in text
    assert "mysql@sha256:6ea90827b1100f8f2ae306a539f86d2c264a26ed435a2a9f75551dd5c3aeb242" in text
    assert "sales-reports --directory" in text
    assert "sync-workspace-reports --directory" in text
    assert "SYNTHETIC_SYNC_WORKSPACE_ONLY: 'true'" in text
    assert "mysql-sync-workspace-gate-${{ github.run_id }}-${{ github.run_attempt }}" in text
    assert "git merge-base --is-ancestor" in text
    assert "persist-credentials: false" in text
    assert "provenance: mode=max" in text
    assert "sbom: true" in text
    for forbidden in ("secrets.", "environment: Production", "remote-deploy:",
                      "ssh.exe", "production-deploy ", "production-register "):
        assert forbidden not in text

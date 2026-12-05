import pytest
from django.utils import timezone

pytest_plugins = ["tests.test_supply_chain_v2_foundation"]

from apps.alerts.models import InventoryWarningRow, InventoryWarningRun
from apps.commerce.models import InventorySnapshot
from apps.masterdata.models import CountrySiteMaster
from tests.test_supply_dashboard_inventory import inventory_facts


@pytest.mark.django_db
def test_excess_marks_are_correlated_to_visible_country_and_sku(inventory_facts, monkeypatch):
    from apps.sales_management import inventory_capital_metrics as metrics

    f = inventory_facts
    other = CountrySiteMaster.objects.create(tenant=f["tenant"], code="ca-excess", name="Canada",
        country_code="CA")
    # Same SKU is marked in CA, but only US inventory is in the actor-visible queryset.
    sku = f["sku"]
    run_us = InventoryWarningRun.objects.create(tenant=f["tenant"], country=f["world"]["country"],
        status="ready", completed_at=timezone.now())
    run_ca = InventoryWarningRun.objects.create(tenant=f["tenant"], country=other,
        status="ready", completed_at=timezone.now())
    InventoryWarningRow.objects.create(run=run_us, sku=sku, excess_stock=True)
    InventoryWarningRow.objects.create(run=run_ca, sku=sku, excess_stock=True)
    latest = InventorySnapshot.objects.filter(pk=f["current"].pk)
    captured = {}

    def summarize(rows, actor):
        captured["rows"] = list(rows.values_list("site_code", "internal_sku_id"))
        return {"status": "empty" if not captured["rows"] else "partial"}

    monkeypatch.setattr("apps.sales_management.inventory_dashboard._cost_summary", summarize)
    result = metrics.excess_for(f["actor"], [f["world"]["country"].pk, other.pk], latest)
    assert captured["rows"] == [("US", sku.pk)]
    assert result["warning_run_ids"] == [run_us.pk]
    assert result["marked_sku_count"] == 1


@pytest.mark.django_db
def test_hidden_country_run_metadata_is_not_exposed(inventory_facts, monkeypatch):
    from apps.sales_management import inventory_capital_metrics as metrics

    f = inventory_facts
    hidden = CountrySiteMaster.objects.create(tenant=f["tenant"], code="ca-hidden", name="Canada",
        country_code="CA")
    hidden_run = InventoryWarningRun.objects.create(tenant=f["tenant"], country=hidden,
        status="ready", completed_at=timezone.now())
    InventoryWarningRow.objects.create(run=hidden_run, sku=f["sku"], excess_stock=True)
    monkeypatch.setattr("apps.sales_management.inventory_dashboard._cost_summary",
        lambda rows, actor: {"status": "empty"})
    result = metrics.excess_for(f["actor"], [hidden.pk], InventorySnapshot.objects.filter(pk=f["current"].pk))
    assert result["status"] == "unavailable"
    assert result["warning_run_ids"] == []
    assert result["marked_sku_count"] == 0


@pytest.mark.django_db
def test_same_country_hidden_mark_and_visible_unmarked_sku_do_not_leak(inventory_facts, monkeypatch):
    from apps.sales_management import inventory_capital_metrics as metrics

    f = inventory_facts
    run = InventoryWarningRun.objects.create(tenant=f["tenant"], country=f["world"]["country"],
        status="ready", completed_at=timezone.now())
    # The run marks a SKU absent from the scoped latest queryset; its visible SKU is unmarked.
    InventoryWarningRow.objects.create(run=run, sku=f["world"]["sku_b"], excess_stock=True)
    latest = InventorySnapshot.objects.filter(pk=f["current"].pk)
    captured = {}

    def summarize(rows, actor):
        captured["rows"] = list(rows.values_list("site_code", "internal_sku_id"))
        return {"status": "empty" if not captured["rows"] else "partial"}

    monkeypatch.setattr("apps.sales_management.inventory_dashboard._cost_summary", summarize)
    result = metrics.excess_for(f["actor"], [f["world"]["country"].pk], latest)
    assert captured["rows"] == []
    assert result["warning_run_ids"] == []
    assert result["marked_sku_count"] == 0


@pytest.mark.django_db
def test_same_sku_marked_only_in_ca_matches_only_ca_inventory(inventory_facts, monkeypatch):
    from apps.sales_management import inventory_capital_metrics as metrics

    f = inventory_facts
    ca = f["world"]["country_ca"]
    ca_snapshot = InventorySnapshot.objects.create(tenant=f["tenant"], site_code="CA", warehouse=f["wh_ca"],
        internal_sku=f["sku"], source_run=f["current"].source_run, source_sku="SKU-CA",
        available_qty=11, on_hand_qty=11, provided_quantity_fields=["available_qty"],
        snapshot_at_utc=f["current"].snapshot_at_utc, payload_hash="e" * 64)
    run_us = InventoryWarningRun.objects.create(tenant=f["tenant"], country=f["world"]["country"],
        status="ready", completed_at=timezone.now())
    run_ca = InventoryWarningRun.objects.create(tenant=f["tenant"], country=ca,
        status="ready", completed_at=timezone.now())
    # US marks another SKU; the same SKU is marked only in CA.
    InventoryWarningRow.objects.create(run=run_us, sku=f["world"]["sku_b"], excess_stock=True)
    InventoryWarningRow.objects.create(run=run_ca, sku=f["sku"], excess_stock=True)
    latest = InventorySnapshot.objects.filter(pk__in=[f["current"].pk, ca_snapshot.pk])
    captured = {}

    def summarize(rows, actor):
        captured["rows"] = list(rows.values_list("site_code", "internal_sku_id"))
        return {"status": "empty" if not captured["rows"] else "partial"}

    monkeypatch.setattr("apps.sales_management.inventory_dashboard._cost_summary", summarize)
    result = metrics.excess_for(f["actor"], [f["world"]["country"].pk, ca.pk], latest)
    assert captured["rows"] == [("CA", f["sku"].pk)]
    assert result["warning_run_ids"] == [run_ca.pk]
    assert result["marked_sku_count"] == 1

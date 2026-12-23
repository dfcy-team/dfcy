import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from apps.sales_management.registration_import import run_import
from apps.sales_management.registration_models import OrderRegistration
from apps.sales_management.registration_services import representation
from tests.test_order_registrations import context
from tests.test_registration_import import xlsx
from tests.test_sales_management import create_order

pytestmark = pytest.mark.django_db


def process(user, data, save=False, backfill=True):
    content = xlsx("gcash", [data]).read()
    result = run_import(user, "gcash", SimpleUploadedFile("test.xlsx", content), None, backfill=backfill)
    if save:
        assert result["results"][0]["valid"], result["results"][0].get("error")
        result = run_import(user, "gcash", SimpleUploadedFile("test.xlsx", content), None, backfill=backfill,
                            expected_hash=result["file_hash"], confirm=True)
    return result["results"][0]


def test_pending_refund_links_once(context):
    user, _, store, _, _ = context
    data = dict(store_code=store.code, group="late", type="退款", amount="18", currency="PHP",
                paid_at="2026-01-05", order_number="ORDER-later", phone=" 0900-123 4567")
    assert not process(user, data, backfill=False)["valid"]
    assert process(user, data)["valid"]
    assert not OrderRegistration.objects.exists()
    result = process(user, data, True)
    row = OrderRegistration.objects.get(pk=result["id"])
    assert row.payload["phone"] == "09001234567"
    assert representation(row, user)["order_number"] == "ORDER-later"
    order = create_order(user.tenant, store, "later")
    row.refresh_from_db()
    assert row.order_id == order.pk
    assert process(user, data)["status"] == "existing"
    assert OrderRegistration.objects.count() == 1


def test_brand_and_hold(context):
    user, _, store, _, _ = context
    data = dict(store_code="品牌公共费用/NAHARA", group="brand", type="达人佣金", amount="10",
                currency="PHP", paid_at="2026-01-05")
    assert not process(user, data, backfill=False)["valid"]
    assert not process(user, dict(data, type="退款"))["valid"]
    assert not process(user, dict(data, store_code=store.code, note="店铺待核实", type="退款"))["valid"]
    result = process(user, data, True)
    row = OrderRegistration.objects.get(pk=result["id"])
    assert row.store_id is None and row.snapshot["brand"] == "NAHARA"
    assert representation(row, user)["store_code"] == "品牌公共费用/NAHARA"


def test_pending_excluded_from_order_profit():
    from apps.finance.ledger import allocate
    fact = {"scope": "store", "pending_order": True}
    assert allocate([fact], [], "store") == ([fact], [])
    entries, missing = allocate([fact], [], "order")
    assert not entries and len(missing) == 1


def test_brand_allocation_once_and_access(context):
    from unittest.mock import patch
    from apps.common.exceptions import StateConflict
    from apps.sales_management.registration_services import allocate_brand
    user, _, store, _, _ = context
    data = dict(store_code="品牌公共费用/NAHARA", group="brand-fee", type="达人佣金", amount="10",
                currency=store.currency, paid_at="2026-01-05")
    with patch("apps.sales_management.registration_services._custom_scope_configs", return_value=[]):
        assert not process(user, data)["valid"]
    result = process(user, data, True)
    from apps.finance.ledger import collect_records, allocate

    from tests.test_sales_management import grant
    grant(user, "finance.view")

    def expense():
        facts, _ = collect_records(user, {})
        matches = [f for f in facts if f["source_id"] == f"gcash:{result['id']}"]
        assert len(matches) == 1 and matches[0]["amount"] == -10
        return matches[0]

    initial = expense()
    assert initial["scope"] == "tenant" and initial["store_id"] is None
    assert not allocate([initial], [], "store")[0]
    row = allocate_brand(user, result["id"], store.pk, 1)
    assert expense()["store_id"] == store.pk
    assert row.store_id == store.pk and row.snapshot["brand"] == "NAHARA"
    with pytest.raises(StateConflict):
        allocate_brand(user, row.pk, store.pk, row.version)
    assert OrderRegistration.objects.count() == 1


def test_pending_reconciliation_and_deleted(context):
    from django.core.management import call_command
    user, _, store, order, _ = context
    data = dict(store_code=store.code, group="wait", type="退款", amount="10", currency="PHP",
                paid_at="2026-01-05", order_number="ORDER-delayed")
    row = OrderRegistration.objects.get(pk=process(user, data, True)["id"])
    from django.utils import timezone
    row.deleted_at = timezone.now()
    row.save()
    order = create_order(user.tenant, store, "delayed")
    call_command("link_gcash_refunds")
    row.refresh_from_db()
    assert not row.order_id
    row.deleted_at = None
    row.save()
    call_command("link_gcash_refunds")
    call_command("link_gcash_refunds")
    row.refresh_from_db()
    assert row.order_id == order.pk and row.version == 2


@pytest.mark.parametrize("bulk_sync", [False, True])
def test_daily_refund_rejects_other_store_and_links_later(context, bulk_sync):
    from django.core.management import call_command
    from apps.sales_management.gcash_links import link_refund
    from apps.masterdata.models import StoreMaster
    user, _, store, _, _ = context
    data = dict(store_code=store.code, group="daily", type="退款", amount="18", currency="PHP",
                paid_at="2026-01-05", order_number="ORDER-late")
    row = OrderRegistration.objects.get(pk=process(user, data, True)["id"])
    row.snapshot = {"daily_refund": True, "pending_order_number": "ORDER-late"}
    row.save()
    other = StoreMaster.objects.create(tenant=user.tenant, platform=store.platform, name="Other",
                                       code="OTHER", currency="PHP", country_code="PH")
    wrong = create_order(user.tenant, other, "wrong")
    wrong.external_order_id = "ORDER-late"
    wrong.save()
    assert not link_refund(row.pk, wrong)
    if bulk_sync:
        order = create_order(user.tenant, store, "before-sync")
        type(order).objects.filter(pk=order.pk).update(external_order_id="ORDER-late")
        order.refresh_from_db()
        call_command("link_gcash_refunds")
        call_command("link_gcash_refunds")
    else:
        order = create_order(user.tenant, store, "late")
    row.refresh_from_db()
    assert row.order_id == order.pk and row.version == 2
    assert not link_refund(row.pk, order)

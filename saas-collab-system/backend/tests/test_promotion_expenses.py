from zoneinfo import ZoneInfo

import pytest
from apps.sales_management.registration_models import OrderRegistration
from tests.test_sales_management import create_scope, create_order, user_for, grant, client_for

pytestmark = pytest.mark.django_db
URL = "/api/internal/commerce/registrations/promotion/"


@pytest.mark.parametrize("country,currency,unit,cost", [("PH", "PHP", "7.00", "995.00"), ("TH", "THB", "8.00", "1005.00")])
def test_expense(country, currency, unit, cost):
    tenant, _, store, _ = create_scope("expenses", currency, country)
    order = create_order(tenant, store, "one", "915")
    user = user_for(tenant, "operator")
    for action in ("create", "view", "edit"):
        grant(user, "sales_management.promotion." + action)
    api = client_for(user)
    data = {"orders": [{"number": order.external_order_id}], "exchange_rate": "10", "preview": True}

    def post():
        return api.post(URL, data, format="json")

    response = post()
    assert response.status_code == 200
    item = response.data["data"]["items"][0]
    assert item["unit_price"] == unit and item["cost"] == cost
    assert not OrderRegistration.objects.exists()
    data.update(preview=False, orders=[dict(item, unit_price="9.50", empty_fee="2")])
    data["orders"].append({"number": "unknown"})
    assert post().status_code == 400
    assert not OrderRegistration.objects.exists()
    data["orders"].pop()
    assert post().status_code == 201
    row = OrderRegistration.objects.get()
    assert row.status == "registered"
    assert row.payload["expense_date"] == order.created_at_utc.astimezone(ZoneInfo(store.timezone)).date().isoformat()
    assert row.payload["cost"] == "103.00" and row.payload["currency"] == "CNY" and row.payload["cost_cny"] == "103.00"
    assert post().status_code in (400, 409)
    assert OrderRegistration.objects.count() == 1

    grant(user, "sales_management.orders.view")
    grant(user, "finance.view")
    detail = f"/api/internal/commerce/orders/{order.id}/"
    assert api.get(detail).json()["data"]["is_promotion"] is True
    day = row.payload["expense_date"]
    ledger = api.get("/api/finance/ledger/", {"period_start": day, "period_end": day, "view": "country"})
    entry, = ledger.json()["data"]["items"]
    assert entry["currency"] == "CNY" and entry["cells"]["promotion"]["amount"] == "-103.00"
    result = api.patch(f"{URL}{row.pk}/", {"payload": {"unit_price": "8.00", "order_amount": "925"},
                       "version": row.version, "reason": "更正单价"}, format="json")
    assert result.status_code == 200
    row.refresh_from_db()
    assert result.json()["data"]["payload"]["currency"] == currency
    assert result.json()["data"]["payload"]["order_amount"] == "925.00"
    entry, = api.get("/api/finance/ledger/", {"period_start": day, "period_end": day, "view": "country"}).json()["data"]["items"]
    assert entry["currency"] == "CNY" and entry["cells"]["promotion"]["amount"] == "-102.50"
    assert row.payload["cost"] == "102.50" and row.payload["source_order_amount"] == "915.00"
    assert api.post(f"{URL}{row.pk}/void/", {"version": row.version, "note": "作废"}, format="json").status_code == 200
    assert api.get(detail).json()["data"]["is_promotion"] is False
    assert not api.get("/api/finance/ledger/", {"period_start": day, "period_end": day, "view": "country"}).json()["data"]["items"]


def test_batch_scope_amount_and_local_month_boundary():
    from datetime import datetime, timezone
    from apps.commerce.models import SalesOrder

    tenant, _, store, _ = create_scope("promotion-boundary")
    user = user_for(tenant, "operator")
    api = client_for(user)
    first = create_order(tenant, store, "a", "400")
    second = create_order(tenant, store, "b", "100")
    SalesOrder.objects.filter(pk=first.pk).update(
        created_at_utc=datetime(2026, 1, 31, 17, tzinfo=timezone.utc),
        source_details={"buyer_paid_amount": "375.25"})
    data = {"preview": True, "orders": [{"number": first.external_order_id}], "exchange_rate": "8"}

    def post():
        return api.post(URL, data, format="json")

    assert post().status_code == 403
    grant(user, "sales_management.promotion.create")
    api = client_for(type(user).objects.get(pk=user.pk))
    data["orders"] *= 2
    assert post().status_code == 400
    data["orders"][1] = {"number": second.external_order_id}
    data["exchange_rate"] = "0"
    assert post().status_code == 400
    data["exchange_rate"] = "8"
    items = post().json()["data"]["items"]
    assert items[0]["expense_date"] == "2026-02-01"
    assert items[0]["order_amount"] == "375.25" and items[0]["cost_cny"] == "54.91"
    data.update(preview=False, orders=items)
    assert post().status_code == 403
    assert not OrderRegistration.objects.exists()
    grant(user, "sales_management.promotion.edit")
    api = client_for(type(user).objects.get(pk=user.pk))
    data["orders"][1]["source_order_amount"] = "1"
    assert post().status_code == 400
    assert not OrderRegistration.objects.exists()
    data["orders"][1]["source_order_amount"] = "100.00"
    assert post().status_code == 201
    assert OrderRegistration.objects.filter(status="registered").count() == 2
    assert OrderRegistration.objects.values("batch_key").distinct().count() == 1


@pytest.mark.parametrize("native", [False, True])
def test_summary_uses_registered_yuan_and_finance_rate(native):
    import json
    import subprocess
    from apps.finance.summary_database import collect
    from apps.finance.summary_database_document import DATABASE_LOCAL_FACT
    from apps.finance.summary_service import READ_PERMISSIONS

    from tests.test_finance_ledger import platform_context, add_transaction
    context = platform_context("lazada")
    user, store, _, _ = context
    tenant = user.tenant
    for code in (set(READ_PERMISSIONS) - {"finance.view"}) | {"sales_management.promotion.create", "sales_management.promotion.edit"}:
        grant(user, code)
    from apps.commerce.models import SalesOrder
    from tests.test_sales_management import NOW, create_run
    run = create_run(tenant, "sales_order", "promo", platform="lazada")
    order = SalesOrder.objects.create(tenant=tenant, platform=store.platform, store=store,
        authorization=run.sync_job.integration_config, source_run=run, external_order_id="rate",
        raw_status="COMPLETED", normalized_status="completed", status_mapping_version="test",
        created_at_utc=NOW, updated_at_utc=NOW, business_date=NOW.date(), currency="PHP",
        order_total_amount="915", payload_hash="c"*64, source_details={"buyer_paid_amount": "915"})
    api = client_for(user)
    data = {"preview": True, "orders": [{"number": order.external_order_id}], "exchange_rate": "9.15"}
    data.update(orders=api.post(URL, data, format="json").json()["data"]["items"], preview=False)
    assert api.post(URL, data, format="json").status_code == 201
    row = OrderRegistration.objects.get()
    day = row.payload["expense_date"]
    assert row.payload["currency"] == "CNY" and row.payload["cost"] == "108.00"
    assert row.payload["order_currency"] == "PHP" and row.payload["paid_at"] == day
    response = api.get("/api/finance/summary/source-flows/", {"start": day, "end": day})
    entry, = response.json()["data"]["rows"]
    assert entry["original_currency"] == "CNY" and entry["original_amount"] == "-108.00"
    settlement = add_transaction(context, "Item Price Credit", "900", "income")
    settlement.external_order_id = order.external_order_id
    settlement.business_date = day
    settlement.save(update_fields=["external_order_id", "business_date"])
    result = collect(user, {"stores": [store.pk], "from": day, "to": day}, native=native)
    for key in ("facts", "raw_flows"):
        fact, = [f for f in result[key] if f.get("kind") == "promotion"]
        assert fact["currency"] == "CNY" and fact["amount"] in ("-108.00", "-108.000000")
    script = DATABASE_LOCAL_FACT + """
const f = JSON.parse(process.argv[1]);
const historical = {}, monthly = {};
const SNAPSHOT = {database: {rates: {historical, monthly}}};
const displayCurrency=()=> 'PHP',warehouseKind=()=>false,fixed=String,convertAmount=(a,r)=>Number(a)*Number(r);
if (localFact(f).amount !== null) throw Error('Missing quote must stay pending');
monthly[f.date.slice(0,7)+'|PH|CNY|PHP']={rate:'8'};
if (localFact(f).amount !== '-864') throw Error('Monthly fallback');
historical[f.date+'|CNY|PHP']={rate:'9'};
if (localFact(f).amount !== '-972') throw Error('Historical quote');
"""
    subprocess.run(["node", "-e", script, json.dumps(fact)], check=True, timeout=10)


def test_register_requires_edit_scope_for_every_order():
    from tests.test_sales_management import DataScope
    tenant, _, store, _ = create_scope("expense-scope", "PHP", "PH")
    order = create_order(tenant, store, "one", "915")
    user = user_for(tenant, "restricted")
    grant(user, "sales_management.promotion.create")
    grant(user, "sales_management.promotion.edit", DataScope.ScopeType.CUSTOM,
          {"store_ids": [str(store.pk + 1)]})
    api = client_for(user)
    data = {"orders": [{"number": order.external_order_id}], "exchange_rate": "10", "preview": True}
    items = api.post(URL, data, format="json").json()["data"]["items"]
    data.update(preview=False, orders=items)
    assert api.post(URL, data, format="json").status_code in (400, 403)
    assert not OrderRegistration.objects.exists()


def test_import_template_row_rates_overrides_and_history():
    import io
    from openpyxl import load_workbook

    tenant, _, store, _ = create_scope("expense-import")
    user = user_for(tenant, "expense-import")
    for action in ("create", "edit", "import", "view"):
        grant(user, "sales_management.promotion." + action)
    api = client_for(user)
    template = api.get(URL + "template/")
    book = load_workbook(io.BytesIO(b"".join(template.streaming_content)))
    assert list(book["汇总"].values)[3] == ("订单号", "实付金额（当地币）", "汇率", "单价（元）", "空包费（元）", "店铺编码", "登记日期")
    first = create_order(tenant, store, "file-a", "1000")
    second = create_order(tenant, store, "file-b", "900")
    data = {"country": "PH", "file_name": "orders.xlsx", "orders": [
        {"number": first.external_order_id, "line": 5, "order_amount": "915", "exchange_rate": "9.15"},
        {"number": second.external_order_id, "line": 6, "exchange_rate": "9"}]}

    def post(action):
        return api.post(URL + "import-" + action + "/", data, format="json")

    items = post("preview").json()["data"]["items"]
    assert [r["cost_cny"] for r in items] == ["108.00", "108.00"]
    assert items[0]["source_order_amount"] == "1000.00"
    assert not OrderRegistration.objects.exists()
    data["orders"] = items
    data["orders"][1]["exchange_rate"] = "0"
    assert post("confirm").status_code == 400
    assert not OrderRegistration.objects.exists()
    data["orders"][1]["exchange_rate"] = "9"
    data["country"] = "TH"
    assert post("confirm").status_code == 400
    data["country"] = "PH"
    assert post("confirm").status_code == 201
    assert post("confirm").status_code == 400
    assert OrderRegistration.objects.count() == 2
    assert all(r.payload["currency"] == "CNY" and r.payload["cost"] == "108.00" for r in OrderRegistration.objects.all())
    first.refresh_from_db()
    assert first.order_total_amount == 1000
    batch = api.get(URL + "imports/").json()["data"]["results"][0]
    assert [r["rows"] for r in batch["results"]] == [[5], [6]]


def test_import_cannot_bypass_edit_or_import_permission():
    tenant, _, store, _ = create_scope("expense-file-scope")
    user = user_for(tenant, "file-user")
    order = create_order(tenant, store, "scope")
    grant(user, "sales_management.promotion.create")
    data = {"country": "PH", "orders": [{"number": order.external_order_id, "line": 2, "exchange_rate": "9"}]}
    assert client_for(user).post(URL + "import-preview/", data, format="json").status_code == 403
    grant(user, "sales_management.promotion.import")
    api = client_for(type(user).objects.get(pk=user.pk))
    data["orders"] = api.post(URL + "import-preview/", data, format="json").json()["data"]["items"]
    assert api.post(URL + "import-confirm/", data, format="json").status_code == 403
    assert not OrderRegistration.objects.exists()


def test_promotion_filtered_totals_before_pagination():
    from django.utils import timezone

    tenant, _, store, _ = create_scope("metrics", "PHP", "PH")
    user = user_for(tenant, "metrics")
    grant(user, "sales_management.promotion.view")
    api = client_for(user)
    order = create_order(tenant, store, "linked", "915")
    for key, amount in (("linked", "108.10"), ("pending", "8.20"), ("void", "50"), ("deleted", "60")):
        OrderRegistration.objects.create(
            tenant=tenant, store=store, kind="promotion", requested_by=user, idempotency_key=key,
            order=order if key == "linked" else None, status="void" if key == "void" else "registered",
            deleted_at=timezone.now() if key == "deleted" else None, payload={"cost_cny": amount},
        )

    def totals(**filters):
        data = api.get(URL, {"page_size": 1, **filters}).json()["data"]
        assert len(data["results"]) <= 1
        return data["count"], data["promotion_totals"]["unlinked"], data["promotion_totals"]["total_cny"]

    assert totals() == totals(page=2) == (3, 1, "116.30")
    assert totals(status="registered") == (2, 1, "116.30")
    assert totals(order_number=order.external_order_id) == (1, 0, "108.10")
    assert totals(status="void") == totals(deleted="true") == (1, 0, "0.00")
    assert totals(order_number="absent") == (0, 0, "0.00")

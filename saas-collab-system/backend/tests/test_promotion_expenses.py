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
    assert row.payload["cost"] == "1030.00" and row.payload["cost_cny"] == "103.00"
    assert post().status_code in (400, 409)
    assert OrderRegistration.objects.count() == 1

    grant(user, "sales_management.orders.view")
    grant(user, "finance.view")
    detail = f"/api/internal/commerce/orders/{order.id}/"
    assert api.get(detail).json()["data"]["is_promotion"] is True
    day = row.payload["expense_date"]
    ledger = api.get("/api/finance/ledger/", {"period_start": day, "period_end": day, "view": "country"})
    assert ledger.json()["data"]["items"][0]["cells"]["promotion"]["amount"] == "-1030.00"
    result = api.patch(f"{URL}{row.pk}/", {"payload": {"unit_price": "8.00", "order_amount": "1"},
                       "version": row.version, "reason": "更正单价"}, format="json")
    assert result.status_code == 200
    row.refresh_from_db()
    assert row.payload["cost"] == "1015.00"
    assert api.post(f"{URL}{row.pk}/void/", {"version": row.version, "note": "作废"}, format="json").status_code == 200
    assert api.get(detail).json()["data"]["is_promotion"] is False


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
    data["orders"][1]["order_amount"] = "1"
    assert post().status_code == 400
    assert not OrderRegistration.objects.exists()
    data["orders"][1]["order_amount"] = "100.00"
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

    tenant, _, store, _ = create_scope("promotion-fx")
    user = user_for(tenant, "operator")
    for code in set(READ_PERMISSIONS) | {"sales_management.promotion.create", "sales_management.promotion.edit"}:
        grant(user, code)
    order = create_order(tenant, store, "rate", "915")
    api = client_for(user)
    data = {"preview": True, "orders": [{"number": order.external_order_id}], "exchange_rate": "9.15"}
    data.update(orders=api.post(URL, data, format="json").json()["data"]["items"], preview=False)
    assert api.post(URL, data, format="json").status_code == 201
    row = OrderRegistration.objects.get()
    day = row.payload["expense_date"]
    assert row.payload["cost"] == "988.20" and row.payload["cost_cny"] == "108.00"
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
    response = api.get("/api/finance/summary/source-flows/", {"start": day, "end": day})
    entry, = response.json()["data"]["rows"]
    assert entry["original_currency"] == "CNY" and entry["original_amount"] == "-108.00"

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

from types import SimpleNamespace
from apps.commerce import country_decisions
from apps.supply_chain import daily_replenishment as daily
from apps.sales_management.inventory_dashboard_formal_cards import _full_country_key
from apps.supply_chain.services import request_hash


def test_formal_reader_and_daily_producer_share_source_bound_full_country_identity(monkeypatch):
    actor = SimpleNamespace(tenant_id=3, pk=7)
    monkeypatch.setattr(daily, "_scope_descriptor", lambda actor: ({}, True))
    monkeypatch.setattr(daily, "_effective_read_policy", lambda *args: ({}, False))
    monkeypatch.setattr(country_decisions, "inventory_source_scope_signature", lambda *args: "source-A")
    before = daily.daily_key(actor, 11, 22, 4)
    assert before == _full_country_key(3, 11, 22, 4)
    monkeypatch.setattr(country_decisions, "inventory_source_scope_signature", lambda *args: "source-B")
    after = daily.daily_key(actor, 11, 22, 4)
    assert after == _full_country_key(3, 11, 22, 4)
    assert after != before
    legacy = request_hash(dict(business_algorithm="country-supply-v2", tenant=3,
                              country=11, strategy=22, strategy_version=4,
                              permissions="full-country-metrics-v1"))
    assert after != legacy  # old facts are retained, never silently rebound

from decimal import Decimal
from types import SimpleNamespace as NS

import pytest
from django.core.exceptions import ValidationError
from apps.supply_chain import costs


@pytest.fixture
def fee_fixture(monkeypatch):
    rows = [{'shipment_line_id': 1, 'quantity': 4}, {'shipment_line_id': 2, 'quantity': 6}]
    monkeypatch.setattr(costs, 'source_lines', lambda *_: [NS(pk=1), NS(pk=2)])
    monkeypatch.setattr(costs, 'measurements', lambda *_: rows)
    monkeypatch.setattr(costs.domestic_freight, 'settlement_mode', lambda _: 'buyer')
    return NS(number='fixture', tenant_id=1), NS(state='confirmed', amount=Decimal('12.34'),
        allocations=[], cost_exchange={'currency': 'CNY'}), rows


def test_imported_confirmed_total_preserves_unknown_and_revision(fee_fixture):
    owner, revision, _ = fee_fixture
    issues = []
    assert costs.fee_amounts('shipment', owner, revision, issues) == {1: None, 2: None}
    assert '缺少分摊快照' in issues[0]
    assert revision.allocations == []
    assert revision.amount == Decimal('12.34')


def test_real_quantity_change_still_rejected(fee_fixture):
    owner, revision, _ = fee_fixture
    revision.allocations = [{'shipment_line_id': 1, 'quantity': 3, 'amount': '12.34'}]
    with pytest.raises(ValidationError, match='分摊数量已变化'):
        costs.fee_amounts('shipment', owner, revision, [])


def test_existing_confirmed_allocation_retains_exact_amount(fee_fixture):
    owner, revision, rows = fee_fixture
    revision.allocations = [{**rows[0], 'amount': '4.9360'}, {**rows[1], 'amount': '7.4040'}]
    issues = []
    assert sum(costs.fee_amounts('shipment', owner, revision, issues).values()) == revision.amount
    assert issues == []


def test_supplier_borne_remains_zero(fee_fixture, monkeypatch):
    owner, revision, _ = fee_fixture
    monkeypatch.setattr(costs.domestic_freight, 'settlement_mode', lambda _: costs.domestic_freight.SUPPLIER_BORNE)
    assert costs.fee_amounts('shipment', owner, revision, []) == {1: Decimal(0), 2: Decimal(0)}


def test_estimated_batch_retains_existing_warning(fee_fixture):
    owner, revision, _ = fee_fixture
    revision.state = 'estimated'
    issues = []
    assert costs.fee_amounts('batch', owner, revision, issues) == {1: None, 2: None}
    assert '待维护费用分摊' in issues[0]


def test_other_confirmed_empty_fee_retains_validation(fee_fixture):
    owner, revision, _ = fee_fixture
    with pytest.raises(ValidationError):
        costs.fee_amounts('batch', owner, revision, [])


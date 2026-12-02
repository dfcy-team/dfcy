from datetime import date
from decimal import Decimal as D
import pytest
from apps.supply_chain import costs, receipt_differences
from apps.supply_chain.models import InboundLine, InboundOrder, SupplierShipment, domain_write
from apps.supply_chain.cost_models import PaymentRecord, PaymentApplication, ShipmentDiscountAdjustment
from apps.supply_chain.receipt_payable_adjustments import annotate_receipt_shortage
from tests.test_supply_chain_v2_costs import received_pilot
from tests.test_supply_chain_v2_foundation import world
from tests.test_supply_chain_v2_logistics import BASE


@pytest.fixture(autouse=True)
def currency(monkeypatch):
    monkeypatch.setattr(receipt_differences, '_shipment_currencies', lambda actor, sources: {pk: 'CNY' for pk in sources})


def confirm(api, rows, option='wrong_item_net_settlement', adjust=False, key='v607'):
    body = dict(keys=[r['key'] for r in rows], option=option, reason='isolated regression',
                expected_versions={r['key']: r['version'] for r in rows}, adjust_previous=adjust)
    response = api.post(BASE+'receipt-differences/preview/', body, format='json')
    assert response.status_code == 200, response.data
    preview = response.data['data']
    body['preview_token'] = preview['preview_token']
    response = api.post(BASE+'receipt-differences/settle/', body, format='json', HTTP_IDEMPOTENCY_KEY=key)
    assert response.status_code == 201, response.data
    return preview, response.data['data']


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize('selection', ['both', 'short', 'over'])
def test_complete_split_receipt_does_not_change_invoice_when_selected_together_or_separately(world, selection):
    buyer, api, shipment, _, inbound_id = received_pilot(world, quantities=(4, 2))
    line = shipment.lines.get(sku=world['sku'])
    with domain_write():
        first = InboundLine.objects.get(inbound_id=inbound_id, shipment_line=line)
        first.expected_quantity = 2; first.received_quantity = 1; first.save()
        original = first.inbound
        second = InboundOrder.objects.create(tenant=buyer.tenant, created_by=buyer, number=original.number+'-split',
            batch=original.batch, receipt_mode='manual_partial', warehouse=original.warehouse,
            status='confirmed', stock_receipt_ref=original.stock_receipt_ref+'-split',
            confirmed_at=original.confirmed_at, confirmed_by=buyer)
        InboundLine.objects.create(tenant=buyer.tenant, created_by=buyer, inbound=second,
            shipment_line=line, expected_quantity=2, received_quantity=3)
    before = costs.settlement_amount('shipment', shipment)
    rows = [r for r in receipt_differences.rows_for(buyer) if r.get('shipment_line_id') == line.pk]
    assert len(rows) == 2 and {r['type'] for r in rows} == {'short', 'over'}
    selected = rows if selection == 'both' else [r for r in rows if r['type'] == selection]
    preview, result = confirm(api, selected)
    assert D(preview['incremental_adjustment']) == 0
    assert all(D(r['planned_payable_delta']) == 0 for r in result['rows'])
    assert costs.settlement_amount('shipment', shipment) == before
    projected = annotate_receipt_shortage(SupplierShipment.objects.filter(pk=shipment.pk)).get()
    assert projected.receipt_decision_delta == 0
    assert D(costs.payment_summary(buyer, 'shipment', shipment.pk)['summary']['due_amount']) == before


@pytest.mark.django_db(transaction=True)
def test_preview_confirmation_and_replacement_floor_the_same_invoice_basis_with_real_payments(world):
    buyer, api, shipment, _, _ = received_pilot(world, quantities=(3, 2))
    with domain_write():
        first = shipment.lines.get(sku=world['sku']); first.unit_price = D('20'); first.save()
        second = shipment.lines.get(sku=world['sku_b']); second.unit_price = D('10'); second.save()
        ShipmentDiscountAdjustment.objects.create(tenant=buyer.tenant, created_by=buyer, shipment=shipment,
            amount=D('90'), source_reference='fixture-discount', reason='isolated', idempotency_key='fixture-discount')
        PaymentRecord.objects.create(tenant=buyer.tenant, created_by=buyer, shipment=shipment,
            amount=D('7'), date=date(2026, 10, 14), idempotency_key='fixture-cash')
        prepay = PaymentRecord.objects.create(tenant=buyer.tenant, created_by=buyer, purchase_order=shipment.order,
            amount=D('2'), date=date(2026, 10, 14), idempotency_key='fixture-prepay')
        PaymentApplication.objects.create(tenant=buyer.tenant, created_by=buyer, prepayment=prepay, shipment=shipment,
            amount=D('2'), date=date(2026, 10, 14), idempotency_key='fixture-applied')
    assert costs.shipment_invoice_base(shipment) == D('10')
    rows = [r for r in receipt_differences.rows_for(buyer) if r['type'] == 'short']
    assert len(rows) == 1 and D(rows[0]['amount']) == D('20')
    preview, _ = confirm(api, rows, key='short-floor')
    assert D(preview['due_after']) == 0 and D(preview['prepaid_balance_after']) == 9
    assert costs.settlement_amount('shipment', shipment) == 0
    summary = costs.payment_summary(buyer, 'shipment', shipment.pk)['summary']
    assert D(summary['due_amount']) == 0 and D(summary['paid_amount'])+D(summary['applied_amount']) == 9
    rows = [r for r in receipt_differences.rows_for(buyer) if r['type'] == 'short']
    preview, _ = confirm(api, rows, option='supplier_waived', adjust=True, key='undo-short-floor')
    assert D(preview['due_before']) == 0 and D(preview['due_after']) == 10
    assert D(preview['incremental_adjustment']) == 10 and D(preview['remaining_after']) == 1
    summary = costs.payment_summary(buyer, 'shipment', shipment.pk)['summary']
    assert D(summary['due_amount']) == 10 and D(summary['remaining_amount']) == 1

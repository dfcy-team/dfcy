from datetime import datetime, timezone as dt_timezone
from decimal import Decimal

import pytest
from django.db.models import QuerySet

from apps.sales_management.warehouse_order_models import WarehouseOutboundLine
from apps.supply_chain.costs import shipment_receipt_adjustment
from apps.supply_chain.models import DispatchAllocation, InboundLine, InboundOrder, domain_write
from tests.test_movement_country_scope import movements
from tests.test_order_warehouse_lookup import setup_order
from tests.test_partial_receipt_totals533 import world
from tests.test_supply_chain_v2_costs import received_pilot


@pytest.mark.django_db
def test_outbound_guard_and_case_normalization_cover_list_aggregate_and_csv(movements):
    order, admin, *_ = movements
    ph = WarehouseOutboundLine.objects.filter(tenant=order.tenant, site_code__iexact='PH').first()
    th = WarehouseOutboundLine.objects.filter(tenant=order.tenant, site_code__iexact='TH').first()
    QuerySet.update(WarehouseOutboundLine.objects.filter(pk=ph.pk), site_code='ph')
    QuerySet.update(WarehouseOutboundLine.objects.filter(pk=th.pk),
                    shipped_at=datetime(9999, 12, 31, 18, tzinfo=dt_timezone.utc))
    api = __import__('tests.test_sales_management', fromlist=['client_for']).client_for(admin)
    url = '/api/internal/supply-chain/v2/wms-inbound-movements/'
    response = api.get(url, {'direction': 'outbound'})
    assert response.status_code == 200, response.data
    data = response.data['data']
    assert data['total'] == 1 and {item['site_code'] for item in data['items']} == {'PH'}
    assert {row['site_code'] for row in data['coverage']} == {'PH'}
    exported = api.get(url, {'direction': 'outbound', 'export': 'csv'})
    assert exported.status_code == 200
    content = exported.content.decode('utf-8-sig')
    assert 'PH-DOC' in content and 'TH-DOC' not in content
    assert list(WarehouseOutboundLine.objects.filter(pk=th.pk).values_list('site_code', flat=True)) == ['TH']


@pytest.mark.django_db(transaction=True)
def test_python_shortage_matches_sql_cap_first_for_multiple_receipts(world):
    buyer, _, shipment, _, inbound_id = received_pilot(world)
    line = shipment.lines.filter(is_active=True, unit_price__isnull=False).first()
    with domain_write():
        QuerySet.update(type(line).objects.filter(pk=line.pk), quantity=100)
        QuerySet.update(DispatchAllocation.objects.filter(shipment_line=line), quantity=100)
        first = InboundLine.objects.get(inbound_id=inbound_id, shipment_line=line)
        QuerySet.update(InboundLine.objects.filter(pk=first.pk), expected_quantity=60, received_quantity=40)
        inbound = first.inbound
        second = InboundOrder.objects.create(tenant=buyer.tenant, created_by=buyer,
            number=f'{inbound.number}-edge-second', batch=inbound.batch,
            receipt_mode='manual_partial', warehouse=inbound.warehouse, status='confirmed',
            stock_receipt_ref=f'{inbound.stock_receipt_ref}-edge-second',
            confirmed_at=inbound.confirmed_at, confirmed_by=buyer)
        InboundLine.objects.create(tenant=buyer.tenant, created_by=buyer, inbound=second,
            shipment_line=line, expected_quantity=60, received_quantity=45)

    amount, details = shipment_receipt_adjustment(shipment)
    assert details[0]['shortage_quantity'] == 15
    assert amount == Decimal(15) * line.unit_price

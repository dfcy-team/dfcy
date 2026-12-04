from datetime import datetime, timezone
from decimal import Decimal
from types import SimpleNamespace
from apps.sales_management import inventory_age_supply as supply

class Query(list):
    def only(self,*a):return self
    def order_by(self,*a):return self
    def values(self,*a):return self
    def annotate(self,**a):return self
    def values_list(self,*a):return [(r['purchase_line_id'],r['total']) for r in self]
class Manager:
    def __init__(self,rows):self.rows=rows
    def filter(self,**kwargs):
        assert kwargs['tenant_id']==1
        return Query(self.rows)

def test_partial_pipeline_and_cost_scope(monkeypatch):
    now=datetime(2026,12,4,tzinfo=timezone.utc)
    c=SimpleNamespace(sku_id=1,warehouse_id=1,effective_from=now,effective_to=None,confirmed_cost=Decimal('2.5'),currency='CNY')
    facts=[(supply.ProductCostVersion,[c]),(supply.PurchaseLine,[{'pk':10,'sku_id':1,'quantity':100,'order__country_code_snapshot':'PH'}]),(supply.ShipmentLine,[{'purchase_line_id':10,'total':40}]),(supply.InternalStockReceiptLine,[{'inbound_line__shipment_line_id':20,'receipt__inbound__batch_id':30,'receipt__warehouse_id':1,'total':10}]),(supply.DispatchAllocation,[{'shipment_line_id':20,'shipment_line__sku_id':1,'shipment_line__shipment__order__country_code_snapshot':'PH','membership__batch_id':30,'membership__batch__planned_warehouse_id':2,'total':40}])]
    for model,rows in facts:monkeypatch.setattr(model,'objects',Manager(rows))
    rows=[{'sku_id':1,'warehouse_id':w,'country_code':'PH','on_hand':2,'snapshot_at':now} for w in [1,2]]
    supply.enrich_inventory(SimpleNamespace(tenant_id=1),rows,now)
    assert rows[0]['stock_cost']['amount']=='5.0' and rows[1]['stock_cost']['amount'] is None
    assert [r['purchase_transit_qty'] for r in rows]==[30,0]
    assert [r['purchase_production_qty'] for r in rows]==[60,60]
    assert all(r['purchase_production_scope']=='country' for r in rows)
    c.confirmed_cost=Decimal('0')
    supply.enrich_inventory(SimpleNamespace(tenant_id=1),rows,now)
    assert rows[0]['stock_cost']['amount']=='0'
    from datetime import timedelta
    c.effective_to=now
    supply.enrich_inventory(SimpleNamespace(tenant_id=1),rows,now)
    assert rows[0]['stock_cost']['amount'] is None

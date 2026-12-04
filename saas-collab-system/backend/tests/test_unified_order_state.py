from decimal import Decimal
import pytest
from apps.commerce.models import SalesOrder,RefundReturn
from apps.sales_management.order_status import ORDER_STATES,annotate_order_states,filter_order_state,state_label,unified_state_counts
from tests.test_order_warehouse_lookup import setup_order
from tests.test_sales_management import create_run,NOW,client_for

pytestmark=pytest.mark.django_db

@pytest.mark.parametrize('platform,raw,expected',[
 ('shopee','UNPAID','unpaid'),('tiktok','UNPAID','unpaid'),('shopee','READY_TO_SHIP','awaiting_shipment'),
 ('shopee','PROCESSED','awaiting_collection'),('shopee','RETRY_SHIP','shipping_exception'),
 ('shopee','TO_CONFIRM_RECEIVE','delivered'),('shopee','TO_RETURN','returning'),
 ('shopee','IN_CANCEL','cancellation_pending'),('shopee','cancelled','cancelled'),
 ('shopee','fulfilled','needs_review'),('shopee','pending','pending'),
 ('tiktok','AWAITING_SHIPMENT','awaiting_shipment'),('tiktok','AWAITING_COLLECTION','awaiting_collection'),
 ('tiktok','PARTIALLY_SHIPPING','partially_shipped'),('tiktok','IN_TRANSIT','in_transit'),
 ('tiktok','DELIVERED','delivered'),('tiktok','COMPLETED','completed'),
 ('lazada','pending','awaiting_shipment'),('lazada','packed','awaiting_collection'),
 ('lazada','ready_to_ship','awaiting_collection'),('lazada','shipped','in_transit'),
 ('lazada','delivered','delivered'),('lazada','confirmed','completed'),
 ('lazada','returned','returned'),('lazada','shipped_back_success','returned'),
 ('lazada','canceled','cancelled'),('lazada','NEW_UNRECOGNIZED','needs_review'),
])
def test_platform_state_mapping_keeps_financial_state_unchanged(setup_order,platform,raw,expected):
 order,actor,_=setup_order
 SalesOrder.objects.filter(pk=order.pk).update(raw_status=raw,normalized_status='confirmed')
 type(order.platform).objects.filter(pk=order.platform_id).update(platform_type=platform)
 row=annotate_order_states(SalesOrder.objects.filter(pk=order.pk)).get()
 assert row.order_state==expected
 assert unified_state_counts(SalesOrder.objects.filter(pk=order.pk))==[{'normalized_status':expected,'count':1}]
 assert SalesOrder.objects.get(pk=order.pk).normalized_status=='confirmed'
 for candidate in ORDER_STATES:
  assert filter_order_state(SalesOrder.objects.filter(pk=order.pk),candidate).exists()==(candidate==expected)

def refund(order,**overrides):
 run=create_run(order.tenant,'refund_return','unified-'+str(RefundReturn.objects.count()))
 data=dict(tenant=order.tenant,platform=order.platform,store=order.store,sales_order=order,source_run=run,
  external_return_id='REFUND-'+str(run.pk),case_type='refund_only',raw_status='PROCESSING',normalized_status='processing',
  requested_at_utc=NOW,updated_at_utc=NOW,currency=order.currency,refund_amount='0',payload_hash='a'*64)
 data.update(overrides);return RefundReturn.objects.create(**data)

def state(order):
 scope=SalesOrder.objects.filter(pk=order.pk);row=annotate_order_states(scope).get()
 assert unified_state_counts(scope)==[{'normalized_status':row.order_state,'count':1}]
 for candidate in ORDER_STATES:
  assert filter_order_state(scope,candidate).exists()==(candidate==row.order_state)
 return row

def test_refund_and_return_share_the_order_state_but_require_completion_evidence(setup_order):
 order,_,_=setup_order;SalesOrder.objects.filter(pk=order.pk).update(raw_status='DELIVERED',order_total_amount=100)
 r=refund(order,case_type='return_refund',requires_physical_return=True,is_partial_quantity_return=True)
 assert state(order).order_state=='returning' and state_label(state(order))=='部分退货中'
 RefundReturn.objects.filter(pk=r.pk).update(requires_physical_return=False)
 assert state(order).order_state=='refunding'
 RefundReturn.objects.filter(pk=r.pk).update(normalized_status='completed',refund_amount=20)
 assert state(order).order_state=='partially_refunded'
 RefundReturn.objects.filter(pk=r.pk).update(refund_amount=100)
 assert state(order).order_state=='refunded'
 from django.db.models.query import QuerySet
 QuerySet.update(RefundReturn.objects.filter(pk=r.pk),currency='USD')
 assert state(order).order_state=='needs_review'
 QuerySet.update(RefundReturn.objects.filter(pk=r.pk),normalized_status='cancelled')
 assert state(order).order_state=='delivered'

def test_multiple_completed_refunds_sum_without_guessing_from_return_or_cancel_status(setup_order):
 order,_,_=setup_order;SalesOrder.objects.filter(pk=order.pk).update(raw_status='CANCELLED',order_total_amount=100)
 assert state(order).order_state=='cancelled'
 refund(order,normalized_status='completed',refund_amount=40)
 refund(order,normalized_status='completed',refund_amount=60)
 assert state(order).order_state=='refunded'

def test_completed_refund_with_unknown_order_total_does_not_guess_partial_or_full(setup_order):
 order,_,_=setup_order;SalesOrder.objects.filter(pk=order.pk).update(raw_status='COMPLETED',order_total_amount=0)
 refund(order,normalized_status='completed',refund_amount=20)
 assert state(order).order_state=='needs_review'

def test_other_store_refund_cannot_override_an_order(setup_order):
 order,_,_=setup_order;r=refund(order,normalized_status='completed',refund_amount=10000)
 from tests.test_sales_management import create_scope
 other,_,_,_=create_scope('unified-other-tenant')
 from django.db.models.query import QuerySet
 QuerySet.update(RefundReturn.objects.filter(pk=r.pk),tenant=other)
 assert state(order).order_state!='refunded'

def test_unified_endpoint_filter_count_and_detail_agree(setup_order):
 order,actor,_=setup_order;SalesOrder.objects.filter(pk=order.pk).update(raw_status='UNPAID',normalized_status='confirmed')
 params={'unified_status':'true','presentation':'workspace','workspace_summary':'true','include_summary':'false','status':'unpaid'}
 response=client_for(actor).get('/api/internal/commerce/orders/',params)
 assert response.status_code==200
 data=response.json()['data'];assert data['count']==1
 assert data['results'][0]['normalized_status']=='unpaid'
 assert data['workspace_summary']['statuses']==[{'normalized_status':'unpaid','count':1}]
 response=client_for(actor).get('/api/internal/commerce/orders/'+str(order.pk)+'/',{'unified_status':'true'})
 assert response.json()['data']['normalized_status']=='unpaid'

def test_status_candidate_overflow_stays_in_sql(setup_order,monkeypatch):
 order,_,_=setup_order
 monkeypatch.setattr('apps.sales_management.order_status.MAX_STATUS_CANDIDATES',0)
 SalesOrder.objects.filter(pk=order.pk).update(raw_status='UNKNOWN-PLATFORM-STATE')
 assert filter_order_state(SalesOrder.objects.filter(pk=order.pk),'needs_review').get()==order
 refund(order)
 assert filter_order_state(SalesOrder.objects.filter(pk=order.pk),'refunding').get()==order

def test_completed_page_count_uses_unified_refund_adjustment(setup_order):
 order,actor,_=setup_order
 SalesOrder.objects.filter(pk=order.pk).update(raw_status='COMPLETED')
 params={'unified_status':'true','presentation':'workspace','workspace_summary':'false','include_summary':'false','status':'completed'}
 response=client_for(actor).get('/api/internal/commerce/orders/',params)
 assert response.status_code==200 and response.json()['data']['count']==1
 refund(order)
 response=client_for(actor).get('/api/internal/commerce/orders/',params)
 assert response.status_code==200 and response.json()['data']['count']==0

from types import SimpleNamespace
from unittest.mock import patch
import pytest
from django.http import QueryDict
from apps.commerce.models import SalesOrder
from apps.sales_management.order_workspace_filters import filter_workspace
from tests.test_order_warehouse_lookup import setup_order,binding
from apps.sales_management.warehouse_order_models import OrderWarehouseLookup

pytestmark=pytest.mark.django_db
def request(actor,text):
 q=QueryDict('',mutable=True);q['search']=text;return SimpleNamespace(user=actor,query_params=q)

def test_complete_order_id_uses_existing_prefixes_before_json_and_keeps_scope(setup_order):
 order,actor,_=setup_order;scope=SalesOrder.objects.filter(pk=order.pk)
 with patch('apps.sales_management.order_workspace_filters.check_stored_business_read_permission',return_value=False),patch('apps.sales_management.order_search.PackageIdentifierContains.as_sqlite',side_effect=AssertionError('should not scan JSON')):
  assert list(filter_workspace(request(actor,order.external_order_id),scope))==[order]
  assert not filter_workspace(request(actor,order.external_order_id),scope.none()).exists()

def test_sku_lookup_does_not_read_logistics_json(setup_order):
 order,actor,_=setup_order;sku=order.items.get().seller_sku
 with patch('apps.sales_management.order_workspace_filters.check_stored_business_read_permission',return_value=False),patch('apps.sales_management.order_search.PackageIdentifierContains.as_sqlite',side_effect=AssertionError('should not scan JSON')):
  assert list(filter_workspace(request(actor,sku),SalesOrder.objects.filter(pk=order.pk)))==[order]

def test_saved_logistics_search_only_allowed_identifier_paths_and_literal_wildcards(setup_order):
 order,actor,warehouse=setup_order;auth=binding(order,actor,warehouse)
 snapshot={'authorization_id':auth.pk,'packages':[{'tracking_no':'TRACK_%_EXAMPLE','carrier':'FORBIDDEN-CARRIER','items':[{'warehouse_sku':'WH-EXAMPLE','description':'FORBIDDEN-NAME'}]}]}
 OrderWarehouseLookup.objects.create(order=order,warehouse=warehouse,status='matched',snapshot=snapshot)
 with patch('apps.sales_management.order_workspace_filters.visible_authorizations',return_value=[auth]),patch('apps.sales_management.order_workspace_filters.check_stored_business_read_permission',return_value=True):
  scope=SalesOrder.objects.filter(pk=order.pk)
  for text in ['track_%_example','WH-EXAMPLE']:assert filter_workspace(request(actor,text),scope).exists()
  for text in ['FORBIDDEN-CARRIER','FORBIDDEN-NAME','TRACK_XX_EXAMPLE']:assert not filter_workspace(request(actor,text),scope).exists()

def test_platform_multi_package_search_is_lazy_and_respects_authorized_orders(setup_order):
 order,actor,_=setup_order;details=order.source_details or {};details.update(packages=[{'tracking_number':'PK-FIRST'}],platform_logistics={'packages':[{'package_number':'PK-SECOND','events':[{'description':'NOT-AN-IDENTIFIER'}]}]})
 SalesOrder.objects.filter(pk=order.pk).update(source_details=details)
 with patch('apps.sales_management.order_workspace_filters.check_stored_business_read_permission',return_value=False):
  scope=SalesOrder.objects.filter(pk=order.pk)
  assert filter_workspace(request(actor,'pk-second'),scope).exists()
  assert not filter_workspace(request(actor,'NOT-AN-IDENTIFIER'),scope).exists()

def test_exact_order_keeps_historical_fact_platform_after_store_reassignment(setup_order):
 order,actor,_=setup_order
 from tests.test_sales_management import create_scope
 _,other_platform,_,_=create_scope('search-historical-platform')
 from django.db.models.query import QuerySet
 QuerySet.update(type(order.platform).objects.filter(pk=other_platform.pk),tenant_id=order.tenant_id)
 QuerySet.update(type(order.store).objects.filter(pk=order.store_id),platform_id=other_platform.pk)
 with patch('apps.sales_management.order_workspace_filters.check_stored_business_read_permission',return_value=False),patch('apps.sales_management.order_search.PackageIdentifierContains.as_sqlite',side_effect=AssertionError('should not scan JSON')):
  assert filter_workspace(request(actor,order.external_order_id),SalesOrder.objects.filter(pk=order.pk)).get()==order

def test_cached_identifier_matches_still_intersect_each_order_scope(setup_order):
 order,actor,_=setup_order;req=request(actor,order.items.get().seller_sku)
 with patch('apps.sales_management.order_workspace_filters.check_stored_business_read_permission',return_value=False):
  assert filter_workspace(req,SalesOrder.objects.filter(pk=order.pk)).exists()
  assert not filter_workspace(req,SalesOrder.objects.none()).exists()

def test_missing_search_can_be_rechecked_against_empty_page_scope(setup_order):
 order,actor,_=setup_order;req=request(actor,'NONEXISTENT-ORDER-SEARCH')
 with patch('apps.sales_management.order_workspace_filters.check_stored_business_read_permission',return_value=False):
  result=filter_workspace(req,SalesOrder.objects.filter(pk=order.pk))
  assert not result.exists()
  assert not filter_workspace(req,result).exists()
  assert not filter_workspace(req,SalesOrder.objects.filter(pk__in=[])).exists()

def test_partial_identifier_search_keeps_matches_in_both_logistics_sources(setup_order):
 order,actor,warehouse=setup_order;auth=binding(order,actor,warehouse)
 SalesOrder.objects.filter(pk=order.pk).update(source_details={'packages':[{'tracking_number':'PLATFORM-COMMON-123'}]})
 OrderWarehouseLookup.objects.update_or_create(order=order,defaults={'warehouse':warehouse,'status':'matched','snapshot':{'authorization_id':auth.pk,'packages':[{'tracking_no':'WAREHOUSE-COMMON-456'}]}})
 with patch('apps.sales_management.order_workspace_filters.visible_authorizations',return_value=[auth]),patch('apps.sales_management.order_workspace_filters.check_stored_business_read_permission',return_value=True):
  assert filter_workspace(request(actor,'COMMON'),SalesOrder.objects.filter(pk=order.pk)).get()==order

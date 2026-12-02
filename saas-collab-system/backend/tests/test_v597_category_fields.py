from types import SimpleNamespace as NS
from unittest.mock import MagicMock, patch
from apps.sales_management import category_inventory as mod

def test_initial_and_country_paths_keep_category_code_and_level():
    category={'id':1,'parent_id':None,'name':'一级','code':'100','level':1}
    categories=MagicMock();categories.filter.return_value.values.return_value=[category]
    catalog=MagicMock();catalog.filter.return_value=catalog;catalog.order_by.return_value.values.return_value=[]
    countries=MagicMock();countries.values.return_value=[]
    actor=NS(tenant_id=7,pk=8)
    with patch.object(mod.ProductCategory,'objects',categories), patch.object(mod.domain,'countries_for',return_value=countries), patch.object(mod.domain,'country_for',return_value=NS(pk=1)), patch.object(mod.domain,'permission_signature',return_value='test'), patch.object(mod.domain,'skus_for',return_value=catalog), patch.object(mod.cache,'get_or_set',return_value=[]), patch('apps.sales_management.abc_access.filter_skus',return_value=catalog):
        for query in [{},{'country_id':'1','level':'warehouses'}]:
            response=mod.CategoryInventory().get(NS(user=actor,query_params=query))
            assert response.data['data']['categories']==[category]
        assert all(c.kwargs=={'tenant_id':7} for c in categories.filter.call_args_list)

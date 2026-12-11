from unittest.mock import Mock
from apps.discounts.provider import DiscountAdapter,TK_BASE


def target():
    return {'op':'price','external_id':'100','product_id':'1','sku_id':'2',
            'kind':'FIXED_PRICE','product_level':'VARIATION','before':{'price':'329'},'after':{'price':'330'}}


def test_chunk_write_includes_activity_id_in_body():
    adapter=DiscountAdapter(None,'tiktok');adapter.call=Mock(side_effect=lambda path,method='GET',**kw: {'id':'100','products':[{'id':'1','quantity_limit':-1,'quantity_per_user':-1,'skus':[{'id':'2','quantity_limit':-1,'quantity_per_user':-1}]}]} if method=='GET' else {})
    adapter.write_prices([target()])
    args,kwargs=adapter.call.call_args
    assert args==(TK_BASE+'/100/products','PUT')
    assert kwargs['body']['activity_id']=='100'
    assert kwargs['body']['products']==[{'id':'1','quantity_limit':-1,'quantity_per_user':-1,'skus':[{'id':'2','activity_price_amount':'330','quantity_limit':-1,'quantity_per_user':-1}]}]


def test_single_write_includes_same_activity_id_in_body():
    adapter=DiscountAdapter(None,'tiktok');adapter.call=Mock(side_effect=lambda path,method='GET',**kw: {'id':'100','products':[{'id':'1','quantity_limit':-1,'quantity_per_user':-1,'skus':[{'id':'2','quantity_limit':-1,'quantity_per_user':-1}]}]} if method=='GET' else {})
    adapter.write(target())
    args,kwargs=adapter.call.call_args
    assert args==(TK_BASE+'/100/products','PUT')
    assert kwargs['body']['activity_id']=='100'

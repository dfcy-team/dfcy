import copy
import importlib.util
from pathlib import Path
from unittest.mock import Mock

import pytest
from rest_framework.exceptions import ValidationError

from apps.discounts import provider as candidate


def source():
    return {'id':'100','status':'ONGOING','product_level':'VARIATION','products':[
        {'id':'1','quantity_limit':-1,'quantity_per_user':-1,'skus':[
            {'id':'2','quantity_limit':17,'quantity_per_user':3},
            {'id':'3','quantity_limit':-1,'quantity_per_user':-1}]}]}


def target(sku='2'):
    return {'op':'price','external_id':'100','product_id':'1','sku_id':sku,
            'kind':'FIXED_PRICE','product_level':'VARIATION',
            'before':{'price':'329'},'after':{'price':'330'}}


def adapter(data=None):
    obj=candidate.DiscountAdapter(None,'tiktok')
    data=source() if data is None else data
    obj.call=Mock(side_effect=lambda path,method='GET',**kwargs:copy.deepcopy(data) if method=='GET' else {})
    return obj


@pytest.mark.parametrize('single',[False,True])
def test_price_only_preserves_positive_and_unlimited_current_limits(single):
    obj=adapter()
    (obj.write if single else lambda t:obj.write_prices([t]))(target())
    assert len(obj.call.call_args_list)==2
    read,write=obj.call.call_args_list
    assert read.args==(candidate.TK_BASE+'/100',)
    assert write.args==(candidate.TK_BASE+'/100/products','PUT')
    assert write.kwargs['body']=={'activity_id':'100','products':[
        {'id':'1','quantity_limit':-1,'quantity_per_user':-1,'skus':[
            {'id':'2','activity_price_amount':'330','quantity_limit':17,'quantity_per_user':3}]}]}


def test_chunk_reads_limits_once_and_does_not_include_unselected_skus():
    obj=adapter();obj.write_prices([target('2'),target('3')])
    assert len(obj.call.call_args_list)==2
    products=obj.call.call_args.kwargs['body']['products']
    assert len(products)==1 and len(products[0]['skus'])==2
    assert products[0]['skus'][1]['quantity_limit']==-1
    assert products[0]['skus'][1]['quantity_per_user']==-1


@pytest.mark.parametrize('level',['product','sku'])
@pytest.mark.parametrize('field',['quantity_limit','quantity_per_user'])
@pytest.mark.parametrize('value',[None,0,100,True,'-1'])
def test_incomplete_or_invalid_limits_never_default_to_unlimited_or_send_put(level,field,value):
    data=source();row=data['products'][0] if level=='product' else data['products'][0]['skus'][0]
    row[field]=value
    obj=adapter(data)
    with pytest.raises(ValidationError):obj.write_prices([target()])
    assert len(obj.call.call_args_list)==1


@pytest.mark.parametrize('change',['activity','product','sku','duplicate_product','duplicate_sku'])
def test_source_identity_failures_do_not_send_put(change):
    data=source()
    if change=='activity':data['id']='101'
    elif change=='product':data['products'][0]['id']='9'
    elif change=='sku':data['products'][0]['skus'][0]['id']='9'
    elif change=='duplicate_product':data['products'].append(copy.deepcopy(data['products'][0]))
    else:data['products'][0]['skus'].append(copy.deepcopy(data['products'][0]['skus'][0]))
    obj=adapter(data)
    with pytest.raises(ValidationError):obj.write_prices([target()])
    assert len(obj.call.call_args_list)==1


def test_product_scope_preserves_existing_limits_and_price_level():
    data=source();data['product_level']='PRODUCT';data['products'][0].update(quantity_limit=9,quantity_per_user=2,skus=[])
    obj=adapter(data);t=target();t['product_level']='PRODUCT';t['sku_id']='0'
    obj.write_prices([t]);row=obj.call.call_args.kwargs['body']['products'][0]
    assert row=={'id':'1','activity_price_amount':'330','quantity_limit':9,'quantity_per_user':2}


def test_explicit_purchase_limit_is_retained_instead_of_silently_replaced():
    obj=adapter();t=target();t['after']['purchase_limit']=5
    obj.write_prices([t]);sku=obj.call.call_args.kwargs['body']['products'][0]['skus'][0]
    assert sku['quantity_per_user']==5 and sku['quantity_limit']==17

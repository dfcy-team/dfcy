from datetime import timedelta
from unittest.mock import patch
import uuid

import pytest
from django.utils import timezone
from tests.test_discount_direct import shop, setup_shop, url
from apps.discounts.models import Preview, Batch

save = url.replace('/submit/', '/draft/')
load = url.replace('/submit/', '/workspace/')


def post(client, **fields):
    return client.post(save, fields, format='json')


def new(client, rows):
    response = post(client, action='save', name='本周促销', rows=rows)
    assert response.status_code == 200, response.data
    return response.data['data']


@pytest.mark.parametrize('platform', ['shopee','tiktok','lazada'])
def test_drafts(shop,platform):
    user, store, client = shop
    store.platform.platform_type = platform
    store.platform.save()
    path = save.replace('shopee',platform)
    read = load.replace('shopee',platform)
    rows = [{}, {'store_id':store.pk,'spec1':'01','spu':'TEST','price':'','time_mode':'set','start':'2026-12-19'}]
    with patch('apps.discounts.services.queue') as queue, patch('apps.discounts.services.DiscountAdapter') as adapter:
        response=client.post(path,{'action':'save','name':'活动A','rows':rows},format='json')
        assert response.status_code==200, response.data
        meta=response.data['data']
        assert 'rows' not in meta
        data=client.get(read,{'draft':meta['id']}).data['data']
        assert data['rows']==rows
        assert not queue.called and not adapter.called and not Batch.objects.exists()
        assert client.post(url.replace('shopee',platform),dict(preview_id=meta['id'],request_id=str(uuid.uuid4())),format='json').status_code==400
        assert not queue.called and not adapter.called


def test_owner_expiry_and_version(shop):
    user, store, client = shop
    version=new(client,[{'spec1':'01'}])
    ref=dict(id=version['id'],revision=version['revision'])
    other=type(user).objects.create_user(username='other',tenant=user.tenant,is_superuser=True,user_type='internal')
    client.force_authenticate(other)
    assert client.get(load,{'draft':'list'}).data['data']['rows']==[]
    assert client.get(load,{'draft':ref['id']}).status_code==400
    assert post(client,action='delete',**ref).status_code==400
    client.force_authenticate(user)
    assert client.get(load.replace('shopee','tiktok'),{'draft':ref['id']}).status_code==400
    assert post(client,action='save',rows=[{'spec1':'02'}],name='A',**ref).status_code==200
    assert post(client,action='save',rows=[{'spec1':'03'}],name='A',**ref).status_code==409
    assert post(client,action='delete',**ref).status_code==409
    assert client.get(load,{'draft':ref['id']}).data['data']['rows'][0]['spec1']=='02'
    copy=new(client,[{'spec1':'02'}])
    assert post(client,action='delete',id=copy['id'],revision=copy['revision']).status_code==200
    Preview.objects.filter(pk=ref['id']).update(expires_at=timezone.now()-timedelta(seconds=1))
    assert not client.get(load,{'draft':'list'}).data['data']['rows']
    assert client.get(load,{'draft':ref['id']}).status_code==400


@pytest.mark.parametrize('rows', [[],[{}]*201,[{'store_id':888888}],[{'sku_id':5}],[{'price':{}}],[{'activity_ids':[1]}]])
def test_reject(shop,rows):
    assert post(shop[2],action='save',rows=rows,name='A').status_code in (400,403)
    assert not Preview.objects.exists() and not Batch.objects.exists()


@pytest.mark.parametrize('result,edited,remaining',[('failed',False,1),('partial',False,1),('uncertain',False,1),('succeeded',True,1),('succeeded',False,0)])
def test_finish(shop,result,edited,remaining):
    client, data=setup_shop(shop)
    rows=[{},{},data['configs'][0]]
    meta=new(client,rows)
    ref={'id':meta['id'],'revision':meta['revision']}
    data['draft']=ref
    with patch('apps.discounts.services.queue'):
        response=client.post(url,data,format='json')
        assert response.status_code==202,response.data
        assert client.post(url,data,format='json').status_code==202
    if edited:
        assert post(client,action='save',name='A',rows=[{'spu':'other'}],**ref).status_code==200
    Batch.objects.update(source='quick',status=result)
    assert len(client.get(load,{'draft':'list'}).data['data']['rows'])==remaining
    assert client.get(load,{'draft':meta['id']}).status_code==(200 if remaining else 400)

def test_success_cleanup_and_expiry(shop,django_capture_on_commit_callbacks):
    client,data=setup_shop(shop)
    expired=new(client,[{'spu':'old'}])
    Preview.objects.filter(pk=expired['id']).update(expires_at=timezone.now()-timedelta(days=2))
    meta=new(client,[{},{},data['configs'][0]])
    ref={'id':meta['id'],'revision':meta['revision']}
    data['draft']=ref
    with patch('apps.discounts.services.queue'):
        assert client.post(url,data,format='json').status_code==202
    Batch.objects.update(source='quick',status='succeeded')
    with django_capture_on_commit_callbacks(execute=True):
        new(client,[{'spu':'new'}])
    assert Preview.objects.filter(source='sheet_draft').count()==1
    assert Preview.objects.filter(source='record').count()==1


def test_tampered_binding_rolled_back(shop):
    client,data=setup_shop(shop)
    meta=new(client,[{},{},dict(data['configs'][0],price='12')])
    data['draft']={'id':meta['id'],'revision':meta['revision']}
    with patch('apps.discounts.services.queue') as queue:
        assert client.post(url,data,format='json').status_code==409
        assert not Batch.objects.exists() and not queue.called


def test_limit_and_read_scope(shop):
    client,data=setup_shop(shop)
    rows=[{'spu':'ABC','spec1':'01','store_id':shop[1].pk} for _ in range(200)]
    ref=new(client,rows)
    assert len(client.get(load,{'draft':ref['id']}).data['data']['rows'])==200
    from rest_framework.exceptions import PermissionDenied
    with patch('apps.discounts.drafts.require_stores',side_effect=PermissionDenied()):
        assert client.get(load,{'draft':ref['id']}).status_code==403
        assert post(client,action='save',name='test',rows=rows).status_code==403

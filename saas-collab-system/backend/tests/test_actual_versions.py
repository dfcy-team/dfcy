import json
from unittest.mock import patch

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile

from apps.finance.warehouse_bill_uploads import process_job
from apps.finance.warehouse_fee_models import WarehouseBillUpload, WarehouseFee
from tests.test_actual_fee_v15 import actual
from tests.test_sales_management import create_order
from tests.test_warehouse_bill_uploads import context, URL, workbook

pytestmark = pytest.mark.django_db


def replacement(context, first, *, name='2026年9月菲律宾修订.xlsx', explicit=True):
    book = workbook({'订单明细': [['订单号','金额'],['EXTRA',2],['ORDER001',5]],
                     '结算单': [['项目','金额'],['处理费',7],['仓租',0],['其他应收',0],['总额',7]]})
    options = dict(first.overrides)
    options['format_config']['sheets'][1]['skip_zero'] = True
    if explicit:
        options['previous_upload'] = str(first.pk)
    with patch('apps.finance.warehouse_bill_uploads.enqueue'):
        result = context[0].post(URL,dict(file=SimpleUploadedFile(name,book),options=json.dumps(options)),format='multipart')
    assert result.status_code == 202, result.data
    job = WarehouseBillUpload.objects.get(pk=result.data['data']['id'])
    process_job(str(job.pk),job.version,'parse')
    job.refresh_from_db()
    return job


@pytest.mark.parametrize('outcome', ['adopt','reject','stale','automatic'])
def test_updated_workbook_moves_rows_and_retains_registered_costs(context, outcome):
    client,user,store,_ = context
    order = create_order(user.tenant,store,'additional')
    order.external_order_id='EXTRA'
    order.save()
    first = actual(context)
    old_url = URL+str(first.pk)+'/'
    assert client.post(old_url,dict(operation='register',version=first.version,rows=[1,2],
                         coverage_confirmed=True),format='json').status_code==200
    first.refresh_from_db()
    new = replacement(context,first,name=first.file_name,explicit=False) if outcome=='automatic' else replacement(context,first)
    assert new.status=='review',new.error
    rev = new.revisions.get()
    assert rev.counts == {'added':1,'correction':1,'removed':1}
    url=URL+str(new.pk)+'/'
    decision=dict(operation='reject_revision' if outcome=='reject' else 'adopt_revision',
                  version=new.version,revision=rev.pk,reason='仓库发送修订版')
    if outcome=='stale':
        WarehouseBillUpload.objects.filter(pk=first.pk).update(version=first.version+1)
        assert client.post(url,decision,format='json').status_code==400
        assert not new.rows.exists()
        return
    result=client.post(url,decision,format='json')
    assert result.status_code==200,result.data
    first.refresh_from_db()
    new.refresh_from_db()
    assert WarehouseFee.objects.count()==2
    if outcome=='reject':
        assert first.status=='ready' and new.status=='rejected' and not new.rows.exists()
        return
    assert first.status=='superseded' and first.rows.count()==2
    assert new.rows.get(number=1).status=='valid'
    assert new.rows.get(number=2).fee_id==first.rows.get(number=1).fee_id
    assert new.rows.filter(status='error',fee__isnull=False).count()==2
    assert client.post(url,decision,format='json').status_code==400
    assert client.post(old_url,dict(operation='register',version=first.version,rows=[1],
                coverage_confirmed=True),format='json').status_code==400
    assert client.post(url,dict(operation='register',version=new.version,rows=[1],
                coverage_confirmed=True),format='json').status_code==200
    assert sum(WarehouseFee.objects.values_list('amount',flat=True))==12

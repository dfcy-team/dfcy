from tests.test_order_registrations import context, grant, pytest, SimpleUploadedFile, Image, io, StateConflict, ValidationError
from apps.sales_management.registration_services import partial_draft, change_media, registration_action, scoped, representation

pytestmark = pytest.mark.django_db

def test_media(context):
    user, other, store, *_ = context
    grant(user,'finance.gcash.sensitive')
    data = dict(payload=dict(type='commission', currency='PHP', note='test', amount='', paid_at=''),idempotency_key='test-draft')
    row = partial_draft(user,data)
    assert not scoped(other,'gcash').filter(pk=row.pk).exists()
    def media(row, action, group, color=None, image_id=None):
        f=None
        if color:
            buf=io.BytesIO()
            Image.new('RGB',(8,8),color).save(buf,'WEBP')
            f=SimpleUploadedFile('test.webp',buf.getvalue())
        return change_media(user,row.pk,dict(media_action=action,version=row.version,group=group,image_id=image_id),f)
    row=media(row,'add','note','red')
    assert not representation(row,user)['evidence_count']
    data['payload'].update(amount='30',paid_at='2026-10-01')
    row=partial_draft(user,dict(data,resume=row.pk,version=row.version,store_id=store.pk,finish=True,idempotency_key='new-key'))
    with pytest.raises(ValidationError):
        registration_action(user,'gcash',row.pk,'register',expected_version=row.version)
    row=media(row,'add','payment','blue')
    pk=representation(row,user)['evidence'][0]['id']
    row=registration_action(user,'gcash',row.pk,'register',expected_version=row.version)
    with pytest.raises(ValidationError):
        media(row,'remove','payment',image_id=pk)
    row=media(row,'replace','payment','green',pk)
    from apps.sales_management.registration_services import check_registered_images
    with pytest.raises(StateConflict):
        check_registered_images(user, [row.evidence.get(pk=pk).sha256])
    check_registered_images(user, [row.evidence.order_by('pk').first().sha256])
    assert row.status=='registered' and row.evidence.count()==3 and representation(row,user)['evidence_count']==1


def test_partial_api(context):
    from tests.test_sales_management import client_for
    user, other, store, *_ = context
    grant(user,'finance.gcash.sensitive')
    api=client_for(user)
    url='/api/internal/commerce/registrations/gcash/'
    req=dict(partial=True,has_images=True,idempotency_key='empty-fields',payload=dict(type='refund',amount='',currency='PHP',paid_at=''))
    row=api.post(url,req,format='json').json()['data']
    assert row['status']=='draft'
    path=url+str(row['id'])+'/'
    assert client_for(other).get(path).status_code in (403,404)
    assert api.get(url,dict(overview='1',status='draft')).json()['data']['gcash_drafts']==1
    from tests.test_order_registrations import screenshot
    r=api.post(path+'evidence/',dict(file=screenshot(),media_action='add',group='note',version=row['version']),format='multipart')
    assert r.status_code==200
    updated=r.json()['data']
    assert len(updated['note_images'])==1 and not updated['evidence_count']
    assert api.post(path+'register/',dict(version=updated['version']),format='json').status_code==400
    image_id=updated['note_images'][0]['id']
    assert api.post(path+'evidence/',dict(image_id=image_id,media_action='remove',group='note',version=updated['version']),format='multipart').status_code==200
    assert api.get(path+'evidence/'+str(image_id)+'/').status_code==404

def test_drawer_atomic_save_and_register(context):
    import json
    from tests.test_sales_management import client_for
    from tests.test_order_registrations import screenshot, gcash
    user, _, store, order, _ = context
    grant(user,'finance.gcash.sensitive')
    api=client_for(user)
    row=gcash(context)
    path=f'/api/internal/commerce/registrations/gcash/{row.pk}/'
    data=dict(version=row.version,store_id=row.store_id,number=order.external_order_id,
              payload=dict(row.payload,amount='19'),operation='register',changes=[dict(group='note',media_action='add')])
    def send(file=None):
        return api.patch(path,dict(drawer=json.dumps(data),**({'image0':file} if file else {})),format='multipart')
    assert send(screenshot()).status_code==400
    row.refresh_from_db()
    assert row.status=='draft' and row.version==data['version'] and row.evidence.count()==0
    data['changes'][0]['group']='payment'
    result=send(screenshot())
    assert result.status_code==200,result.content[:160]
    paid=result.json()['data']
    assert paid['status']=='registered' and paid['evidence_count']==1
    assert send().status_code==409
    data.update(operation='correct',version=paid['version'],reason='recheck',changes=[dict(group='payment',media_action='remove',image_id=paid['evidence'][0]['id'])])
    data['payload']['amount']='29'
    assert send().status_code==400
    row.refresh_from_db()
    assert row.version==paid['version'] and row.payload['amount']==paid['payload']['amount']
    data['changes'][0]['media_action']='replace'
    assert send(screenshot('blue')).status_code==200
    row.refresh_from_db()
    assert row.status=='registered' and row.evidence.count()==2

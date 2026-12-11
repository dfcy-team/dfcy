import json
import pytest
from apps.discounts import provider
from apps.integrations import net_guard
from tests.test_tiktok_discount_signing import install

@pytest.mark.parametrize('request_id,exposed',[
 ('20261209000000ABCDEF001122334455',True),
 ('FAKE_TOKEN',False),('https://example.invalid/?sign=FAKE_SIGNATURE',False),
 ('20261209000000ABCDEF\nFAKE_TOKEN',False),(None,False),
])
def test_only_platform_trace_format_is_exposed(monkeypatch,settings,request_id,exposed):
 adapter,_=install(monkeypatch,settings,'FAKE_SECRET')
 monkeypatch.setattr(provider,'PlatformHttpClient',net_guard.PlatformHttpClient)
 monkeypatch.setattr(net_guard,'assert_host_allowed',lambda value:None)
 response=net_guard.HttpResponse(400,{},json.dumps({'code':36009004,'message':'products is required','request_id':request_id}))
 monkeypatch.setattr(provider,'gateway_transport',lambda *args,**kwargs:response)
 with pytest.raises(provider.PlatformFailure) as caught:
  adapter.call(provider.TK_BASE+'/100/products','PUT',body={'products':[]},write=True)
 message=str(caught.value)
 assert ('request_id=' in message)==exposed
 assert all(x not in message for x in ['FAKE_TOKEN','FAKE_SECRET','FAKE_SIGNATURE','https://'])

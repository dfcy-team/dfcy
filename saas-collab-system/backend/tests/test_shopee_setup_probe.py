from types import SimpleNamespace
from unittest.mock import patch
import pytest
from django.test import RequestFactory
from apps.integrations import shopee_order_push_views as views


@pytest.mark.parametrize('started,enabled,body,expected',[
 (1000,False,b'{"test":true}',True),
 (700,False,b'{"code":0}',True),
 (699,False,b'{"code":0}',False),
 (1001,False,b'{"code":0}',False),
 (True,False,b'{"code":0}',False),
 ('1000',False,b'{"code":0}',False),
 (None,False,b'{"code":0}',False),
 (1000,True,b'{"code":0}',False),
 (1000,None,b'{"code":0}',False),
 (1000,False,b'{"code":3}',False),
 (1000,False,b'{"code":4}',False),
 (1000,False,b'{"code":29}',False),
 (1000,False,b'{}',False),
 (1000,False,b'[]',False),
 (1000,False,b'invalid',False),
 (1000,False,b'{' + b' ' * 2048 + b'}',False),
])
def test_setup_probe_is_short_lived_and_never_swallows_subscribed_events(started,enabled,body,expected):
 with patch.object(views.timezone,'now') as now:
  now.return_value.timestamp.return_value=1000
  assert views._is_verification_probe(body,{'callback_verification_started_at':started,'order_push_enabled':enabled}) is expected


@pytest.mark.parametrize('signature,status',[(True,204),(False,401)])
def test_signed_setup_acknowledgement_never_creates_business_data(signature,status):
 config=SimpleNamespace(platform_config={'aftersales_push_enabled':True,'order_push_enabled':False,
  'callback_verification_started_at':1000,'order_push_callback_url':'https://example.invalid/callback','push_secret_reference':'test-reference'},credential_id='api-reference')
 with patch.object(views.PlatformIntegrationConfig.objects,'filter') as query, \
      patch.object(views,'marketplace_authorization_api_type',return_value='marketplace'), \
      patch.object(views,'get_custody_backend'), \
      patch.object(views,'verify_signature',return_value=signature), \
      patch.object(views.timezone,'now') as now, \
      patch.object(views.WebhookEvent.objects,'get_or_create') as persist, \
      patch.object(views,'archive_webhook_payload') as archive:
  query.return_value.first.return_value=config
  now.return_value.timestamp.return_value=1000
  request=RequestFactory().post('/callback',data='{"test":true}',content_type='application/json')
  assert views.receive(request,4).status_code==status
  persist.assert_not_called();archive.assert_not_called()

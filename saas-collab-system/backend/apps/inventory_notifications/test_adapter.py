from django.test import override_settings, SimpleTestCase
from unittest import TestCase
from unittest.mock import patch,MagicMock
from types import SimpleNamespace
from .feishu_adapter import send_delivery

@override_settings(INVENTORY_REMINDERS_ENABLED=True)
class FeishuAdapterTests(SimpleTestCase):
    def test_frozen_country_and_stable_message_key(self):
        item=SimpleNamespace(report_id='report-one',recipient_id=7,recipient=SimpleNamespace(tenant_id=2,pk=7),report=SimpleNamespace(payload={'country_codes':['MY'],'sku_count':3,'on_hand':12,'data_as_of':'2026-12-04'},reminder=SimpleNamespace(country_codes=['PH'])))
        with patch('apps.integrations.models.FeishuConnection.objects') as connections,patch('apps.integrations.models.FeishuIdentity.objects') as identities,patch('apps.integrations.feishu_delivery.FeishuMessageService') as service,patch('apps.integrations.feishu_delivery.card',side_effect=lambda title,text,path:{'text':text,'path':path}):
            connections.filter.return_value.first.return_value=SimpleNamespace(app_id='app')
            identities.filter.return_value.first.return_value=SimpleNamespace(open_id='open')
            service.return_value.send.return_value='message'
            from .feishu_adapter import resolve_target
            item.provider_target_digest=resolve_target(item)[2]
            send_delivery(item,'title','/inventory/reminder-reports/report-one')
            send_delivery(item,'title','/inventory/reminder-reports/report-one')
            args=service.return_value.send.call_args.args
            self.assertIn('MY',args[3]['text']);self.assertNotIn('PH',args[3]['text'])
            self.assertEqual(args[4],'inventory-reminder:report-one:7:feishu')
            self.assertEqual(service.return_value.send.call_args_list[0],service.return_value.send.call_args_list[1])
    def test_unbound_identity_cannot_send(self):
        item=SimpleNamespace(recipient=SimpleNamespace(tenant_id=2,pk=7))
        with patch('apps.integrations.models.FeishuConnection.objects') as connections,patch('apps.integrations.models.FeishuIdentity.objects') as identities,patch('apps.integrations.feishu_delivery.FeishuMessageService') as service:
            connections.filter.return_value.first.return_value=None
            identities.filter.return_value.first.return_value=None
            with self.assertRaises(Exception):send_delivery(item,'title','/report')
            service.assert_not_called()

class SnapshotProjectionTests(TestCase):
    def test_shared_report_excludes_receipt_details(self):
        from .services import report_payload
        row={'country_code':'MY','sku_id':1,'sku_code':'S','legacy_sku_code':'O','product_name':'P','on_hand':4,'age':{'average_days':10,'oldest_days':10},'turnover':{'status':'no_sales','days':None},'receipt_private':'not-shared'}
        result=report_payload({'rows':[row]},['MY'])
        self.assertEqual(result['sku_count'],1)
        self.assertNotIn('receipt_private',result['rows'][0]);self.assertNotIn('age',result['rows'][0])

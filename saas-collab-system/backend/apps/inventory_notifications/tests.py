from unittest import TestCase
from unittest.mock import patch
from types import SimpleNamespace
from .services import report_payload,may_read
class PayloadTests(TestCase):
    def test_filters_and_country_sku_count(self):
        rows=[{'country_code':'PH','sku_id':1,'on_hand':2,'turnover':{'status':'no_sales'}},{'country_code':'PH','sku_id':1,'on_hand':3,'turnover':{'status':'no_sales'}},{'country_code':'TH','sku_id':2,'on_hand':4,'turnover':{'status':'no_sales'}},{'country_code':'PH','sku_id':3,'on_hand':0,'turnover':{'status':'no_sales'}},{'country_code':'PH','sku_id':4,'on_hand':8,'turnover':{'status':'available'}}]
        with patch('apps.sales_management.inventory_age_turnover._filtered',side_effect=lambda r,p:r['turnover']['status']=='no_sales'):
            result=report_payload({'rows':rows},['PH'])
        self.assertEqual((result['sku_count'],result['row_count'],result['on_hand']),(1,2,5))
        result['rows'][0]['on_hand']=100
        self.assertEqual(rows[0]['on_hand'],2)
    def test_cross_tenant_denied_even_manager(self):
        user=SimpleNamespace(is_authenticated=True,is_active=True,user_type='internal',tenant_id=2,pk=1)
        report=SimpleNamespace(reminder=SimpleNamespace(tenant_id=1))
        self.assertFalse(may_read(user,report,True))

from django.test import TestCase as DBTestCase
from django.contrib.auth import get_user_model
from django.utils import timezone
from rest_framework.test import APIRequestFactory,force_authenticate
from apps.tenants.models import Tenant,Department
from apps.accounts.models import InternalUserProfile
from .models import Reminder,Report,Delivery
from .services import prepare,deliver
from .api import ReportView
class IntegrationTests(DBTestCase):
    def setUp(self):
        self.tenant=Tenant.objects.create(name='T',code='t')
        self.creator=get_user_model().objects.create(username='creator',tenant=self.tenant,user_type='internal',is_active=True)
        self.recipient=get_user_model().objects.create(username='recipient',tenant=self.tenant,user_type='internal',is_active=True)
        # Source report generation requires typed menu grants for its creator.
        # Recipients intentionally receive no menu or management grants.
        from tests.test_sales_management import grant
        from apps.permissions.models import Permission
        for code in ('menu.sales_management.inventory_age_turnover.view', 'menu.inventory.settings.view'):
            grant(self.creator, code)
            Permission.objects.filter(code=code).update(permission_type=Permission.PermissionType.MENU)
        grant(self.creator, 'inventory.settings.manage')
        department=Department.objects.create(tenant=self.tenant,name='Ops')
        InternalUserProfile.objects.update_or_create(user=self.recipient,defaults={'tenant':self.tenant,'department':department})
        self.rule=Reminder.objects.create(tenant=self.tenant,creator=self.creator,enabled=True,next_run_at=timezone.now(),internal_enabled=True)
        self.rule.recipients.add(self.recipient)
        self.payload={'rows':[{'country_code':'PH','sku_id':1,'on_hand':2,'turnover':{'status':'no_sales'}}]}
    def report(self):
        with patch('apps.sales_management.inventory_age_turnover.check_user_permission',return_value=True),patch('apps.sales_management.inventory_age_turnover._get_report_cache') as cache,patch('apps.sales_management.inventory_age_turnover._is_stale',return_value=False),patch('apps.sales_management.inventory_age_turnover._filtered',return_value=True):
            cache.return_value.get.return_value=self.payload
            return prepare(self.rule.pk)
    def test_slot_and_event_once(self):
        report=self.report();self.assertIsNone(prepare(self.rule.pk));delivery=report.delivery_set.get()
        with patch('apps.permissions.services.check_user_permission',return_value=True):
            deliver(delivery.pk);deliver(delivery.pk)
        from apps.issue_tracking.models import Issue
        self.assertEqual(Issue.objects.count(),1)
        from apps.issue_tracking.models import Notification
        self.assertEqual(Notification.objects.filter(action='assigned',recipient=self.recipient).count(),1)
        self.assertEqual(Report.objects.count(),1)
    def test_recipient_without_menu_and_revoke(self):
        report=self.report();self.assertTrue(may_read(self.recipient,report))
        self.rule.recipients.clear();self.assertFalse(may_read(self.recipient,report))
    def test_disabled_pending_does_not_send(self):
        report=self.report();self.rule.enabled=False;self.rule.save()
        with patch('apps.permissions.services.check_user_permission',return_value=True):
            self.assertEqual(deliver(report.delivery_set.get().pk),'cancelled')
    def test_failure_retry_pending(self):
        self.rule.internal_enabled=False;self.rule.feishu_enabled=True;self.rule.save();report=self.report();delivery=report.delivery_set.get()
        def failed(*args):raise ValueError('failed')
        with patch('apps.permissions.services.check_user_permission',return_value=True):
            self.assertEqual(deliver(delivery.pk,failed),'pending')
            delivery.refresh_from_db();self.assertEqual(delivery.state,'pending')
            deliver(delivery.pk,lambda *args:None)
        delivery.refresh_from_db();self.assertEqual(delivery.state,'sent')
    def test_report_api_recipient_and_cross_tenant(self):
        report=self.report();factory=APIRequestFactory()
        def read(user):
            request=factory.get('/reports/');force_authenticate(request,user=user)
            with patch('apps.inventory_notifications.api.manager',return_value=False):return ReportView.as_view()(request,report_id=report.pk)
        self.assertEqual(read(self.recipient).status_code,200)
        other=Tenant.objects.create(name='Other',code='other');outsider=get_user_model().objects.create(username='other',tenant=other,is_active=True,user_type='internal')
        self.assertEqual(read(outsider).status_code,403)

    def test_cold_cache_enqueues_refresh(self):
        with patch('apps.sales_management.inventory_age_turnover.check_user_permission',return_value=True),patch('apps.sales_management.inventory_age_turnover._get_report_cache') as cache,patch('apps.sales_management.inventory_age_turnover._register_scope') as register,patch('apps.sales_management.inventory_age_schedule.refresh_inventory_age_snapshot.apply_async') as enqueue:
            cache.return_value.get.return_value=None
            with self.captureOnCommitCallbacks(execute=True):self.assertIsNone(prepare(self.rule.pk))
            register.assert_called_once();enqueue.assert_called_once()
        self.rule.refresh_from_db();self.assertIsNotNone(self.rule.next_retry_at)
    def test_existing_slot_advances_and_no_duplicate(self):
        from datetime import timedelta
        slot=self.rule.next_run_at
        Report.objects.create(reminder=self.rule,scheduled_at=slot,payload={},recipient_ids=[])
        now=slot+timedelta(hours=49)
        prepare(self.rule.pk,now)
        self.rule.refresh_from_db();self.assertEqual(self.rule.next_run_at,slot+timedelta(hours=72));self.assertEqual(Report.objects.count(),1)
    def test_manager_does_not_bypass_and_csv_revoked(self):
        report=self.report();self.assertFalse(may_read(self.creator,report,True))
        factory=APIRequestFactory();request=factory.get('/reports/',{'export':'csv'});force_authenticate(request,user=self.recipient)
        self.rule.recipients.clear();self.assertEqual(ReportView.as_view()(request,report_id=report.pk).status_code,403)
    def test_feishu_stops_after_three_attempts(self):
        self.rule.internal_enabled=False;self.rule.feishu_enabled=True;self.rule.save();report=self.report();delivery=report.delivery_set.get()
        def failed(*args):raise ValueError('failed')
        with patch('apps.permissions.services.check_user_permission',return_value=True):
            for _ in range(4):deliver(delivery.pk,failed)
        delivery.refresh_from_db();self.assertEqual(delivery.attempts,3);self.assertEqual(delivery.state,'failed')
    def test_feishu_stops_after_uuid_window(self):
        from datetime import timedelta
        self.rule.internal_enabled=False;self.rule.feishu_enabled=True;self.rule.save();report=self.report();delivery=report.delivery_set.get();delivery.first_attempt_at=timezone.now()-timedelta(minutes=46);delivery.attempts=1;delivery.save()
        adapter=__import__('unittest').mock.Mock()
        self.assertEqual(deliver(delivery.pk,adapter),'failed');adapter.assert_not_called()

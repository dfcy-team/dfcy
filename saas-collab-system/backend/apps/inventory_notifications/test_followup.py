from django.test import TestCase
from django.contrib.auth import get_user_model
from django.utils import timezone
from datetime import timedelta
from rest_framework.test import APIRequestFactory,force_authenticate
from apps.tenants.models import Tenant,Department
from apps.accounts.models import InternalUserProfile
from apps.products.models import ProductSPU,ProductSKU
from apps.issue_tracking.models import Issue,Event,Notification
from apps.issue_tracking.views import IssueViewSet
from .models import Reminder,Report,ReportSPUCase
from .followup import ReportIssuesView

class SPUFollowupTests(TestCase):
    def setUp(self):
        self.factory=APIRequestFactory();self.tenant=Tenant.objects.create(name='库存测试',code='spuf')
        self.creator=get_user_model().objects.create(username='initiator',tenant=self.tenant,user_type='internal',full_name='发起人')
        self.assignee=get_user_model().objects.create(username='handler',tenant=self.tenant,user_type='internal',full_name='处理人')
        self.outsider=get_user_model().objects.create(username='other',tenant=self.tenant,user_type='internal')
        self.department=Department.objects.create(tenant=self.tenant,name='运营')
        InternalUserProfile.objects.update_or_create(user=self.assignee,defaults={'tenant':self.tenant,'department':self.department})
        self.spu=ProductSPU.objects.create(tenant=self.tenant,spu_code='SPU1',legacy_spu_code='OLD-SPU',product_name='收纳盒')
        self.sku=ProductSKU.objects.create(tenant=self.tenant,spu=self.spu,sku_code='SKU1')
        self.rule=Reminder.objects.create(tenant=self.tenant,creator=self.creator,next_run_at=timezone.now())
        self.rule.recipients.add(self.creator,self.outsider)
        rows=[{'country_code':'MY','sku_id':self.sku.pk,'sku_code':'SKU1','on_hand':2,'warehouse_name':'一仓'}, {'country_code':'MY','sku_id':self.sku.pk,'sku_code':'SKU1','on_hand':3,'warehouse_name':'二仓'},{'country_code':'PH','sku_id':self.sku.pk,'sku_code':'SKU1','on_hand':7}, {'country_code':'MY','sku_id':9999999,'sku_code':'unmapped','on_hand':1}]
        self.report=Report.objects.create(reminder=self.rule,scheduled_at=timezone.now(),recipient_ids=[self.creator.pk,self.outsider.pk],payload={'rows':rows})
        self.key='MY:'+str(self.spu.pk)
        self.data={'group_keys':[self.key],'assignee_id':self.assignee.pk,'plan':'先组合促销，每日反馈进度','due_at':(timezone.now()+timedelta(days=7)).isoformat()}
    def call(self,method='get',user=None,data=None):
        request=getattr(self.factory,method)('/',data,format='json');force_authenticate(request,user=user or self.creator)
        return ReportIssuesView.as_view()(request,report_id=self.report.pk)
    def create_case(self):
        response=self.call('post',data=self.data);self.assertEqual(response.status_code,200,response.data)
        return ReportSPUCase.objects.get().issue
    def action(self,user,issue,action):
        request=self.factory.post('/',{'action':action,'content':'库存处理进度说明'},format='json');force_authenticate(request,user=user)
        return IssueViewSet.as_view({'post':'actions'})(request,pk=issue.pk)
    def test_groups_country_warehouse_dedup(self):
        response=self.call();self.assertEqual(response.status_code,200)
        groups={g['key']:g for g in response.data['data']['groups']};self.assertEqual(groups[self.key]['sku_count'],1);self.assertEqual(groups[self.key]['on_hand'],5)
        self.assertEqual(groups[self.key]['legacy_spu_code'],'OLD-SPU');self.assertEqual(len(groups),3)
        self.assertFalse(next(g for g in groups.values() if not g['spu_id'])['can_select'])
    def test_create_idempotent_plan_and_notification(self):
        issue=self.create_case();self.assertEqual(issue.creator_id,self.creator.pk);self.assertEqual(issue.assignee_id,self.assignee.pk)
        self.assertIn(self.data['plan'],issue.description);self.assertEqual(Notification.objects.filter(issue=issue).count(),1)
        r=self.call('post',data=self.data);self.assertEqual(r.data['data']['existing_count'],1);self.assertEqual(ReportSPUCase.objects.count(),1)
    def test_no_extra_source_menu_required(self):
        self.assertFalse(self.creator.is_superuser);self.create_case()
    def test_invalid_group_and_assignee_no_writes(self):
        other=Tenant.objects.create(name='外部租户',code='other-spuf');u=get_user_model().objects.create(username='cross',tenant=other,user_type='internal')
        self.assertEqual(self.call('post',data={**self.data,'assignee_id':u.pk}).status_code,400)
        self.assertEqual(self.call('post',data={**self.data,'group_keys':['MY:9999999']}).status_code,400)
        self.assertEqual(Issue.objects.count(),0)
    def test_invalid_plan_date_and_bulk_no_writes(self):
        for data in [{**self.data,'plan':''},{**self.data,'due_at':'2020-01-01T00:00:00Z'},{**self.data,'group_keys':[self.key]*101}]:self.assertEqual(self.call('post',data=data).status_code,400)
        self.assertEqual(Issue.objects.count(),0)
    def test_revoke_report_recipient(self):
        self.rule.recipients.remove(self.creator);self.assertEqual(self.call().status_code,403);self.assertEqual(self.call('post',data=self.data).status_code,403)
    def test_existing_issue_not_visible_to_nonparticipant(self):
        self.create_case();r=self.call(user=self.outsider)
        g=next(x for x in r.data['data']['groups'] if x['key']==self.key);self.assertIsNone(g['issue']);self.assertFalse(g['can_select'])
        self.assertEqual(self.call('post',user=self.outsider,data=self.data).status_code,400)
    def test_assignee_feedback_creator_details_and_close(self):
        issue=self.create_case();r=self.action(self.assignee,issue,'feedback');self.assertEqual(r.status_code,200,r.data)
        issue.refresh_from_db();self.assertEqual(issue.status,'processing')
        request=self.factory.get('/');force_authenticate(request,user=self.creator);r=IssueViewSet.as_view({'get':'retrieve'})(request,pk=issue.pk)
        self.assertEqual(r.status_code,200);self.assertTrue(Event.objects.filter(issue=issue,action='feedback').exists())
        self.assertEqual(self.action(self.assignee,issue,'submit').status_code,200)
        self.assertEqual(self.action(self.creator,issue,'close').status_code,200)
        issue.refresh_from_db();self.assertEqual(issue.status,'closed')
    def test_outsider_cannot_see_or_feedback_issue(self):
        issue=self.create_case();self.assertEqual(self.action(self.outsider,issue,'feedback').status_code,404)
    def test_inactive_handler_not_selectable(self):
        self.assignee.is_active=False;self.assignee.save();self.assertEqual(self.call('post',data=self.data).status_code,400)

    def test_frozen_spu_mapping_survives_controlled_move(self):
        self.call();issue=self.create_case()
        new_spu=ProductSPU.objects.create(tenant=self.tenant,spu_code='SPU2',product_name='新整款')
        ProductSKU.objects.filter(pk=self.sku.pk).update(spu=new_spu)
        response=self.call();group=next(g for g in response.data['data']['groups'] if g['key']==self.key)
        self.assertEqual(group['issue']['id'],issue.pk);self.assertFalse(group['can_select'])
        self.assertEqual(self.call('post',data=self.data).data['data']['existing_count'],1)
        self.assertEqual(Issue.objects.count(),1)
    def test_json_array_body_is_validation_error(self):
        self.assertEqual(self.call('post',data=['invalid']).status_code,400)

    def test_settings_options_custom_user_full_name_schema(self):
        from .api import OptionsView
        self.creator.is_superuser=True
        request=self.factory.get('/');force_authenticate(request,user=self.creator)
        response=OptionsView.as_view()(request);self.assertEqual(response.status_code,200)
        user=next(r for r in response.data['data']['recipients'] if r['id']==self.assignee.pk)
        self.assertEqual(user['first_name'],self.assignee.full_name);self.assertEqual(user['last_name'],'')

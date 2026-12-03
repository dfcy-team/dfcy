import pytest
from django.test import override_settings
from rest_framework.test import APIClient
from apps.accounts.models import CustomUser
from apps.configcenter.models import SystemConfigDefinition, TenantConfigVersion
from apps.integrations.hualei_production_settings import CONFIG_KEY
from apps.integrations.production_settings import validate_runtime_config
from apps.permissions.models import DataScope, Permission, Role, UserRole
from apps.tenants.models import Tenant
URL='/api/internal/integrations/production-settings/hualei/'
pytestmark=pytest.mark.django_db
@pytest.fixture
def actors():
 tenant=Tenant.objects.create(code='hu-config-tests',name='Hu config tests');result=[]
 for name in ('creator','approver','viewer','outsider'):
  user=CustomUser.objects.create_user(username='hu-'+name,tenant=tenant,user_type='internal');role=Role.objects.create(tenant=tenant,name=name,code='hu-'+name)
  codes=['config.view','config.system.manage'] if name!='outsider' else ['config.view']
  if name in ('creator','approver'):codes+=['config.manage','config.approve','config.rollback']
  for code in codes:
   permission,_=Permission.objects.get_or_create(code=code,defaults={'name':code,'module':'config','action':code.rsplit('.',1)[-1]});role.permissions.add(permission)
  UserRole.objects.create(tenant=tenant,user=user,role=role);DataScope.objects.create(tenant=tenant,role=role,scope_type=DataScope.ScopeType.ALL)
  client=APIClient();client.force_authenticate(user=user);result.append((user,client))
 return result
@override_settings(HUALEI_WMS_CONTRACT_APPROVED=True)
def test_legacy_read_route_remains_permission_gated_and_read_only(actors):
 assert APIClient().get(URL).status_code==401;assert actors[3][1].get(URL).status_code==403
 response=actors[2][1].get(URL);assert response.status_code==200 and response.data['data']['contract_approved'] is True
 assert not SystemConfigDefinition.objects.filter(config_key=CONFIG_KEY).exists();assert not TenantConfigVersion.objects.filter(config_key=CONFIG_KEY).exists()
@pytest.mark.parametrize('method,path,data',[('post',URL,{'contract_approved':False,'change_reason':'合同批准变更'}),('post',URL+'versions/1/approve/',{'change_reason':'统一审批'}),('post',URL+'versions/1/rollback/',{'change_reason':'统一回滚'})])
def test_independent_hualei_mutation_routes_are_retired(method,path,data,actors):
 response=getattr(actors[0][1],method)(path,data,format='json');assert response.status_code==409
 assert '统一' in response.data.get('message','') or '并入' in response.data.get('message','')
 assert not TenantConfigVersion.objects.filter(config_key=CONFIG_KEY).exists()
def test_shared_runtime_schema_stays_compatible_with_older_workers():
 from django.core.exceptions import ValidationError
 from apps.integrations.production_settings_extensions import split_hualei_runtime_value
 value={'platforms':{'lazada':{},'shopee':{},'tiktok':{},'jifeng_wms':{},'best_ecapi':{},'hualei_wms':{'contract_approved':True}}}
 runtime,approved=split_hualei_runtime_value(value);assert approved is True and 'hualei_wms' not in validate_runtime_config(runtime)['platforms']
 with pytest.raises(ValidationError):validate_runtime_config(value)
 assert not SystemConfigDefinition.objects.filter(config_key=CONFIG_KEY).exists()

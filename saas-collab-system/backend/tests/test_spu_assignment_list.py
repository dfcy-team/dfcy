import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from apps.tenants.models import Tenant
from apps.accounts.models import CustomUser
from apps.products.models import ProductSPU,ProductSPUAssignment
from apps.products.serializers import ProductSPUSerializer
@pytest.mark.django_db
def test_spu_names_readonly_prefetched_no_n_plus_one():
 t=Tenant.objects.create(name='Names',code='names-test')
 u=CustomUser.objects.create_user(username='names-user',tenant=t,full_name='张三')
 a=ProductSPU.objects.create(tenant=t,spu_code='NAME-A',product_name='A')
 b=ProductSPU.objects.create(tenant=t,spu_code='NAME-B',product_name='B')
 assignment=ProductSPUAssignment.objects.create(spu=a,leader=u);assignment.owners.add(u)
 rows=list(ProductSPU.objects.filter(tenant=t).select_related('assignment__leader').prefetch_related('assignment__owners'))
 with CaptureQueriesContext(connection) as queries:
  result={r.spu_code:{'owners':ProductSPUSerializer().get_owner_names(r),'leader':ProductSPUSerializer().get_leader_name(r)} for r in rows}
 assert len(queries)==0
 assert result['NAME-A']=={'owners':['张三'],'leader':'张三'}
 assert result['NAME-B']=={'owners':[],'leader':''}
 assert ProductSPUSerializer().fields['owner_names'].read_only
 assert ProductSPUSerializer().fields['leader_name'].read_only

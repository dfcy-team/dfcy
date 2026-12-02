import pytest
from apps.supply_chain import notification_config as cfg, notifications as notify
from tests.test_supply_chain_v2_foundation import world, internal_user
from types import SimpleNamespace as NS
pytestmark=pytest.mark.django_db

def test_new_tenant_default_off_and_explicit_versioned_opt_in(world):
    actor=internal_user(world,'switch',codes=('supply.v2.view','supply.v2.manage','supply.v2.notify'))
    assert cfg.dispatch_switch(actor.tenant_id)=={'enabled':False,'version':0}
    assert notify.guard(NS(tenant_id=actor.tenant_id))=='dispatch_disabled'
    assert cfg.save_dispatch_switch(actor,{'enabled':True,'expected_version':0,'reason':'isolated acceptance'},'enable-test')=={'enabled':True,'version':1}

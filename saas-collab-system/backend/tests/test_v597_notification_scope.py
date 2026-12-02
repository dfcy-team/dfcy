from unittest.mock import Mock,patch
import pytest
from django.test import override_settings
from rest_framework.exceptions import PermissionDenied
from apps.permissions.models import DataScope
from apps.supply_chain import notification_config as cfg,inbound_notifications as inbound

@pytest.mark.parametrize('scope',['OWN','CUSTOM','ALL'])
def test_tenant_switch_scope(scope):
    with patch.object(cfg,'require_notify'),patch('apps.permissions.services.get_permission_data_scopes',return_value=[{'scope_type':getattr(DataScope.ScopeType,scope)}]):
        if scope=='ALL': cfg.require_dispatch_admin(Mock())
        else:
            with pytest.raises(PermissionDenied):cfg.require_dispatch_admin(Mock())

@pytest.mark.parametrize('global_on,tenant_on',[(False,False),(False,True),(True,False),(True,True)])
def test_effective_delivery_both_switches(global_on,tenant_on):
    with override_settings(SUPPLY_NOTIFICATION_DELIVERY_ENABLED=global_on),patch.object(cfg,'dispatch_switch',return_value={'enabled':tenant_on}),patch.object(cfg,'qualified',return_value=False):
        data=cfg.channel_data(Mock())
        assert data['dispatch_enabled']==tenant_on
        assert data['live_delivery_enabled']==(global_on and tenant_on)

@pytest.mark.parametrize('feishu_manage,todo_manage',[(False,False),(True,True),(False,True),(True,False)])
def test_only_todo_manager_sees_tenant_recipient_directory(feishu_manage,todo_manage):
    actor=Mock(tenant_id=71);row=Mock(todo_recipients={'MY':[1]})
    with patch.object(inbound.Config,'objects')as manager,patch.object(inbound,'can_manage',return_value=feishu_manage),patch.object(inbound,'can_manage_todo',return_value=todo_manage),patch.object(inbound,'recipient_options',return_value=[{'id':1,'name':'local'}])as options:
        manager.filter.return_value.first.return_value=row
        data=inbound.config_data(actor)
        manager.filter.assert_called_once_with(tenant_id=71)
        assert data['todo_recipients']==([1]if todo_manage else [])
        assert data['todo_recipient_options']==([{'id':1,'name':'local'}]if todo_manage else [])
        assert data['can_manage']==feishu_manage and data['can_manage_todo']==todo_manage
        assert options.call_count==int(todo_manage)

@pytest.mark.parametrize('global_on',[False,True])
def test_dispatch_due_reports_effective_global_gate(global_on):
    from apps.supply_chain import notifications as notify
    rows=Mock();rows.exclude.return_value=rows;rows.annotate.return_value=rows;rows.filter.return_value=rows;rows.order_by.return_value=rows
    from unittest.mock import MagicMock
    selected=MagicMock();selected.__getitem__.return_value=[Mock(tenant_id=7,pk=1)];rows.select_related.return_value=selected
    with override_settings(SUPPLY_NOTIFICATION_DELIVERY_ENABLED=global_on),patch.object(notify.NotificationOutbox,'objects',rows),patch.object(cfg,'dispatch_switch',return_value={'enabled':True}),patch.object(notify,'guard',return_value='blocked'):
        assert notify.dispatch_due(dry_run=True)['live_delivery_enabled']==global_on

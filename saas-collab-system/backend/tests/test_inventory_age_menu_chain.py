from types import SimpleNamespace

import pytest
from rest_framework.exceptions import PermissionDenied

from apps.commerce.inventory_sales import sales_windows
from apps.sales_management import inventory_age_turnover as report
from apps.sales_management import inventory_age_schedule as schedule
from tests.test_inventory_age_turnover import _reader
from tests.test_sales_management import create_scope, user_for

pytestmark = pytest.mark.django_db


def test_menu_grant_authorizes_sales_and_scheduler_when_action_checker_denies(monkeypatch):
    tenant, *_ = create_scope('age-menu-chain')
    actor = _reader(tenant, 'menu-chain-reader')
    monkeypatch.setattr(report, 'check_action_permission', lambda *args, **kwargs: False)
    country = SimpleNamespace(country_code='PH')
    assert report.check_user_permission(actor, report.MENU_PERMISSION)
    assert schedule._authorized_actor({'tenant_id': tenant.pk, 'actor_id': actor.pk}) == actor.pk
    result = sales_windows(actor, country, [], (30,), tenant_scope_permission=report.MENU_PERMISSION, include_fulfilled=True)
    assert result[30]['units_by_sku'] == {}
    assert not report.check_user_permission(actor, 'unrelated.action')


def test_no_menu_and_inactive_users_cannot_enter_sales_or_scheduler():
    tenant, *_ = create_scope('age-menu-chain-deny')
    actor = user_for(tenant, 'menu-chain-no-grant')
    country = SimpleNamespace(country_code='PH')
    assert not report.check_user_permission(actor, report.MENU_PERMISSION)
    assert schedule._authorized_actor({'tenant_id': tenant.pk, 'actor_id': actor.pk}) is None
    with pytest.raises(PermissionDenied):
        sales_windows(actor, country, [], (30,), tenant_scope_permission=report.MENU_PERMISSION, include_fulfilled=True)
    granted = _reader(tenant, 'menu-chain-inactive')
    granted.is_active = False
    granted.save(update_fields=['is_active'])
    assert not report.check_user_permission(granted, report.MENU_PERMISSION)
    assert schedule._authorized_actor({'tenant_id': tenant.pk, 'actor_id': granted.pk}) is None


"""Shared authorization for the age report and its scoped sales calculation."""
from apps.permissions.services import get_user_permission_codes

MENU_PERMISSION = 'menu.sales_management.inventory_age_turnover.view'


def has_age_report_access(actor):
    if not actor or not actor.is_active or not actor.tenant_id or actor.user_type != 'internal':
        return False
    return bool(actor.is_superuser or MENU_PERMISSION in get_user_permission_codes(actor, permission_type='menu'))

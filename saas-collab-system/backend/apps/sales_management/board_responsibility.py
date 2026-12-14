"""Restrict board reads to stores assigned to the current account."""
from django.db.models import Q
from apps.masterdata.models import StoreMaster
from apps.permissions.role_catalog import user_is_tenant_administrator


def responsible_store_ids(request):
    user = request.user
    if user.is_superuser or user_is_tenant_administrator(user):
        return None
    if not hasattr(request, "_board_responsible_store_ids"):
        request._board_responsible_store_ids = list(
            StoreMaster.objects.filter(tenant_id=user.tenant_id)
            .filter(Q(operator_id=user.pk) | Q(leader_id=user.pk))
            .order_by("pk").values_list("pk", flat=True)
        )
    return request._board_responsible_store_ids


def restrict_orders(request, orders):
    identifiers = responsible_store_ids(request)
    return orders if identifiers is None else orders.filter(store_id__in=identifiers)

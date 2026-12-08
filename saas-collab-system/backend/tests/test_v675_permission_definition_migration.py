import importlib
from types import SimpleNamespace
import pytest
from django.apps import apps
from django.db import connection
from apps.permissions.models import Permission, Role

pytestmark = pytest.mark.django_db

def test_four_definitions_register_idempotently_without_role_grants():
    migration = importlib.import_module("apps.permissions.migrations.0059_v675_inventory_discounts_definitions")
    role_links = Role.permissions.through.objects.count()
    scopes = apps.get_model("permissions", "DataScope").objects.count()
    role_rows = list(Role.objects.order_by("pk").values())
    for _ in range(2):
        migration.register(apps, SimpleNamespace(connection=connection))
    assert len(migration.DEFINITIONS) == 4
    for row in migration.DEFINITIONS:
        permission = Permission.objects.get(code=row["code"])
        assert all(getattr(permission, key) == value for key, value in row["defaults"].items())
    assert Role.permissions.through.objects.count() == role_links
    assert apps.get_model("permissions", "DataScope").objects.count() == scopes
    assert list(Role.objects.order_by("pk").values()) == role_rows

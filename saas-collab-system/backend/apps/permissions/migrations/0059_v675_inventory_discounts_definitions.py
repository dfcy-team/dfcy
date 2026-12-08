"""Register only the four V657–V675 permission definitions; never grant roles."""
from django.db import migrations

DEFINITIONS = [{'code': 'marketing.discounts.view', 'defaults': {'name': '查看折扣活动', 'module': 'marketing', 'action': 'discounts.view', 'description': '仅当前租户及授权店铺；平台商城授权、接口权限与操作范围独立校验。'}}, {'code': 'marketing.discounts.sync', 'defaults': {'name': '同步折扣活动', 'module': 'marketing', 'action': 'discounts.sync', 'description': '仅当前租户及授权店铺；平台商城授权、接口权限与操作范围独立校验。'}}, {'code': 'marketing.discounts.execute', 'defaults': {'name': '执行折扣活动', 'module': 'marketing', 'action': 'discounts.execute', 'description': '仅当前租户及授权店铺；平台商城授权、接口权限与操作范围独立校验。'}}, {'code': 'menu.sales_management.inventory_operations.view', 'defaults': {'name': '库存经营', 'module': 'sales_management', 'action': 'inventory_operations.view', 'description': '显示库存经营入口', 'permission_type': 'menu', 'metadata': {'path': '/inventory/operations', 'route': '/inventory/operations', 'resource': 'inventory_operations', 'parent': '库存管理', 'action_codes': ['sales_management.skus.view'], 'source': 'frontend/src/router/menu.js', 'status': 'active'}}}]

def register(apps, schema_editor):
    Permission = apps.get_model("permissions", "Permission")
    for row in DEFINITIONS:
        Permission.objects.using(schema_editor.connection.alias).update_or_create(
            code=row["code"], defaults=row["defaults"],
        )

class Migration(migrations.Migration):
    dependencies = [("permissions", "0058_inventory_followup_lot_definitions_vm")]
    operations = [migrations.RunPython(register, migrations.RunPython.noop)]

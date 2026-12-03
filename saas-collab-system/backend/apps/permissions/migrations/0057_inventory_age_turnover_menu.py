"""Register the combined report entry without changing existing role grants."""
from django.db import migrations

CODE = 'menu.sales_management.inventory_age_turnover.view'


def register(apps, schema_editor):
    apps.get_model('permissions', 'Permission').objects.update_or_create(
        code=CODE, defaults={
            'name': '库龄与周转分析', 'module': 'sales_management',
            'action': 'inventory_age_turnover.view', 'description': '显示库龄与周转分析入口',
            'permission_type': 'menu', 'metadata': {
                'path': '/inventory/age-turnover', 'route': '/inventory/age-turnover',
                'resource': 'inventory_age_turnover', 'parent': '库存管理',
                'action_codes': [],
                'source': 'frontend/src/router/menu.js', 'status': 'active',
            },
        })


class Migration(migrations.Migration):
    dependencies = [('permissions', '0056_merge_20261103_0536')]
    operations = [migrations.RunPython(register, migrations.RunPython.noop)]

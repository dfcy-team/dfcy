from django.db import migrations


def register_followup(apps, schema_editor):
    Permission = apps.get_model('permissions', 'Permission')
    permission, _ = Permission.objects.using(schema_editor.connection.alias).update_or_create(code='inventory.followup.manage', defaults={'name': '管理库存处理跟踪', 'module': 'inventory', 'action': 'followup.manage', 'permission_type': 'action', 'description': '在当前租户及库存数据范围内登记和更新库存处理跟踪。', 'metadata': {}})


def register_lot(apps, schema_editor):
    Permission = apps.get_model('permissions', 'Permission')
    permission, _ = Permission.objects.using(schema_editor.connection.alias).update_or_create(code='inventory.lot.manage', defaults=dict(name='管理真实库存批次证据', module='inventory', action='lot.manage', permission_type='action', description='提交经核对的仓库SKU完整批次余额证据', metadata={}))


def register(apps, schema_editor):
    register_followup(apps, schema_editor)
    register_lot(apps, schema_editor)


class Migration(migrations.Migration):
    dependencies = [("permissions", "0057_inventory_age_turnover_menu")]
    operations = [migrations.RunPython(register, migrations.RunPython.noop)]

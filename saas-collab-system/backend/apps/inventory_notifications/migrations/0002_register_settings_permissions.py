from django.db import migrations


def register(apps, schema_editor):
    Permission=apps.get_model('permissions','Permission')
    for code,kind,name,action in [
        ('menu.inventory.settings.view','menu','库存设置','settings.view'),
        ('inventory.settings.manage','action','维护库存自动提醒设置','settings.manage'),
    ]:
        Permission.objects.update_or_create(code=code,defaults={
            'name':name,'module':'sales_management','action':action,'permission_type':kind,
            'description':name,'metadata':{'path':'/inventory/settings','route':'/inventory/settings',
            'resource':'inventory_settings','parent':'库存管理','action_codes':['inventory.settings.manage'] if kind=='menu' else [],
            'source':'frontend/src/router/menu.js','status':'active'},
        })


class Migration(migrations.Migration):
    dependencies=[('inventory_notifications','0001_initial'),('permissions','0057_inventory_age_turnover_menu')]
    operations=[migrations.RunPython(register,migrations.RunPython.noop)]

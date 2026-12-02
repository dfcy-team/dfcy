from django.db import migrations, models

class Migration(migrations.Migration):
    dependencies = [('supply_chain', '0088_dispatch_cancel_preserve_logistics')]
    operations = [migrations.AddField(model_name='inboundnotificationconfig', name='todo_recipients', field=models.JSONField(default=dict, blank=True))]

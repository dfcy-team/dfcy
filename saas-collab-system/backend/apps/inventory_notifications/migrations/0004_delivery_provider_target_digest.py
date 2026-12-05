from django.db import migrations,models
class Migration(migrations.Migration):
    dependencies=[('inventory_notifications','0003_delivery_first_attempt_at')]
    operations=[migrations.AddField(model_name='delivery',name='provider_target_digest',field=models.CharField(max_length=64,blank=True,default=''))]

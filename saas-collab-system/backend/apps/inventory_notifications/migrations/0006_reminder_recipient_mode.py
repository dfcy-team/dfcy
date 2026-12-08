from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ('inventory_notifications', '0005_reportspucase'),
        ('products', '0038_productspuassignment'),
    ]

    operations = [
        migrations.AddField(
            model_name='reminder',
            name='recipient_mode',
            field=models.CharField(choices=[('manual', '手动接收人'), ('spu_owners', 'SPU负责人')], default='manual', max_length=20),
        ),
    ]

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('integrations', '0077_alter_syncjob_resource_type')]
    operations = [
        migrations.AddField(model_name='webhookevent', name='external_return_id',
            field=models.CharField(max_length=191, blank=True, default='', db_default='')),
        migrations.AddField(model_name='webhookevent', name='source_kind',
            field=models.CharField(max_length=16, choices=[('webhook', 'Signed webhook'),
                ('readonly_api', 'Authenticated readonly API')], default='webhook', db_default='webhook')),
    ]

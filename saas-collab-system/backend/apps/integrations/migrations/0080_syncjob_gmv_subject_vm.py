"""Forward-only contract alignment; never repair or enable existing jobs."""
from django.db import migrations, models


def reject_unbound_existing_gmv(apps, schema_editor):
    Job = apps.get_model('integrations', 'SyncJob')
    if Job.objects.using(schema_editor.connection.alias).filter(
            resource_type='gmv_max_report', ads_mapping__isnull=True).exists():
        raise RuntimeError('Existing unbound GMV jobs require independent review; no data was rewritten.')


class Migration(migrations.Migration):
    dependencies = [('integrations', '0079_wb_ozon_platform_choices')]
    operations = [
        migrations.RunPython(reject_unbound_existing_gmv, migrations.RunPython.noop),
        migrations.RemoveConstraint(model_name='syncjob', name='chk_sync_job_ads_subject'),
        migrations.AddConstraint(
            model_name='syncjob',
            constraint=models.CheckConstraint(
                condition=(models.Q(ads_mapping__isnull=True) & ~models.Q(resource_type='gmv_max_report'))
                | models.Q(ads_mapping__isnull=False,
                           resource_type__in=['advertising_report', 'gmv_max_report'],
                           store_authorization__isnull=True, warehouse_authorization__isnull=True),
                name='chk_sync_job_ads_subject',
            ),
        ),
    ]

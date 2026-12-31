import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('influencers', '0069_archive_gmv_snapshot'),
        ('masterdata', '0028_alter_inventoryabcentry_evidence'),
        ('tenants', '0004_alter_tenant_payment_approval_required_and_more'),
    ]

    operations = [
        migrations.CreateModel(
            name='SampleCostShareStore',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('fulfillment', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='cost_share_links', to='influencers.samplefulfillment')),
                ('store', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='+', to='masterdata.storemaster')),
                ('tenant', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, to='tenants.tenant')),
            ],
            options={
                'constraints': [models.UniqueConstraint(fields=('fulfillment', 'store'), name='uniq_sample_share_store')],
            },
        ),
    ]

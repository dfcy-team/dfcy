import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('finance', '0031_warehouse_booking_reference'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name='WarehouseBillRevision',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('version', models.PositiveIntegerField()),
                ('options', models.JSONField()),
                ('baseline', models.JSONField()),
                ('summary', models.JSONField(default=dict)),
                ('counts', models.JSONField(default=dict)),
                ('state', models.CharField(default='building', max_length=16)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('decided_at', models.DateTimeField(null=True)),
                ('reason', models.CharField(blank=True, max_length=500)),
                ('decided_by', models.ForeignKey(null=True, on_delete=django.db.models.deletion.PROTECT, to=settings.AUTH_USER_MODEL)),
                ('upload', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='revisions', to='finance.warehousebillupload')),
            ],
        ),
        migrations.CreateModel(
            name='WarehouseBillRevisionPage',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('number', models.PositiveIntegerField()),
                ('payload', models.BinaryField()),
                ('revision', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='pages', to='finance.warehousebillrevision')),
            ],
        ),
        migrations.AddConstraint(
            model_name='warehousebillrevision',
            constraint=models.UniqueConstraint(fields=('upload', 'version'), name='uniq_fee_revision'),
        ),
        migrations.AddConstraint(
            model_name='warehousebillrevisionpage',
            constraint=models.UniqueConstraint(fields=('revision', 'number'), name='uniq_fee_revision_page'),
        ),
    ]

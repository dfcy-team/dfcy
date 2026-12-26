from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('lazada_flash', '0001_initial'),
    ]

    operations = [
        migrations.CreateModel(
            name='LazadaAutomation',
            fields=[
                ('store_id', models.PositiveBigIntegerField(primary_key=True, serialize=False)),
                ('tenant_id', models.PositiveBigIntegerField(db_index=True)),
                ('operator_id', models.PositiveBigIntegerField()),
                ('version', models.PositiveIntegerField(default=0)),
                ('enabled', models.BooleanField(default=False)),
                ('schedules', models.JSONField(default=list)),
                ('mode', models.CharField(default='disabled', max_length=12)),
                ('recipients', models.JSONField(default=list)),
                ('fallback', models.JSONField(default=list)),
                ('last_tick', models.CharField(blank=True, max_length=16)),
            ],
        ),
    ]

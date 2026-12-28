import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('lazada_flash', '0002_automation'),
    ]

    operations = [
        migrations.CreateModel(
            name='LazadaFlashPlan',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('tenant_id', models.PositiveBigIntegerField()),
                ('owner_id', models.PositiveBigIntegerField()),
                ('name', models.CharField(max_length=100)),
                ('timezone', models.CharField(default='Asia/Manila', max_length=40)),
                ('schedule', models.JSONField(default=list)),
                ('rule_config', models.JSONField(default=dict)),
                ('notification', models.JSONField(default=dict)),
                ('enabled', models.BooleanField(default=False)),
                ('version', models.PositiveIntegerField(default=1)),
                ('next_due_at', models.DateTimeField(null=True)),
                ('legacy_store_id', models.PositiveBigIntegerField(null=True)),
                ('last_tick', models.CharField(blank=True, max_length=16)),
            ],
            options={
                'indexes': [models.Index(fields=['tenant_id', 'enabled', 'next_due_at'], name='lz_plan_due')],
                'constraints': [models.UniqueConstraint(fields=('tenant_id', 'legacy_store_id'), name='lz_plan_legacy')],
            },
        ),
        migrations.CreateModel(
            name='LazadaFlashBatch',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('tenant_id', models.PositiveBigIntegerField()),
                ('plan_version', models.PositiveIntegerField(null=True)),
                ('actor_id', models.PositiveBigIntegerField()),
                ('trigger', models.CharField(max_length=16)),
                ('request_id', models.CharField(max_length=80)),
                ('payload_hash', models.CharField(max_length=64)),
                ('due_at', models.DateTimeField()),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('snapshot', models.JSONField(default=dict)),
                ('status', models.CharField(default='preparing', max_length=24)),
                ('notify_status', models.CharField(default='none', max_length=16)),
                ('parent_batch', models.ForeignKey(null=True, on_delete=django.db.models.deletion.PROTECT, to='lazada_flash.lazadaflashbatch')),
                ('plan', models.ForeignKey(null=True, on_delete=django.db.models.deletion.PROTECT, to='lazada_flash.lazadaflashplan')),
            ],
        ),
        migrations.CreateModel(
            name='LazadaFlashPlanStore',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('store_id', models.PositiveBigIntegerField(db_index=True)),
                ('rule_override', models.JSONField(default=dict)),
                ('plan', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='members', to='lazada_flash.lazadaflashplan')),
            ],
        ),
        migrations.CreateModel(
            name='LazadaFlashStoreTask',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('tenant_id', models.PositiveBigIntegerField()),
                ('store_id', models.PositiveBigIntegerField(db_index=True)),
                ('snapshot', models.JSONField(default=dict)),
                ('snapshot_version', models.PositiveIntegerField(default=1)),
                ('prepared_at', models.DateTimeField(null=True)),
                ('rpa_task', models.CharField(max_length=64, null=True)),
                ('deadline', models.DateTimeField(null=True)),
                ('state', models.CharField(db_index=True, default='preparing', max_length=24)),
                ('reason', models.CharField(blank=True, max_length=64)),
                ('counts', models.JSONField(default=dict)),
                ('attempt_no', models.PositiveIntegerField(default=0)),
                ('result_digest', models.CharField(blank=True, max_length=64)),
                ('receipt_id', models.CharField(blank=True, max_length=64)),
                ('finished_at', models.DateTimeField(null=True)),
                ('step_code', models.CharField(blank=True, max_length=32)),
                ('cancel_requested', models.BooleanField(default=False)),
                ('batch', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='tasks', to='lazada_flash.lazadaflashbatch')),
            ],
        ),
        migrations.CreateModel(
            name='LazadaFlashDifference',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('sku_id', models.CharField(max_length=64)),
                ('field', models.CharField(max_length=16)),
                ('expected', models.JSONField(null=True)),
                ('actual', models.JSONField(null=True)),
                ('reason', models.CharField(blank=True, max_length=64)),
                ('store_task', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='differences', to='lazada_flash.lazadaflashstoretask')),
            ],
        ),
        migrations.AddIndex(
            model_name='lazadaflashbatch',
            index=models.Index(fields=['tenant_id', 'created_at'], name='lz_batch_list'),
        ),
        migrations.AddConstraint(
            model_name='lazadaflashbatch',
            constraint=models.UniqueConstraint(fields=('tenant_id', 'request_id'), name='lz_batch_request'),
        ),
        migrations.AddConstraint(
            model_name='lazadaflashplanstore',
            constraint=models.UniqueConstraint(fields=('plan', 'store_id'), name='lz_plan_store'),
        ),
        migrations.AddConstraint(
            model_name='lazadaflashstoretask',
            constraint=models.UniqueConstraint(fields=('batch', 'store_id'), name='lz_batch_store'),
        ),
        migrations.AddConstraint(
            model_name='lazadaflashstoretask',
            constraint=models.UniqueConstraint(fields=('tenant_id', 'rpa_task'), name='lz_business_rpa'),
        ),
        migrations.AddConstraint(
            model_name='lazadaflashdifference',
            constraint=models.UniqueConstraint(fields=('store_task', 'sku_id', 'field'), name='lz_difference'),
        ),
    ]

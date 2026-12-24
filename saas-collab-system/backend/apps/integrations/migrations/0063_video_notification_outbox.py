import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('integrations', '0062_merge_warehouse_gmv_branches'),
        ('tenants', '0004_alter_tenant_payment_approval_required_and_more'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name='VideoNotification',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('event_id', models.UUIDField()),
                ('incident_id', models.UUIDField()),
                ('phase', models.CharField(max_length=10)),
                ('request_hash', models.CharField(max_length=64)),
                ('subject_hash', models.CharField(max_length=64)),
                ('delivery', models.OneToOneField(on_delete=django.db.models.deletion.PROTECT, related_name='video_event', to='integrations.feishudelivery')),
                ('tenant', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, to='tenants.tenant')),
            ],
            options={
                'constraints': [models.UniqueConstraint(fields=('tenant', 'event_id'), name='uniq_video20_event'), models.UniqueConstraint(fields=('tenant', 'incident_id', 'phase'), name='uniq_video20_phase')],
            },
        ),
        migrations.CreateModel(
            name='VideoSubmitterBinding',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('video_user_id', models.CharField(max_length=32)),
                ('identity_digest', models.CharField(max_length=64)),
                ('version', models.PositiveIntegerField(default=1)),
                ('enabled', models.BooleanField(default=True)),
                ('updated_at', models.DateTimeField(auto_now=True)),
                ('tenant', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, to='tenants.tenant')),
                ('user', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to=settings.AUTH_USER_MODEL)),
            ],
            options={
                'constraints': [models.UniqueConstraint(fields=('tenant', 'video_user_id'), name='uniq_video20_submitter')],
            },
        ),
    ]

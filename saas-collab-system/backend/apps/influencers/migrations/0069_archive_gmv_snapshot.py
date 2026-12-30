import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('influencers', '0068_outreach_crm'),
    ]

    operations = [
        migrations.CreateModel(
            name='ArchiveGmvSnapshot',
            fields=[
                ('handle_digest', models.CharField(max_length=64)),
                ('amount_cny', models.DecimalField(decimal_places=4, max_digits=20, null=True)),
                ('order_count', models.PositiveBigIntegerField(default=0)),
                ('updated_at', models.DateTimeField(auto_now=True)),
                ('influencer', models.OneToOneField(on_delete=django.db.models.deletion.CASCADE, primary_key=True, related_name='archive_gmv', serialize=False, to='influencers.influencer')),
            ],
        ),
    ]

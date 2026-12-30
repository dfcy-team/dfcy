import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('influencers', '0066_outreach_draft'),
    ]

    operations = [
        migrations.CreateModel(
            name='OutreachDelivery',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('key', models.CharField(max_length=64, unique=True)),
                ('approval', models.CharField(max_length=64)),
                ('channel', models.CharField(max_length=8)),
                ('username', models.CharField(max_length=160)),
                ('actor_id', models.PositiveBigIntegerField()),
                ('status', models.CharField(max_length=24)),
                ('attempts', models.PositiveSmallIntegerField(default=0)),
                ('receipt', models.CharField(blank=True, max_length=160)),
                ('request_id', models.CharField(blank=True, max_length=160)),
                ('reason', models.CharField(blank=True, max_length=96)),
                ('updated_at', models.DateTimeField(auto_now=True)),
                ('task', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to='influencers.outreachtask')),
            ],
        ),
    ]

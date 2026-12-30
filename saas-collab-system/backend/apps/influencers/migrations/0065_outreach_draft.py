import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('influencers', '0064_requirement_workflow'),
    ]

    operations = [
        migrations.CreateModel(
            name='OutreachDraft',
            fields=[
                ('task', models.OneToOneField(on_delete=django.db.models.deletion.CASCADE, primary_key=True, serialize=False, to='influencers.outreachtask')),
                ('binding', models.JSONField()),
                ('revision', models.PositiveIntegerField(default=0)),
                ('filters', models.JSONField()),
                ('plan', models.JSONField()),
                ('selected', models.JSONField()),
                ('editor_id', models.PositiveBigIntegerField()),
                ('updated_at', models.DateTimeField()),
            ],
        ),
    ]

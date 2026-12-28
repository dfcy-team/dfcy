from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('influencers', '0062_outreach_cycle_sent_evidence')]
    operations = [
        migrations.CreateModel(
            name="SystemRequirementSource",
            fields=[
                ("requirement", models.OneToOneField(primary_key=True, serialize=False,
                    on_delete=models.CASCADE, related_name="system_source", to="influencers.influencerrequirement")),
                ("source_module", models.CharField(max_length=120)),
                ("source_path", models.CharField(max_length=300)),
                ("category", models.CharField(max_length=20)),
            ],
        ),
    ]

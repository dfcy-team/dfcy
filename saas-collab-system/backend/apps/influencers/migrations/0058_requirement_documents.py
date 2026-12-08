from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [("influencers", "0057_requirement_image_position")]

    operations = [
        migrations.CreateModel(
            name="InfluencerRequirementDocument",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("filename", models.CharField(max_length=180)),
                ("size_bytes", models.PositiveIntegerField()),
                ("content", models.BinaryField()),
                ("requirement", models.ForeignKey(
                    on_delete=django.db.models.deletion.CASCADE, related_name="documents",
                    to="influencers.influencerrequirement",
                )),
            ],
            options={"ordering": ["id"]},
        ),
    ]

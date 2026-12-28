from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("influencers", "0054_requirement_progress")]

    operations = [
        migrations.AddField(
            model_name="influencerrequirement",
            name="rating",
            field=models.CharField(blank=True, choices=[("high", "高"), ("medium", "中"), ("low", "低")],
                                   default="", db_default="", max_length=6),
        ),
        migrations.AddField(
            model_name="influencerrequirement",
            name="problem_solved",
            field=models.TextField(blank=True, default="", db_default=""),
        ),
        migrations.AddField(
            model_name="influencerrequirement",
            name="estimated_minutes_saved",
            field=models.PositiveIntegerField(blank=True, null=True),
        ),
    ]

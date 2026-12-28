from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("influencers", "0055_requirement_evaluation"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.AddField(
            model_name="influencerrequirement",
            name="dispatcher",
            field=models.ForeignKey(blank=True, null=True, on_delete=models.SET_NULL, related_name="+",
                                    to=settings.AUTH_USER_MODEL),
        ),
        migrations.AddField(
            model_name="influencerrequirement",
            name="priority",
            field=models.CharField(choices=[("urgent", "紧急"), ("high", "高"), ("normal", "普通")],
                                   default="normal", db_default="normal", max_length=6),
        ),
    ]

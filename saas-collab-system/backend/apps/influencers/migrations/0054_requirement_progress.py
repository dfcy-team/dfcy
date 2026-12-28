from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
        ("influencers", "0053_tiktok_video_evidence_oss"),
    ]

    operations = [
        migrations.AddField(
            model_name="influencerrequirement",
            name="status",
            field=models.CharField(
                choices=[("pending", "待接收"), ("accepted", "已接收"), ("in_progress", "处理中"), ("completed", "已完成")],
                default="pending", db_default="pending", max_length=16,
            ),
        ),
        migrations.AddField(
            model_name="influencerrequirement",
            name="accepted_by",
            field=models.ForeignKey(
                blank=True, null=True, on_delete=django.db.models.deletion.PROTECT,
                related_name="+", to=settings.AUTH_USER_MODEL,
            ),
        ),
        migrations.AddField(
            model_name="influencerrequirement",
            name="accepted_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
    ]

import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("reports", "0013_export_storage_metadata"), ("masterdata", "0001_initial")]
    operations = [
        migrations.CreateModel(
            name="TikTokCommissionDaySnapshot",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("business_date", models.DateField()),
                ("timezone", models.CharField(max_length=64)),
                ("currency", models.CharField(max_length=3)),
                ("observed_at", models.DateTimeField()),
                ("payload_hash", models.CharField(max_length=64)),
                ("amount_complete", models.BooleanField(default=False)),
                ("metrics", models.JSONField()),
                ("store", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to="masterdata.storemaster")),
            ],
            options={"constraints": [models.UniqueConstraint(
                fields=("store", "business_date"), name="uniq_tk_commission_day"
            )]},
        ),
    ]

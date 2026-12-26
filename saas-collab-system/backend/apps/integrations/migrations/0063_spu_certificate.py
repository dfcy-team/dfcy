from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("integrations", "0062_merge_warehouse_gmv_branches")]
    operations = [
        migrations.AddField(
            model_name="internalapiclient",
            name="spu_certificate_sha256",
            field=models.CharField(max_length=64, unique=True, null=True, editable=False),
        ),
    ]

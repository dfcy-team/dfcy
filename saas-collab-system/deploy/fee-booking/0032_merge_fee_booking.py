# Install alongside finance migrations only on the Aliyun 0030 branch.
from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [
        ('finance', '0030_platform_return_observations'),
        ('finance', '0031_warehouse_booking_reference'),
    ]
    operations = []

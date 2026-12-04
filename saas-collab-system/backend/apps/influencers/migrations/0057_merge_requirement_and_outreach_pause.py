"""Join independently additive requirement and outreach-pause histories."""
from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [
        ("influencers", "0054_outreach_pause_source"),
        ("influencers", "0056_requirement_dispatch"),
    ]
    operations = []

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("influencers", "0056_requirement_dispatch")]

    operations = [
        migrations.AddField(
            model_name="influencerrequirementimage",
            name="position",
            field=models.PositiveSmallIntegerField(default=0, db_default=0),
        ),
        migrations.AlterModelOptions(
            name="influencerrequirementimage",
            options={"ordering": ["position", "id"]},
        ),
    ]

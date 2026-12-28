from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('influencers','0063_system_requirement_source')]
    operations = [migrations.CreateModel(name='RequirementWorkflow',fields=[
        ('requirement',models.OneToOneField(primary_key=True,serialize=False,on_delete=models.CASCADE,
            related_name='workflow_state',to='influencers.influencerrequirement')),
        ('stage',models.CharField(max_length=20,default='assessment')),
        ('revision',models.PositiveIntegerField(default=0)),
        ('assessment',models.TextField(blank=True)),
        ('planned_start',models.DateField(null=True,blank=True)),
        ('due_date',models.DateField(null=True,blank=True)),
        ('version',models.CharField(max_length=80,blank=True)),
        ('history',models.JSONField(default=list)),
    ])]

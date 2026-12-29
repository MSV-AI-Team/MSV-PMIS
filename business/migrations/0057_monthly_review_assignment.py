import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("business", "0056_projectfeature"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.AddField(
            model_name="monthlyprojectreview",
            name="assigned_to",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="assigned_monthly_project_reviews",
                to=settings.AUTH_USER_MODEL,
            ),
        ),
        migrations.AlterField(
            model_name="monthlyprojectreview",
            name="status",
            field=models.CharField(
                choices=[("assigned", "Assigned"), ("draft", "Draft"), ("submitted", "Submitted")],
                default="draft",
                max_length=12,
            ),
        ),
    ]

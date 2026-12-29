import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("business", "0057_monthly_review_assignment"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="ExternalProjectPerson",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("name", models.CharField(max_length=160)),
                ("designation", models.CharField(max_length=120)),
                ("organization", models.CharField(blank=True, max_length=160, verbose_name="Contractor / organization")),
                ("mobile_number", models.CharField(blank=True, max_length=40, verbose_name="Mobile number")),
                ("active", models.BooleanField(default=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("added_by", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="added_external_project_personnel", to=settings.AUTH_USER_MODEL)),
                ("project", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="external_personnel", to="business.project")),
            ],
            options={
                "verbose_name": "non-PMS project person",
                "verbose_name_plural": "non-PMS project personnel",
                "ordering": ["name", "pk"],
            },
        ),
    ]

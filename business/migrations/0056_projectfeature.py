from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ("business", "0055_project_division"),
    ]

    operations = [
        migrations.CreateModel(
            name="ProjectFeature",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("item", models.CharField(max_length=240, verbose_name="Item")),
                ("details", models.TextField(verbose_name="Details")),
                ("project", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="salient_features", to="business.project")),
            ],
            options={"ordering": ["pk"]},
        ),
    ]

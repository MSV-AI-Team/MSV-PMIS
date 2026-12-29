from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("business", "0054_project_total_length_km"),
    ]

    operations = [
        migrations.AddField(
            model_name="project",
            name="division",
            field=models.CharField(blank=True, max_length=120, verbose_name="Division"),
        ),
    ]

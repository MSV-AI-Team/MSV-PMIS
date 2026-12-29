from django.core.validators import MinValueValidator
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("business", "0053_alter_projectmembership_project_role"),
    ]

    operations = [
        migrations.AddField(
            model_name="project",
            name="total_length_km",
            field=models.DecimalField(
                blank=True,
                decimal_places=3,
                max_digits=10,
                null=True,
                validators=[MinValueValidator(0)],
                verbose_name="Total length (km)",
            ),
        ),
    ]

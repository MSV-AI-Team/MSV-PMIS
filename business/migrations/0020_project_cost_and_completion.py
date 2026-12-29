import django.core.validators
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("business", "0019_client_attendance_view"),
    ]

    operations = [
        migrations.AddField(
            model_name="project",
            name="cost",
            field=models.DecimalField(
                blank=True,
                decimal_places=2,
                max_digits=15,
                null=True,
                validators=[django.core.validators.MinValueValidator(0)],
                verbose_name="Project cost",
            ),
        ),
        migrations.AddField(
            model_name="project",
            name="completion_percent",
            field=models.PositiveSmallIntegerField(
                default=0,
                validators=[
                    django.core.validators.MinValueValidator(0),
                    django.core.validators.MaxValueValidator(100),
                ],
                verbose_name="Completion percentage (%)",
            ),
        ),
        migrations.AddConstraint(
            model_name="project",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("completion_percent__gte", 0),
                    ("completion_percent__lte", 100),
                ),
                name="project_completion_percent_0_100",
            ),
        ),
        migrations.AddConstraint(
            model_name="project",
            constraint=models.CheckConstraint(
                condition=models.Q(("cost__isnull", True))
                | models.Q(("cost__gte", 0)),
                name="project_cost_nonnegative",
            ),
        ),
    ]

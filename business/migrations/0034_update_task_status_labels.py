from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("business", "0033_notification_dismissed_at"),
    ]

    operations = [
        migrations.AlterField(
            model_name="task",
            name="status",
            field=models.CharField(
                choices=[
                    ("todo", "To start"),
                    ("in_progress", "In progress"),
                    ("blocked", "Stopped"),
                    ("done", "Complete"),
                ],
                default="todo",
                max_length=16,
            ),
        ),
    ]

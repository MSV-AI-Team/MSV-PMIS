from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("business", "0034_update_task_status_labels"),
    ]

    operations = [
        migrations.AlterField(
            model_name="task",
            name="status",
            field=models.CharField(
                choices=[
                    ("todo", "Yet to start"),
                    ("in_progress", "In progress"),
                    ("blocked", "Stopped"),
                    ("done", "Completed"),
                ],
                default="todo",
                max_length=16,
            ),
        ),
    ]

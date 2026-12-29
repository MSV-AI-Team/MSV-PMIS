from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("business", "0032_auto_approve_admin_documents"),
    ]

    operations = [
        migrations.AddField(
            model_name="notification",
            name="dismissed_at",
            field=models.DateTimeField(blank=True, db_index=True, null=True),
        ),
    ]

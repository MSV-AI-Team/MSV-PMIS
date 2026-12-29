from django.conf import settings
from django.db import migrations
from django.db.models import Q


def approve_pending_admin_documents(apps, schema_editor):
    Document = apps.get_model("business", "Document")
    UserProfile = apps.get_model("business", "UserProfile")
    user_app, user_model = settings.AUTH_USER_MODEL.split(".")
    User = apps.get_model(user_app, user_model)
    database = schema_editor.connection.alias

    admin_profile_user_ids = UserProfile.objects.using(database).filter(
        role__slug="admin",
    ).values_list("user_id", flat=True)
    superuser_ids = User.objects.using(database).filter(
        is_superuser=True,
    ).values_list("pk", flat=True)

    Document.objects.using(database).filter(
        review_status="pending",
    ).filter(
        Q(owner_id__in=admin_profile_user_ids) | Q(owner_id__in=superuser_ids),
    ).update(review_status="approved")


class Migration(migrations.Migration):
    dependencies = [
        ("business", "0031_grant_inspection_edit_to_review_roles"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.RunPython(approve_pending_admin_documents, migrations.RunPython.noop),
    ]

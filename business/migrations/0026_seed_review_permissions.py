from django.db import migrations


ROLE_APPROVALS = {
    "office-manager": {"documents", "inspections", "tasks"},
    "tl": {"inspections", "tasks"},
    "re": {"inspections", "tasks"},
}


def add_review_permissions(apps, schema_editor):
    ModulePermission = apps.get_model("business", "ModulePermission")
    Role = apps.get_model("business", "Role")
    database = schema_editor.connection.alias

    for role_slug, modules in ROLE_APPROVALS.items():
        role = Role.objects.using(database).filter(slug=role_slug).first()
        if role:
            for module in modules:
                permission, _ = ModulePermission.objects.using(database).get_or_create(
                    module=module,
                    action="approve",
                )
                through = Role.permissions.through
                through.objects.using(database).get_or_create(
                    role_id=role.pk,
                    modulepermission_id=permission.pk,
                )


class Migration(migrations.Migration):
    dependencies = [
        ("business", "0025_document_review_comment_document_review_status_and_more"),
    ]

    operations = [
        migrations.RunPython(add_review_permissions, migrations.RunPython.noop),
    ]

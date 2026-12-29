from django.db import migrations


def grant_project_coordinator_task_creation(apps, schema_editor):
    Role = apps.get_model("business", "Role")
    ModulePermission = apps.get_model("business", "ModulePermission")
    database = schema_editor.connection.alias

    role = Role.objects.using(database).filter(slug="project-coordinator").first()
    if role is None:
        return

    permission, _ = ModulePermission.objects.using(database).get_or_create(
        module="tasks",
        action="create",
    )
    role.permissions.add(permission)
    Role.objects.using(database).filter(pk=role.pk).update(
        description="Can create tasks for lower roles; other assigned-project data is view-only."
    )


def revoke_project_coordinator_task_creation(apps, schema_editor):
    Role = apps.get_model("business", "Role")
    ModulePermission = apps.get_model("business", "ModulePermission")
    database = schema_editor.connection.alias

    role = Role.objects.using(database).filter(slug="project-coordinator").first()
    permission = ModulePermission.objects.using(database).filter(
        module="tasks",
        action="create",
    ).first()
    if role is not None and permission is not None:
        role.permissions.remove(permission)
    if role is not None:
        Role.objects.using(database).filter(pk=role.pk).update(
            description="View-only access for assigned projects; editing rights are not configured."
        )


class Migration(migrations.Migration):
    dependencies = [
        ("business", "0037_protect_document_records"),
    ]

    operations = [
        migrations.RunPython(
            grant_project_coordinator_task_creation,
            revoke_project_coordinator_task_creation,
        ),
    ]

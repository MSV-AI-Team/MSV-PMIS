from django.db import migrations


def grant_project_coordinator_attendance_view(apps, schema_editor):
    Role = apps.get_model("business", "Role")
    ModulePermission = apps.get_model("business", "ModulePermission")
    database = schema_editor.connection.alias

    role = Role.objects.using(database).filter(slug="project-coordinator").first()
    if role is None:
        return

    permission, _ = ModulePermission.objects.using(database).get_or_create(
        module="site_attendance",
        action="view",
    )
    role.permissions.add(permission)


def revoke_project_coordinator_attendance_view(apps, schema_editor):
    Role = apps.get_model("business", "Role")
    ModulePermission = apps.get_model("business", "ModulePermission")
    database = schema_editor.connection.alias

    role = Role.objects.using(database).filter(slug="project-coordinator").first()
    permission = ModulePermission.objects.using(database).filter(
        module="site_attendance",
        action="view",
    ).first()
    if role is not None and permission is not None:
        role.permissions.remove(permission)


class Migration(migrations.Migration):
    dependencies = [
        ("business", "0039_project_layout_diagram_project_salient_issues_and_more"),
    ]

    operations = [
        migrations.RunPython(
            grant_project_coordinator_attendance_view,
            revoke_project_coordinator_attendance_view,
        ),
    ]

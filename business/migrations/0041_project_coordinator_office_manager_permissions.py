from django.db import migrations


PREVIOUS_PROJECT_COORDINATOR_RULES = {
    "dashboard": "view",
    "projects": "view",
    "tasks": "view create",
    "documents": "view",
    "inspections": "view",
    "site_attendance": "view",
    "notifications": "view",
    "finance": "view",
    "reports": "view",
}


def give_office_manager_permissions(apps, schema_editor):
    Role = apps.get_model("business", "Role")
    database = schema_editor.connection.alias
    office_manager = Role.objects.using(database).filter(slug="office-manager").first()
    coordinator = Role.objects.using(database).filter(slug="project-coordinator").first()
    if office_manager is None or coordinator is None:
        return

    coordinator.permissions.set(office_manager.permissions.using(database).all())
    coordinator.description = "Office Manager permissions, with access to multiple assigned projects."
    coordinator.save(update_fields=["description"])


def restore_previous_project_coordinator_permissions(apps, schema_editor):
    Role = apps.get_model("business", "Role")
    ModulePermission = apps.get_model("business", "ModulePermission")
    database = schema_editor.connection.alias
    coordinator = Role.objects.using(database).filter(slug="project-coordinator").first()
    if coordinator is None:
        return

    permissions = []
    for module, actions in PREVIOUS_PROJECT_COORDINATOR_RULES.items():
        for action in actions.split():
            permission = ModulePermission.objects.using(database).filter(
                module=module,
                action=action,
            ).first()
            if permission is not None:
                permissions.append(permission)
    coordinator.permissions.set(permissions)
    coordinator.description = "Can create tasks for lower roles; other assigned-project data is view-only."
    coordinator.save(update_fields=["description"])


class Migration(migrations.Migration):
    dependencies = [
        ("business", "0040_project_coordinator_attendance_view"),
    ]

    operations = [
        migrations.RunPython(
            give_office_manager_permissions,
            restore_previous_project_coordinator_permissions,
        ),
    ]

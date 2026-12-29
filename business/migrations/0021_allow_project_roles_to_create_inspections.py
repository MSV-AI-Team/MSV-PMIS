from django.db import migrations


PROJECT_CREATOR_ROLES = (
    "office-manager",
    "tl",
    "re",
    "sector-expert",
    "site-engineer",
)


def allow_inspection_creation(apps, schema_editor):
    Role = apps.get_model("business", "Role")
    ModulePermission = apps.get_model("business", "ModulePermission")
    database = schema_editor.connection.alias
    permission = ModulePermission.objects.using(database).filter(
        module="inspections",
        action="create",
    ).first()
    if permission:
        for role in Role.objects.using(database).filter(slug__in=PROJECT_CREATOR_ROLES):
            role.permissions.add(permission)


def remove_inspection_creation(apps, schema_editor):
    Role = apps.get_model("business", "Role")
    ModulePermission = apps.get_model("business", "ModulePermission")
    database = schema_editor.connection.alias
    permission = ModulePermission.objects.using(database).filter(
        module="inspections",
        action="create",
    ).first()
    if permission:
        for role in Role.objects.using(database).filter(slug__in=PROJECT_CREATOR_ROLES):
            role.permissions.remove(permission)


class Migration(migrations.Migration):
    dependencies = [("business", "0020_project_cost_and_completion")]

    operations = [
        migrations.RunPython(allow_inspection_creation, remove_inspection_creation),
    ]

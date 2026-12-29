from django.db import migrations


def allow_client_attendance_view(apps, schema_editor):
    Role = apps.get_model("business", "Role")
    ModulePermission = apps.get_model("business", "ModulePermission")
    database = schema_editor.connection.alias
    role = Role.objects.using(database).filter(slug="client").first()
    permission = ModulePermission.objects.using(database).filter(
        module="site_attendance",
        action="view",
    ).first()
    if role and permission:
        role.permissions.add(permission)


def remove_client_attendance_view(apps, schema_editor):
    Role = apps.get_model("business", "Role")
    ModulePermission = apps.get_model("business", "ModulePermission")
    database = schema_editor.connection.alias
    role = Role.objects.using(database).filter(slug="client").first()
    permission = ModulePermission.objects.using(database).filter(
        module="site_attendance",
        action="view",
    ).first()
    if role and permission:
        role.permissions.remove(permission)


class Migration(migrations.Migration):
    dependencies = [("business", "0018_map_roles_to_specification")]

    operations = [
        migrations.RunPython(allow_client_attendance_view, remove_client_attendance_view),
    ]

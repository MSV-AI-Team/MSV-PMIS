from django.db import migrations


ROLE_SLUGS = ("office-manager", "tl", "re")


def grant_inspection_edit(apps, schema_editor):
    Role = apps.get_model("business", "Role")
    ModulePermission = apps.get_model("business", "ModulePermission")
    database = schema_editor.connection.alias
    permission, _ = ModulePermission.objects.using(database).get_or_create(
        module="inspections",
        action="edit",
    )
    through = Role.permissions.through
    for role in Role.objects.using(database).filter(slug__in=ROLE_SLUGS):
        through.objects.using(database).get_or_create(
            role_id=role.pk,
            modulepermission_id=permission.pk,
        )


def revoke_inspection_edit(apps, schema_editor):
    Role = apps.get_model("business", "Role")
    ModulePermission = apps.get_model("business", "ModulePermission")
    database = schema_editor.connection.alias
    permission = ModulePermission.objects.using(database).filter(
        module="inspections",
        action="edit",
    ).first()
    if permission:
        through = Role.permissions.through
        through.objects.using(database).filter(
            role__slug__in=ROLE_SLUGS,
            modulepermission_id=permission.pk,
        ).delete()


class Migration(migrations.Migration):
    dependencies = [
        ("business", "0030_projectattendance_attendance_project_recent"),
    ]

    operations = [
        migrations.RunPython(grant_inspection_edit, revoke_inspection_edit),
    ]

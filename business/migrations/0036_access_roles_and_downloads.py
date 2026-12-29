from django.db import migrations


ROLE_RULES = {
    "sub-admin": {
        "dashboard": "view",
        "projects": "view",
        "tasks": "view create edit approve",
        "documents": "view create approve",
        "inspections": "view create edit approve",
        "site_attendance": "view create",
        "notifications": "view",
        "finance": "view create edit approve export",
        "reports": "view export",
    },
    "project-coordinator": {
        "dashboard": "view",
        "projects": "view",
        "tasks": "view",
        "documents": "view",
        "inspections": "view",
        "finance": "view",
        "reports": "view",
        "notifications": "view",
    },
}


def apply_access_roles(apps, schema_editor):
    Role = apps.get_model("business", "Role")
    ModulePermission = apps.get_model("business", "ModulePermission")
    database = schema_editor.connection.alias

    permissions = {}
    for rules in ROLE_RULES.values():
        for module, actions in rules.items():
            for action in actions.split():
                permissions[(module, action)], _ = ModulePermission.objects.using(database).get_or_create(
                    module=module,
                    action=action,
                )

    for slug, name in (
        ("sub-admin", "Sub Admin"),
        ("project-coordinator", "Project Coordinator"),
    ):
        role, _ = Role.objects.using(database).update_or_create(
            slug=slug,
            defaults={
                "name": name,
                "scope": "project",
                "description": "Assigned-project access. Downloads are limited to Sub Admin." if slug == "sub-admin" else "View-only access for assigned projects; editing rights are not configured.",
            },
        )
        allowed = [
            permissions[(module, action)]
            for module, actions in ROLE_RULES[slug].items()
            for action in actions.split()
        ]
        role.permissions.set(allowed)

    users_create = ModulePermission.objects.using(database).filter(module="users", action="create").first()
    if users_create:
        for role in Role.objects.using(database).filter(slug__in=("office-manager", "tl")):
            role.permissions.remove(users_create)

    role_export_permissions = ModulePermission.objects.using(database).filter(
        module__in=("finance", "reports"),
        action="export",
    )
    for role in Role.objects.using(database).filter(slug__in=("office-manager", "tl", "re")):
        role.permissions.remove(*role_export_permissions)

    client = Role.objects.using(database).filter(slug="client").first()
    if client:
        client.permissions.remove(*ModulePermission.objects.using(database).filter(
            module="site_attendance",
            action="view",
        ))
        client.permissions.remove(*ModulePermission.objects.using(database).filter(
            module="documents",
            action="create",
        ))


class Migration(migrations.Migration):
    dependencies = [
        ("business", "0035_rename_task_status_labels"),
    ]

    operations = [
        migrations.RunPython(apply_access_roles, migrations.RunPython.noop),
    ]

from django.db import migrations


SITE_ENGINEER_RULES = {
    "dashboard": "view", "projects": "view", "tasks": "view edit",
    "documents": "view create", "inspections": "view",
    "site_attendance": "view create", "notifications": "view",
}

ROLE_DEFINITIONS = {
    "admin": ("Admin", "company", "all"),
    "office-manager": ("Office Manager", "project", {
        "dashboard": "view", "projects": "view", "tasks": "view create edit",
        "documents": "view create", "inspections": "view",
        "site_attendance": "view create", "notifications": "view",
    }),
    "tl": ("TL", "project", {
        "dashboard": "view", "projects": "view", "tasks": "view create edit",
        "documents": "view create", "inspections": "view",
        "site_attendance": "view create", "notifications": "view",
    }),
    "re": ("RE", "project", {
        "dashboard": "view", "projects": "view", "tasks": "view edit",
        "documents": "view create", "inspections": "view",
        "site_attendance": "view create", "notifications": "view",
    }),
    "sector-expert": ("Sector Expert", "project", SITE_ENGINEER_RULES),
    "site-engineer": ("Site Engineer", "project", SITE_ENGINEER_RULES),
    "client": ("Client", "project", {
        "dashboard": "view", "projects": "view", "tasks": "view",
        "documents": "view create", "inspections": "view", "notifications": "view",
    }),
}

MODULES = [
    "dashboard", "users", "crm", "projects", "tasks", "inspections",
    "documents", "site_attendance", "finance", "reports", "notifications",
]
ACTIONS = ["view", "create", "edit", "delete", "approve", "export"]

LEGACY_ROLE_MAP = {
    "system-admin": "admin",
    "management": "office-manager",
    "project-manager": "tl",
    "engineer-inspector": "re",
    "employee": "site-engineer",
}


def map_roles(apps, schema_editor):
    Role = apps.get_model("business", "Role")
    ModulePermission = apps.get_model("business", "ModulePermission")
    UserProfile = apps.get_model("business", "UserProfile")
    database = schema_editor.connection.alias

    for old_slug, new_slug in LEGACY_ROLE_MAP.items():
        legacy = Role.objects.using(database).filter(slug=old_slug).first()
        if legacy is None:
            continue
        canonical = Role.objects.using(database).filter(slug=new_slug).first()
        if canonical is not None and canonical.pk != legacy.pk:
            UserProfile.objects.using(database).filter(role_id=legacy.pk).update(role_id=canonical.pk)
            legacy.delete(using=database)
        else:
            name = ROLE_DEFINITIONS[new_slug][0]
            legacy.slug = new_slug
            legacy.name = name
            legacy.save(using=database, update_fields=["slug", "name"])

    permissions = {}
    for module in MODULES:
        for action in ACTIONS:
            permission, _created = ModulePermission.objects.using(database).get_or_create(
                module=module,
                action=action,
            )
            permissions[(module, action)] = permission

    for slug, (name, scope, rules) in ROLE_DEFINITIONS.items():
        role, _created = Role.objects.using(database).update_or_create(
            slug=slug,
            defaults={"name": name, "scope": scope},
        )
        if rules == "all":
            allowed = list(permissions.values())
        else:
            allowed = [
                permissions[(module, action)]
                for module, actions in rules.items()
                for action in actions.split()
            ]
        role.permissions.set(allowed)


class Migration(migrations.Migration):
    dependencies = [("business", "0017_alter_document_document_type")]

    operations = [migrations.RunPython(map_roles, migrations.RunPython.noop)]

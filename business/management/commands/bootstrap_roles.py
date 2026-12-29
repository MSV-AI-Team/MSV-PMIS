from django.core.management.base import BaseCommand, CommandError
from django.contrib.auth import get_user_model

from business.models import CompanySettings, ModulePermission, Role, UserProfile


SITE_ENGINEER_RULES = {
    "dashboard": "view", "projects": "view", "tasks": "view edit",
    "documents": "view create", "inspections": "view create",
    "site_attendance": "view create", "notifications": "view",
}

OFFICE_MANAGER_RULES = {
    "dashboard": "view", "projects": "view", "tasks": "view create edit approve",
    "documents": "view create approve", "inspections": "view create edit approve",
    "site_attendance": "view create", "notifications": "view",
    "finance": "view create edit approve", "reports": "view",
}


class Command(BaseCommand):
    help = "Create the built-in roles and module/action permission catalogue."

    ROLE_RULES = {
        "admin": ("Admin", "company", "all"),
        "office-manager": ("Office Manager", "project", OFFICE_MANAGER_RULES),
        "sub-admin": ("Sub Admin", "project", {
            "dashboard": "view", "projects": "view", "tasks": "view create edit approve",
            "documents": "view create approve", "inspections": "view create edit approve",
            "site_attendance": "view create", "notifications": "view",
            "finance": "view create edit approve export", "reports": "view export",
        }),
        "tl": ("TL", "project", {
            "dashboard": "view", "projects": "view", "tasks": "view create edit approve",
            "documents": "view create approve", "inspections": "view create edit approve",
            "site_attendance": "view create", "notifications": "view",
            "finance": "view create edit approve", "reports": "view",
        }),
        "re": ("RE", "project", {
            "dashboard": "view", "projects": "view", "tasks": "view edit approve",
            "documents": "view create", "inspections": "view create edit approve",
            "site_attendance": "view create", "notifications": "view",
            "finance": "view create edit approve", "reports": "view",
        }),
        "sector-expert": ("Sector Expert", "project", SITE_ENGINEER_RULES),
        "site-engineer": ("Site Engineer", "project", SITE_ENGINEER_RULES),
        "project-coordinator": ("Project Coordinator", "project", OFFICE_MANAGER_RULES),
        "client": ("Client", "project", {
            "dashboard": "view", "projects": "view", "tasks": "view",
            "documents": "view", "inspections": "view", "notifications": "view",
        }),
    }

    def add_arguments(self, parser):
        parser.add_argument("--assign-username", help="Give this existing user the Admin app role.")

    def handle(self, *args, **options):
        CompanySettings.objects.get_or_create(pk=1)
        permissions = {}
        for module, _ in ModulePermission.MODULES:
            for action, _ in ModulePermission.ACTIONS:
                permission, _ = ModulePermission.objects.get_or_create(module=module, action=action)
                permissions[(module, action)] = permission

        for slug, (name, scope, rules) in self.ROLE_RULES.items():
            role, _ = Role.objects.update_or_create(slug=slug, defaults={"name": name, "scope": scope})
            if rules == "all":
                allowed = list(permissions.values())
            else:
                allowed = [
                    permissions[(module, action)]
                    for module, actions in rules.items()
                    for action in actions.split()
                ]
            role.permissions.set(allowed)
            if slug == "project-coordinator":
                role.description = "Office Manager permissions, with access to multiple assigned projects."
                role.save(update_fields=["description"])
            self.stdout.write(f"Configured {name}")

        username = options.get("assign_username")
        if username:
            user_model = get_user_model()
            try:
                user = user_model.objects.get(username=username)
            except user_model.DoesNotExist as exc:
                raise CommandError(f"No user exists with username {username!r}.") from exc
            role = Role.objects.get(slug="admin")
            UserProfile.objects.update_or_create(user=user, defaults={"role": role})
            self.stdout.write(self.style.SUCCESS(f"Assigned the Admin app role to {username}"))
        self.stdout.write(self.style.SUCCESS("Built-in access roles are ready."))

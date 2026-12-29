"""Central access checks. Every project lookup must go through this module."""
from functools import wraps

from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied
from django.http import Http404

from .models import MULTI_PROJECT_ROLE_SLUGS, Project, ProjectMembership, UserProfile

TASK_ASSIGNMENT_LEVELS = {
    "admin": 0,
    "sub-admin": 1,
    "project-coordinator": 2,
    "tl": 3,
    "office-manager": 3,
    "re": 4,
    "sector-expert": 5,
    "site-engineer": 6,
}

RA_BILL_ROLE_SLUGS = {"admin", "sub-admin", "project-coordinator", "tl", "office-manager", "re"}
PROJECT_COMPLETION_EDITOR_ROLE_SLUGS = {"admin", "sub-admin", "project-coordinator", "tl", "office-manager"}
PROJECT_OVERVIEW_EDITOR_ROLE_SLUGS = {
    "admin", "sub-admin", "project-coordinator", "office-manager", "tl",
}
MONTHLY_REVIEW_ROLE_SLUGS = {
    "admin", "sub-admin", "project-coordinator", "office-manager", "tl",
    "re", "sector-expert", "site-engineer",
}
MONTHLY_REVIEW_ASSIGNER_ROLE_SLUGS = {"sub-admin", "project-coordinator"}
MONTHLY_REVIEW_ASSIGNEE_ROLE_SLUGS = {"office-manager", "tl"}
PREVIEW_ACTION_ROLE_SLUGS = {"admin", "sub-admin", "project-coordinator"}


def profile_for(user):
    if not user.is_authenticated:
        return None
    return UserProfile.objects.select_related("role").filter(user=user).first()


def role_for(user):
    profile = profile_for(user)
    return profile.role if profile else None


def is_admin(user):
    if not user.is_authenticated or not user.is_active:
        return False
    if user.is_superuser:
        return True
    role = role_for(user)
    return role is not None and role.slug == "admin"


def is_sub_admin(user):
    if not user.is_authenticated or not user.is_active or is_admin(user):
        return False
    role = role_for(user)
    return role is not None and role.slug == "sub-admin"


def can_edit_project_completion(user):
    if not user.is_authenticated or not user.is_active:
        return False
    if user.is_superuser:
        return True
    role = role_for(user)
    return role is not None and role.slug in PROJECT_COMPLETION_EDITOR_ROLE_SLUGS


def can_post_project_remarks(user, project):
    return has_project_permission(user, project, "projects", "view")


def can_delete_project_remarks(user):
    if not user.is_authenticated or not user.is_active:
        return False
    return is_admin(user) or is_sub_admin(user)


def can_upload_mobilization_documents(user):
    if not user.is_authenticated or not user.is_active:
        return False
    if user.is_superuser:
        return True
    role = role_for(user)
    return role is not None and role.slug in {"admin", "office-manager", "project-coordinator"}


def can_manage_mobilization_requirements(user):
    if not user.is_authenticated or not user.is_active:
        return False
    if user.is_superuser:
        return True
    role = role_for(user)
    return role is not None and role.slug in {
        "admin", "sub-admin", "project-coordinator", "office-manager", "tl",
    }


def can_access_ra_bills(user):
    if not user.is_authenticated or not user.is_active:
        return False
    if user.is_superuser:
        return True
    role = role_for(user)
    return role is not None and role.slug in RA_BILL_ROLE_SLUGS


def can_view_audit_history(user):
    """Audit history is company-wide for Admin and project-scoped for OM, PC, and Sub Admin."""
    if not user.is_authenticated or not user.is_active:
        return False
    if is_admin(user):
        return True
    role = role_for(user)
    return role is not None and role.slug in {"office-manager", "sub-admin", "project-coordinator"}


def can_manage_inspection_setup(user, project):
    """Admin has company access; project managers work within their assignments."""
    if is_admin(user):
        return True
    role = role_for(user)
    return (
        role is not None
        and role.slug in {"office-manager", "tl", "sub-admin", "project-coordinator"}
        and has_project_permission(user, project, "inspections", "edit")
    )


def task_assignees_for(actor, project):
    """Active project members below the actor in the task assignment hierarchy."""
    user_model = get_user_model()
    if not actor.is_authenticated or not actor.is_active:
        return user_model.objects.none()

    if is_admin(actor):
        minimum_level = 0
    else:
        actor_role = role_for(actor)
        if actor_role is None or actor_role.slug not in TASK_ASSIGNMENT_LEVELS:
            return user_model.objects.none()
        minimum_level = TASK_ASSIGNMENT_LEVELS[actor_role.slug]

    allowed_roles = [
        slug for slug, level in TASK_ASSIGNMENT_LEVELS.items()
        if level > minimum_level
    ]
    if not allowed_roles:
        return user_model.objects.none()

    member_ids = ProjectMembership.objects.filter(
        project=project,
        active=True,
        user__is_active=True,
    ).values_list("user_id", flat=True)
    return user_model.objects.filter(
        pk__in=member_ids,
        is_active=True,
        is_superuser=False,
        business_profile__role__slug__in=allowed_roles,
    ).exclude(
        business_profile__role__slug="admin",
    ).distinct()


def has_module_permission(user, module, action="view"):
    if not user.is_authenticated or not user.is_active:
        return False
    if user.is_superuser:
        return True
    role = role_for(user)
    if role is None:
        return False
    return role.permissions.filter(module=module, action=action).exists()


def accessible_projects(user):
    """Return only projects visible to this user; use for lists and object lookups."""
    projects = Project.objects.all()
    if not user.is_authenticated:
        return projects.none()
    if is_admin(user):
        return projects
    role = role_for(user)
    if role is None or not has_module_permission(user, "projects", "view"):
        return projects.none()
    if role.slug not in MULTI_PROJECT_ROLE_SLUGS and not has_valid_project_assignment(user):
        return projects.none()
    return projects.filter(memberships__user=user, memberships__active=True).distinct()


def can_access_project(user, project):
    if not user.is_authenticated or not user.is_active:
        return False
    if is_admin(user):
        return True
    role = role_for(user)
    if role is None:
        return False
    if role.slug not in MULTI_PROJECT_ROLE_SLUGS and ProjectMembership.objects.filter(
        user=user,
        active=True,
    ).count() > 1:
        return False
    return ProjectMembership.objects.filter(project=project, user=user, active=True).exists()


def can_edit_project_outstanding_issue(user, project):
    """Admin is always an editor; the other designated roles need project membership."""
    if not user.is_authenticated or not user.is_active:
        return False
    if is_admin(user):
        return True
    role = role_for(user)
    return (
        role is not None
        and role.slug in {"sub-admin", "project-coordinator", "office-manager", "tl"}
        and can_access_project(user, project)
    )


def can_access_monthly_reviews(user):
    """Monthly project reviews are an internal project-team workspace, not a client tab."""
    if not user.is_authenticated or not user.is_active:
        return False
    if is_admin(user):
        return True
    role = role_for(user)
    return bool(
        role
        and role.slug in MONTHLY_REVIEW_ROLE_SLUGS
        and has_module_permission(user, "projects", "view")
    )


def can_edit_monthly_review(user, review):
    if not can_access_monthly_reviews(user) or not can_access_project(user, review.project):
        return False
    if review.assigned_to_id is None and review.created_by_id == user.pk:
        return True
    role = role_for(user)
    return bool(role and role.slug in MONTHLY_REVIEW_ASSIGNEE_ROLE_SLUGS and review.assigned_to_id == user.pk)


def can_assign_monthly_reviews(user, project=None):
    if not user.is_authenticated or not user.is_active:
        return False
    if is_admin(user):
        return project is None or can_access_project(user, project)
    role = role_for(user)
    return bool(
        role
        and role.slug in MONTHLY_REVIEW_ASSIGNER_ROLE_SLUGS
        and has_module_permission(user, "projects", "view")
        and (project is None or can_access_project(user, project))
    )


def can_view_monthly_review(user, review):
    if not can_access_monthly_reviews(user) or not can_access_project(user, review.project):
        return False
    if can_assign_monthly_reviews(user, review.project):
        return True
    role = role_for(user)
    if role and role.slug in MONTHLY_REVIEW_ASSIGNEE_ROLE_SLUGS:
        return review.assigned_to_id == user.pk or (review.assigned_to_id is None and review.created_by_id == user.pk)
    return bool(role and role.slug in MONTHLY_REVIEW_ROLE_SLUGS)


def has_valid_project_assignment(user):
    if not user.is_authenticated or not user.is_active or is_admin(user):
        return True
    role = role_for(user)
    if role is None or role.slug in MULTI_PROJECT_ROLE_SLUGS:
        return True
    return ProjectMembership.objects.filter(user=user, active=True).count() <= 1


def can_download_project_data(user, project=None):
    """Admin and Sub Admin download globally; Clients only download their project's files."""
    if not user.is_authenticated or not user.is_active:
        return False
    if is_admin(user):
        return True
    if is_sub_admin(user):
        return project is None or can_access_project(user, project)
    role = role_for(user)
    return bool(role and role.slug == "client" and project is not None and can_access_project(user, project))


def can_use_preview_actions(user):
    """Show browser preview actions only to the three highest project roles."""
    if not user.is_authenticated or not user.is_active:
        return False
    if user.is_superuser or is_admin(user):
        return True
    role = role_for(user)
    return role is not None and role.slug in PREVIEW_ACTION_ROLE_SLUGS


def can_expand_file_preview(user):
    """Allow Clients to open file previews in a new tab without giving them the PDF toolbar."""
    if not user.is_authenticated or not user.is_active:
        return False
    if can_use_preview_actions(user):
        return True
    role = role_for(user)
    return role is not None and role.slug == "client"


def has_project_permission(user, project, module, action="view"):
    return has_module_permission(user, module, action) and can_access_project(user, project)


def can_manage_project_overview(user, project):
    """Allow the designated project leadership roles to edit scope, stretches, and layout."""
    if not user.is_authenticated or not user.is_active:
        return False
    if is_admin(user):
        return True
    role = role_for(user)
    return (
        role is not None
        and role.slug in PROJECT_OVERVIEW_EDITOR_ROLE_SLUGS
        and has_project_permission(user, project, "projects", "view")
    )


def require_module_permission(module, action="view"):
    def decorator(view_func):
        @wraps(view_func)
        def wrapped(request, *args, **kwargs):
            if not has_module_permission(request.user, module, action):
                raise PermissionDenied("You do not have permission to perform this action.")
            return view_func(request, *args, **kwargs)

        return wrapped

    return decorator


def project_or_404(user, project_id):
    """Resolve a project only within the caller's allowed queryset."""
    try:
        return accessible_projects(user).get(pk=project_id)
    except Project.DoesNotExist as exc:
        raise Http404("Project not found.") from exc

from functools import wraps

from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Q
from django.forms import inlineformset_factory
from django.shortcuts import get_object_or_404, redirect, render

from .admin import business_admin_site
from .forms import (
    ADMIN_ASSIGNABLE_ROLE_SLUGS,
    AdminProjectMembershipForm,
    AdminProjectMembershipFormSet,
    AdminUserForm,
)
from .models import AuditLog, Project, ProjectMembership, Role, SupportConversation, UserProfile
from .permissions import is_admin


User = get_user_model()
ProjectMembershipFormSet = inlineformset_factory(
    User,
    ProjectMembership,
    form=AdminProjectMembershipForm,
    formset=AdminProjectMembershipFormSet,
    fields=("project", "project_role", "active"),
    extra=1,
    can_delete=True,
    fk_name="user",
)


def admin_required(view_func):
    @wraps(view_func)
    @login_required
    def wrapped(request, *args, **kwargs):
        if not is_admin(request.user):
            raise PermissionDenied
        return view_func(request, *args, **kwargs)
    return wrapped


def _user_role_slug(form, user):
    role = form.cleaned_data.get("role") if hasattr(form, "cleaned_data") else None
    if role:
        return role.slug
    raw_role = form.data.get("role") if form.is_bound else None
    if raw_role:
        role = Role.objects.filter(pk=raw_role, slug__in=ADMIN_ASSIGNABLE_ROLE_SLUGS).first()
        if role:
            return role.slug
    try:
        return user.business_profile.role.slug
    except UserProfile.DoesNotExist:
        return ""


def _record_admin_user_change(request, user, action, project=None):
    try:
        profile = user.business_profile
        role_name = profile.role.name if profile.role_id else "Unassigned"
    except UserProfile.DoesNotExist:
        role_name = "Unassigned"
    AuditLog.objects.create(
        actor=request.user,
        project=project,
        action=f"admin.user.{action}"[:80],
        object_type="User",
        object_id=str(user.pk),
        details=f"{user.username} · {role_name}"[:500],
        ip_address=request.META.get("REMOTE_ADDR") or None,
    )


def _record_membership_changes(request, formset):
    for action, objects in (
        ("created", getattr(formset, "new_objects", [])),
        ("updated", [obj for obj, _fields in getattr(formset, "changed_objects", [])]),
        ("deleted", getattr(formset, "deleted_objects", [])),
    ):
        for membership in objects:
            AuditLog.objects.create(
                actor=request.user,
                project=membership.project,
                action=f"admin.projectmembership.{action}"[:80],
                object_type="ProjectMembership",
                object_id=str(membership.pk),
                details=str(membership)[:500],
                ip_address=request.META.get("REMOTE_ADDR") or None,
            )


@admin_required
def admin_dashboard(request):
    app_list = business_admin_site.get_app_list(request)
    context = {
        "app_list": app_list,
        "user_count": User.objects.filter(is_superuser=False).count(),
        "active_user_count": User.objects.filter(is_superuser=False, is_active=True).count(),
        "project_count": Project.objects.count(),
        "membership_count": ProjectMembership.objects.filter(active=True).count(),
        "open_message_count": SupportConversation.objects.filter(status="open").count(),
        "page_heading": "Administration",
    }
    return render(request, "business/admin_dashboard.html", context)


@admin_required
def admin_user_list(request):
    users = User.objects.select_related("business_profile__role").prefetch_related(
        "project_memberships__project",
    ).order_by("first_name", "last_name", "username")
    query = request.GET.get("q", "").strip()
    role_slug = request.GET.get("role", "").strip()
    status = request.GET.get("status", "").strip()
    if query:
        users = users.filter(
            Q(username__icontains=query)
            | Q(first_name__icontains=query)
            | Q(last_name__icontains=query)
            | Q(email__icontains=query)
            | Q(business_profile__role__name__icontains=query)
            | Q(project_memberships__project__name__icontains=query)
            | Q(project_memberships__project__code__icontains=query)
        ).distinct()
    if role_slug in ADMIN_ASSIGNABLE_ROLE_SLUGS:
        users = users.filter(business_profile__role__slug=role_slug)
    if status == "active":
        users = users.filter(is_active=True)
    elif status == "inactive":
        users = users.filter(is_active=False)
    page = Paginator(users, 30).get_page(request.GET.get("page"))
    return render(request, "business/admin_user_list.html", {
        "page_obj": page,
        "users": page.object_list,
        "query": query,
        "selected_role": role_slug,
        "selected_status": status,
        "roles": Role.objects.filter(slug__in=ADMIN_ASSIGNABLE_ROLE_SLUGS),
    })


@admin_required
def admin_user_create(request):
    user = User()
    form = AdminUserForm(request.POST or None, instance=user)
    role_slug = _user_role_slug(form, user)
    formset = ProjectMembershipFormSet(
        request.POST or None,
        instance=user,
        prefix="projects",
        role_slug=role_slug,
    )
    if request.method == "POST":
        user_form_valid = form.is_valid()
        role_slug = _user_role_slug(form, user)
        formset = ProjectMembershipFormSet(
            request.POST,
            instance=user,
            prefix="projects",
            role_slug=role_slug,
        )
        memberships_valid = formset.is_valid()
        if user_form_valid and memberships_valid:
            with transaction.atomic():
                user = form.save()
                formset.instance = user
                formset.save()
                _record_membership_changes(request, formset)
                _record_admin_user_change(request, user, "created")
            messages.success(request, f"User {user.username} was created.")
            return redirect("admin_user_list")
    return render(request, "business/admin_user_form.html", {
        "form": form,
        "membership_formset": formset,
        "is_create": True,
    })


@admin_required
def admin_user_edit(request, user_id):
    user = get_object_or_404(User.objects.filter(is_superuser=False), pk=user_id)
    form = AdminUserForm(request.POST or None, instance=user)
    role_slug = _user_role_slug(form, user)
    formset = ProjectMembershipFormSet(
        request.POST or None,
        instance=user,
        prefix="projects",
        role_slug=role_slug,
    )
    if request.method == "POST":
        user_form_valid = form.is_valid()
        role_slug = _user_role_slug(form, user)
        formset = ProjectMembershipFormSet(
            request.POST,
            instance=user,
            prefix="projects",
            role_slug=role_slug,
        )
        memberships_valid = formset.is_valid()
        if user_form_valid and memberships_valid:
            new_role = form.cleaned_data["role"]
            try:
                previous_role_slug = user.business_profile.role.slug
            except UserProfile.DoesNotExist:
                previous_role_slug = ""
            if user.is_active and previous_role_slug == "admin":
                remains_admin = new_role.slug == "admin" and form.cleaned_data["is_active"]
                another_admin_exists = User.objects.filter(is_active=True).filter(
                    Q(is_superuser=True) | Q(business_profile__role__slug="admin"),
                ).exclude(pk=user.pk).exists()
                if not remains_admin and not another_admin_exists:
                    form.add_error("role", "Keep at least one active Admin account in the system.")
                    user_form_valid = False
            if user_form_valid:
                with transaction.atomic():
                    user = form.save()
                    formset.instance = user
                    formset.save()
                    _record_membership_changes(request, formset)
                    _record_admin_user_change(request, user, "updated")
                messages.success(request, f"User {user.username} was updated.")
                return redirect("admin_user_list")
    return render(request, "business/admin_user_form.html", {
        "form": form,
        "membership_formset": formset,
        "is_create": False,
        "managed_user": user,
    })

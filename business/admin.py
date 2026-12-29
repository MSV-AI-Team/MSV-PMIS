from django.contrib import admin
from django.contrib.admin.forms import AdminAuthenticationForm
from django.contrib.admin.sites import AdminSite
from django.contrib.auth.admin import UserAdmin as DjangoUserAdmin
from django.contrib.auth.models import User
from django import forms
from django.core.exceptions import ValidationError

from .authentication import RateLimitedAuthenticationMixin
from .forms import ProjectAdminForm
from .models import (
    AuditLog, CompanySettings, Document, ExternalProjectPerson, FinancialRecord, IncomingPayment, LoginThrottle,
    Inspection, InspectionAttachment, InspectionChecklistItem, InspectionResult, InspectionStage,
    ModulePermission, Notification, Observation, Project, ProjectAttendance,
    ProjectMembership, ProjectRemark, ProjectStretch, Role, SupportConversation, SupportMessage,
    Task, TaskAttachment, UserProfile,
)
from .permissions import is_admin
from .formatters import format_indian_cost


class RoleAdminAuthenticationForm(RateLimitedAuthenticationMixin, AdminAuthenticationForm):
    """Allow the app's Admin role to use Django admin without a staff flag."""

    def confirm_login_allowed(self, user):
        if not user.is_active:
            raise ValidationError("This account is inactive.", code="inactive")
        if not is_admin(user):
            raise ValidationError("The Admin app role is required to sign in here.", code="admin_role_required")


class BusinessAdminSite(AdminSite):
    site_header = "MSV Inc administration"
    site_title = "MSV Inc admin"
    index_title = "Business administration"
    login_form = RoleAdminAuthenticationForm

    def has_permission(self, request):
        return is_admin(request.user)


business_admin_site = BusinessAdminSite(name="admin")


class AdminOnlyMixin:
    """Restrict administrative CRUD to the app Admin role and audit changes."""

    def has_module_permission(self, request):
        return is_admin(request.user)

    def has_view_permission(self, request, obj=None):
        return is_admin(request.user)

    def has_add_permission(self, request):
        return is_admin(request.user)

    def has_change_permission(self, request, obj=None):
        return is_admin(request.user)

    def has_delete_permission(self, request, obj=None):
        return is_admin(request.user)

    def _write_audit(self, request, action, obj):
        if isinstance(obj, AuditLog):
            return
        project = getattr(obj, "project", None)
        if project is None and getattr(obj, "inspection_id", None):
            project = obj.inspection.project
        if project is None and getattr(obj, "task_id", None):
            project = obj.task.project
        if isinstance(obj, Project):
            project = obj
        AuditLog.objects.create(
            actor=request.user,
            project=project if isinstance(project, Project) else None,
            action=f"admin.{obj._meta.model_name}.{action}"[:80],
            object_type=obj.__class__.__name__,
            object_id=str(obj.pk),
            details=str(obj)[:500],
            ip_address=request.META.get("REMOTE_ADDR"),
        )

    def save_model(self, request, obj, form, change):
        action = "updated" if change else "created"
        super().save_model(request, obj, form, change)
        self._write_audit(request, action, obj)

    def save_related(self, request, form, formsets, change):
        super().save_related(request, form, formsets, change)
        for formset in formsets:
            for obj in getattr(formset, "new_objects", []):
                self._write_audit(request, "created", obj)
            for obj, _changed_fields in getattr(formset, "changed_objects", []):
                self._write_audit(request, "updated", obj)
            for obj in getattr(formset, "deleted_objects", []):
                self._write_audit(request, "deleted", obj)

    def delete_model(self, request, obj):
        self._write_audit(request, "deleted", obj)
        super().delete_model(request, obj)

    def delete_queryset(self, request, queryset):
        for obj in queryset:
            self._write_audit(request, "deleted", obj)
        super().delete_queryset(request, queryset)


STANDARD_ROLE_SLUGS = (
    "admin",
    "sub-admin",
    "office-manager",
    "tl",
    "project-coordinator",
    "re",
    "sector-expert",
    "site-engineer",
    "client",
)


class StandardRoleChoicesMixin:
    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == "role":
            kwargs["queryset"] = Role.objects.filter(slug__in=STANDARD_ROLE_SLUGS)
        return super().formfield_for_foreignkey(db_field, request, **kwargs)


class UserProfileAdminForm(forms.ModelForm):
    class Meta:
        model = UserProfile
        fields = "__all__"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["phone"].label = "Mobile number"
        self.fields["phone"].help_text = "Required for every role except Client."

    def clean(self):
        cleaned_data = super().clean()
        if not self.has_changed():
            return cleaned_data
        role = cleaned_data.get("role")
        phone = (cleaned_data.get("phone") or "").strip()
        cleaned_data["phone"] = phone
        if not phone and not (role and role.slug == "client"):
            self.add_error("phone", "Enter a mobile number. This field is optional only for Client accounts.")
        return cleaned_data


class ProfileInline(StandardRoleChoicesMixin, admin.StackedInline):
    model = UserProfile
    form = UserProfileAdminForm
    fk_name = "user"
    can_delete = False
    extra = 1
    max_num = 1


class UserAdmin(AdminOnlyMixin, DjangoUserAdmin):
    inlines = [ProfileInline]
    list_display = ("username", "email", "first_name", "last_name", "app_role", "is_active")
    search_fields = ("username", "first_name", "last_name", "email", "business_profile__role__name")
    list_filter = ("is_active", "business_profile__role")

    def get_queryset(self, request):
        return super().get_queryset(request).select_related("business_profile__role")

    @admin.display(description="App role", ordering="business_profile__role__name")
    def app_role(self, obj):
        try:
            role = obj.business_profile.role
        except UserProfile.DoesNotExist:
            return "Unassigned"
        return role.name if role else "Unassigned"


business_admin_site.register(User, UserAdmin)


class UserProfileAdmin(StandardRoleChoicesMixin, AdminOnlyMixin, admin.ModelAdmin):
    form = UserProfileAdminForm
    list_display = ("user", "role", "phone")
    list_filter = ("role",)
    search_fields = ("user__username", "user__first_name", "user__last_name")


class RoleAdmin(AdminOnlyMixin, admin.ModelAdmin):
    list_display = ("name", "slug", "scope", "description")
    search_fields = ("name", "slug")
    readonly_fields = ("name", "slug", "scope", "description", "permissions")

    def get_queryset(self, request):
        return super().get_queryset(request).filter(slug__in=STANDARD_ROLE_SLUGS)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


business_admin_site.register(Role, RoleAdmin)
business_admin_site.register(UserProfile, UserProfileAdmin)


class MembershipInline(admin.TabularInline):
    model = ProjectMembership
    extra = 1
    verbose_name = "project team member"
    verbose_name_plural = "project team members"


class ProjectStretchInline(admin.StackedInline):
    model = ProjectStretch
    extra = 1
    fields = (
        "name", "scope_of_work", "physical_completion_percent",
        "financial_completion_percent", "salient_issues",
    )


class ProjectAdmin(AdminOnlyMixin, admin.ModelAdmin):
    form = ProjectAdminForm
    list_display = (
        "code", "name", "formatted_cost", "physical_completion_percent",
        "financial_completion_percent", "client_name", "attendance_enabled", "status", "due_date",
    )
    list_filter = ("status", "attendance_enabled")
    search_fields = ("code", "name", "client_name")
    inlines = [MembershipInline, ProjectStretchInline]

    @admin.display(description="Cost", ordering="cost")
    def formatted_cost(self, obj):
        return format_indian_cost(obj.cost)


class ProjectRemarkAdmin(AdminOnlyMixin, admin.ModelAdmin):
    list_display = ("project", "author", "created_at")
    list_filter = ("created_at",)
    search_fields = ("project__name", "project__code", "author__username", "text")
    readonly_fields = ("created_at",)


class ExternalProjectPersonAdmin(AdminOnlyMixin, admin.ModelAdmin):
    list_display = ("name", "project", "designation", "organization", "mobile_number", "active", "added_by")
    list_filter = ("active", "project")
    search_fields = ("name", "designation", "organization", "mobile_number", "project__name", "project__code")
    readonly_fields = ("added_by", "created_at", "updated_at")


class SupportConversationAdmin(AdminOnlyMixin, admin.ModelAdmin):
    list_display = ("subject", "kind", "user_identifier", "user", "status", "updated_at")
    list_filter = ("kind", "status", "created_at")
    search_fields = ("subject", "user_identifier", "user__username", "user__email")
    readonly_fields = ("access_token_hash", "request_ip", "created_at", "updated_at")


class SupportMessageAdmin(AdminOnlyMixin, admin.ModelAdmin):
    list_display = ("conversation", "sender_side", "sender", "created_at")
    list_filter = ("sender_side", "created_at")
    search_fields = ("conversation__subject", "conversation__user_identifier", "body")
    readonly_fields = ("conversation", "sender", "sender_side", "body", "created_at")

    def has_add_permission(self, request):
        return False


class TaskAdmin(AdminOnlyMixin, admin.ModelAdmin):
    list_display = ("title", "project", "assigned_to", "status", "priority", "due_date")
    list_filter = ("status", "priority", "project")
    search_fields = ("title", "project__name", "assigned_to__username")
    exclude = ("parent",)

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == "assigned_to":
            kwargs["queryset"] = User.objects.filter(
                is_active=True,
                is_superuser=False,
                business_profile__role__slug__in=(
                    "sub-admin", "project-coordinator", "tl", "office-manager", "re", "sector-expert", "site-engineer",
                ),
            )
        return super().formfield_for_foreignkey(db_field, request, **kwargs)


class DocumentAdmin(AdminOnlyMixin, admin.ModelAdmin):
    list_display = ("title", "project", "owner", "version", "uploaded_at")
    list_filter = ("project", "document_type")
    search_fields = ("title", "original_name", "owner__username")

    def has_delete_permission(self, request, obj=None):
        return False


class ChecklistInline(admin.TabularInline):
    model = InspectionChecklistItem
    extra = 1


class InspectionStageAdmin(AdminOnlyMixin, admin.ModelAdmin):
    list_display = ("name", "project", "position")
    inlines = [ChecklistInline]


class InspectionAdmin(AdminOnlyMixin, admin.ModelAdmin):
    list_display = ("title", "project", "stage", "inspector", "inspected_on", "status")
    list_filter = ("status", "project", "stage")
    search_fields = ("title", "project__name", "inspector__username")


class AuditLogAdmin(AdminOnlyMixin, admin.ModelAdmin):
    list_display = ("created_at", "actor", "project", "action", "object_type", "object_id")
    list_filter = ("action", "object_type", "project")
    search_fields = ("actor__username", "project__code", "project__name", "object_id", "details")
    readonly_fields = ("actor", "project", "action", "object_type", "object_id", "details", "created_at", "ip_address")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def save_model(self, request, obj, form, change):
        raise PermissionError("Audit log records cannot be edited.")

    def delete_model(self, request, obj):
        raise PermissionError("Audit log records cannot be deleted.")

    def delete_queryset(self, request, queryset):
        raise PermissionError("Audit log records cannot be deleted.")


for model, model_admin in [
    (Project, ProjectAdmin),
    (ExternalProjectPerson, ExternalProjectPersonAdmin),
    (SupportConversation, SupportConversationAdmin),
    (SupportMessage, SupportMessageAdmin),
    (ProjectRemark, ProjectRemarkAdmin),
    (Task, TaskAdmin),
    (Document, DocumentAdmin),
    (InspectionStage, InspectionStageAdmin),
    (Inspection, InspectionAdmin),
    (AuditLog, AuditLogAdmin),
]:
    business_admin_site.register(model, model_admin)


for model in [
    CompanySettings, ModulePermission,
    ProjectMembership, ProjectAttendance, TaskAttachment, InspectionAttachment,
    InspectionChecklistItem, InspectionResult, Observation, Notification,
    FinancialRecord, IncomingPayment, LoginThrottle,
]:
    business_admin_site.register(model, type(f"{model.__name__}Admin", (AdminOnlyMixin, admin.ModelAdmin), {}))

import csv
import logging
import mimetypes
import zipfile
from copy import deepcopy
from decimal import Decimal
from io import BytesIO
from pathlib import Path
from urllib.parse import urlencode
from xml.sax.saxutils import escape

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Avg, Count, Prefetch, Q, Sum
from django.http import HttpResponse, Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.dateparse import parse_date
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from .forms import DocumentForm, ExternalProjectPersonForm, FinancialRecordForm, IncomingPaymentForm, InspectionAttachmentForm, InspectionChecklistItemForm, InspectionForm, InspectionResultFormSet, InspectionStageForm, MobilizationCVForm, MobilizationPositionRequirementForm, MonthlyProjectReviewForm, MonthlyReviewAssignmentForm, MyProfileForm, ObservationForm, PaymentDocumentForm, ProjectAttendanceForm, ProjectFeatureFormSet, ProjectOutstandingIssueForm, ProjectOutstandingSummaryFormSet, ProjectOverviewForm, ProjectProgressForm, ProjectRemarkForm, ProjectStretchFormSet, ReviewDecisionForm, TaskForm, TaskStatusForm
from .models import AuditLog, Document, ExternalProjectPerson, FinancialRecord, IncomingPayment, Inspection, InspectionAttachment, InspectionResult, MobilizationPositionRequirement, MonthlyProjectReview, Notification, Observation, Project, ProjectAttendance, ProjectMembership, ProjectOutstandingIssue, ProjectOutstandingSummaryItem, ProjectRemark, Task, TaskAttachment, UserProfile, file_preview_type
from .error_handling import atomic_for_write_methods, private_file_response
from .notification_services import (
    clear_daily_attendance_reminders,
    dpr_upload_url,
    sync_overdue_dpr_reminders,
)
from .permissions import (
    accessible_projects,
    can_access_ra_bills,
    can_access_monthly_reviews,
    can_assign_monthly_reviews,
    can_edit_monthly_review,
    can_view_monthly_review,
    can_download_project_data,
    can_edit_project_completion,
    can_edit_project_outstanding_issue,
    can_manage_inspection_setup,
    can_manage_project_overview,
    can_delete_project_remarks,
    can_manage_mobilization_requirements,
    can_post_project_remarks,
    can_upload_mobilization_documents,
    can_view_audit_history,
    has_module_permission,
    has_project_permission,
    is_admin,
    profile_for,
    project_or_404,
    require_module_permission,
    role_for,
)
from .monthly_review_schema import SECTIONS as MONTHLY_REVIEW_SECTIONS
from .monthly_review_word import build_monthly_review_docx, monthly_review_filename


logger = logging.getLogger("business")
SINGLE_PROJECT_DASHBOARD_ROLES = {"tl", "office-manager", "re", "sector-expert", "site-engineer", "client"}


def _document_review_status_for(user):
    return "approved" if is_admin(user) else "pending"


@require_GET
def offline_page(request):
    return render(request, "business/offline.html")


@require_GET
def service_worker(request):
    worker_path = Path(settings.STATICFILES_DIRS[0]) / "business" / "service-worker.js"
    response = HttpResponse(worker_path.read_text(encoding="utf-8"), content_type="application/javascript")
    response["Service-Worker-Allowed"] = "/"
    response["Cache-Control"] = "no-cache"
    return response


def audit(request, action, obj, details=""):
    project = obj if isinstance(obj, Project) else getattr(obj, "project", None)
    if project is None and getattr(obj, "inspection_id", None):
        project = obj.inspection.project
    if project is None and getattr(obj, "task_id", None):
        project = obj.task.project
    if project is None and getattr(obj, "stage_id", None):
        project = obj.stage.project
    AuditLog.objects.create(
        actor=request.user,
        project=project if isinstance(project, Project) else None,
        action=action,
        object_type=obj.__class__.__name__,
        object_id=str(obj.pk),
        details=details[:500],
        ip_address=request.META.get("REMOTE_ADDR"),
    )


def private_project_file_response(
    request,
    *,
    file_field,
    resource_name,
    filename,
    content_type,
    project,
    module,
    preview_type,
    audit_object,
):
    """Serve previews inline and reserve file downloads for Admin/Sub Admin."""
    if project is not None and not has_project_permission(request.user, project, module, "view"):
        raise PermissionDenied
    if project is None and not has_module_permission(request.user, module, "view"):
        raise PermissionDenied

    preview = request.GET.get("preview") == "1" and bool(preview_type)
    can_download = can_download_project_data(request.user, project)
    if not can_download:
        fetch_site = request.headers.get("Sec-Fetch-Site", "")
        if not preview or fetch_site == "cross-site":
            audit(request, "file.access_denied", audit_object, details="Download or standalone file access blocked by role policy.")
            raise PermissionDenied("Download access is limited by role and project assignment. Other roles can preview supported files in the app.")
    elif not preview:
        audit(request, "file.downloaded", audit_object, details=filename)

    return private_file_response(
        file_field,
        resource_name=resource_name,
        filename=filename,
        content_type=content_type,
        as_attachment=not preview,
        allow_same_origin_frame=preview and content_type == "application/pdf",
    )


@login_required
@require_module_permission("dashboard", "view")
def dashboard(request):
    sync_overdue_dpr_reminders(request.user)
    projects = accessible_projects(request.user)
    role = role_for(request.user)
    active_projects = projects.filter(status="active")
    single_project_dashboard = bool(role and role.slug in SINGLE_PROJECT_DASHBOARD_ROLES)
    multi_project_dashboard = is_admin(request.user) or bool(role and role.slug in {"sub-admin", "project-coordinator"})
    tasks = Task.objects.filter(project__in=projects)
    my_tasks = (
        tasks.filter(assigned_to=request.user)
        if not multi_project_dashboard and has_module_permission(request.user, "tasks", "view")
        else Task.objects.none()
    )
    dashboard_projects = projects if multi_project_dashboard else Project.objects.none()
    requested_project_id = request.GET.get("project", "").strip()
    project_search = request.GET.get("project_search", "").strip()
    dashboard_search_results = (
        projects.filter(Q(name__icontains=project_search) | Q(code__icontains=project_search))
        if multi_project_dashboard and project_search
        else Project.objects.none()
    )
    dashboard_search_result_count = dashboard_search_results.count() if project_search and multi_project_dashboard else 0
    if requested_project_id.isdigit():
        dashboard_project = projects.filter(pk=requested_project_id).prefetch_related("stretches", "salient_features").first()
    elif single_project_dashboard:
        dashboard_project = projects.prefetch_related("stretches", "salient_features").first()
    elif multi_project_dashboard and dashboard_search_result_count == 1:
        dashboard_project = dashboard_search_results.prefetch_related("stretches", "salient_features").first()
    else:
        dashboard_project = None
    show_dashboard_stats = not single_project_dashboard and not (multi_project_dashboard and dashboard_project)
    dashboard_actions = {
        "update_progress": bool(dashboard_project and can_edit_project_completion(request.user)),
        "manage_overview": bool(dashboard_project and can_manage_project_overview(request.user, dashboard_project)),
        "create_task": bool(dashboard_project and has_project_permission(request.user, dashboard_project, "tasks", "create")),
        "create_document": bool(dashboard_project and has_project_permission(request.user, dashboard_project, "documents", "create")),
        "create_inspection": bool(dashboard_project and has_project_permission(request.user, dashboard_project, "inspections", "create")),
        "manage_inspections": bool(dashboard_project and can_manage_inspection_setup(request.user, dashboard_project)),
        "view_attendance": bool(
            dashboard_project and dashboard_project.attendance_enabled
            and has_project_permission(request.user, dashboard_project, "site_attendance", "view")
        ),
        "create_finance": bool(dashboard_project and has_project_permission(request.user, dashboard_project, "finance", "create")),
    }
    dashboard_project_sections = {
        "scope": bool(dashboard_project),
        "salient_issues": bool(dashboard_project),
        "stretches": bool(dashboard_project),
        "features": bool(dashboard_project),
        "layout": bool(dashboard_project),
        "tasks": bool(dashboard_project and has_project_permission(request.user, dashboard_project, "tasks", "view")),
        "documents": bool(dashboard_project and has_project_permission(request.user, dashboard_project, "documents", "view")),
        "mobilization": bool(
            dashboard_project
            and has_project_permission(request.user, dashboard_project, "projects", "view")
            and has_project_permission(request.user, dashboard_project, "documents", "view")
        ),
        "inspections": bool(dashboard_project and has_project_permission(request.user, dashboard_project, "inspections", "view")),
        "attendance": bool(
            dashboard_project and dashboard_project.attendance_enabled
            and has_project_permission(request.user, dashboard_project, "site_attendance", "view")
        ),
        "reports": bool(dashboard_project and has_module_permission(request.user, "reports", "view")),
        "finance": bool(dashboard_project and has_project_permission(request.user, dashboard_project, "finance", "view")),
        "monthly_reviews": bool(dashboard_project and can_access_monthly_reviews(request.user)),
        "notifications": bool(dashboard_project and has_module_permission(request.user, "notifications", "view")),
    }
    dashboard_project_tasks = Task.objects.none()
    dashboard_project_documents = Document.objects.none()
    dashboard_project_cvs = Document.objects.none()
    dashboard_project_members = ProjectMembership.objects.none()
    dashboard_project_external_people = ExternalProjectPerson.objects.none()
    dashboard_project_inspections = Inspection.objects.none()
    dashboard_project_attendance_today = 0
    dashboard_project_finance = FinancialRecord.objects.none()
    dashboard_project_monthly_reviews = []
    if dashboard_project:
        if dashboard_project_sections["tasks"]:
            dashboard_project_tasks = Task.objects.filter(project=dashboard_project).select_related("assigned_to")[:8]
        if dashboard_project_sections["documents"]:
            project_documents = Document.objects.filter(project=dashboard_project)
            if not can_access_ra_bills(request.user):
                project_documents = project_documents.exclude(document_type="ra_bills")
            if not has_project_permission(request.user, dashboard_project, "documents", "approve"):
                project_documents = project_documents.filter(Q(review_status="approved") | Q(owner=request.user))
            dashboard_project_documents = project_documents.select_related("owner")[:8]
        if dashboard_project_sections["mobilization"]:
            dashboard_project_members = ProjectMembership.objects.filter(
                project=dashboard_project, active=True, user__is_active=True,
            ).select_related("user").order_by("user__first_name", "user__last_name", "user__username")[:8]
            dashboard_project_external_people = ExternalProjectPerson.objects.filter(
                project=dashboard_project, active=True,
            ).order_by("name", "pk")[:8]
            cv_documents = Document.objects.filter(project=dashboard_project, document_type="cv")
            if not has_project_permission(request.user, dashboard_project, "documents", "approve"):
                cv_documents = cv_documents.filter(Q(review_status="approved") | Q(owner=request.user))
            dashboard_project_cvs = cv_documents.select_related("owner")[:8]
        if dashboard_project_sections["inspections"]:
            project_inspections = Inspection.objects.filter(project=dashboard_project)
            if not has_project_permission(request.user, dashboard_project, "inspections", "approve"):
                project_inspections = project_inspections.filter(Q(review_status="approved") | Q(inspector=request.user))
            dashboard_project_inspections = project_inspections.select_related("stage", "inspector")[:8]
        if dashboard_project_sections["attendance"]:
            dashboard_project_attendance_today = ProjectAttendance.objects.filter(
                project=dashboard_project,
                event_type="check_in",
                event_date=timezone.localdate(),
            ).values("employee_id").distinct().count()
        if dashboard_project_sections["finance"]:
            project_finance = FinancialRecord.objects.filter(project=dashboard_project)
            if not can_access_ra_bills(request.user):
                project_finance = project_finance.exclude(record_type__in={"ra_bill_soc", "ra_bills"})
            dashboard_project_finance = project_finance.select_related("created_by")[:8]
        if dashboard_project_sections["monthly_reviews"]:
            project_reviews = MonthlyProjectReview.objects.filter(project=dashboard_project).select_related("assigned_to")
            if role and role.slug in {"tl", "office-manager"}:
                project_reviews = project_reviews.filter(
                    Q(assigned_to=request.user)
                    | Q(assigned_to__isnull=True, created_by=request.user)
                )
            dashboard_project_monthly_reviews = [
                review for review in project_reviews[:8]
                if can_view_monthly_review(request.user, review)
            ]
    if not multi_project_dashboard and dashboard_project:
        my_tasks = my_tasks.filter(project=dashboard_project)
    recent_notifications = Notification.objects.filter(
        recipient=request.user,
        read_at__isnull=True,
        dismissed_at__isnull=True,
    )[:5] if has_module_permission(request.user, "notifications", "view") else Notification.objects.none()
    context = {
        "role": role,
        "profile": profile_for(request.user),
        "single_project_dashboard": single_project_dashboard,
        "multi_project_dashboard": multi_project_dashboard,
        "show_dashboard_stats": show_dashboard_stats,
        "dashboard_projects": dashboard_projects,
        "project_search": project_search,
        "dashboard_search_results": dashboard_search_results,
        "dashboard_search_result_count": dashboard_search_result_count,
        "dashboard_project": dashboard_project,
        "dashboard_project_sections": dashboard_project_sections,
        "dashboard_project_tasks": dashboard_project_tasks,
        "dashboard_project_documents": dashboard_project_documents,
        "dashboard_project_cvs": dashboard_project_cvs,
        "dashboard_project_members": dashboard_project_members,
        "dashboard_project_external_people": dashboard_project_external_people,
        "dashboard_project_inspections": dashboard_project_inspections,
        "dashboard_project_attendance_today": dashboard_project_attendance_today,
        "dashboard_project_finance": dashboard_project_finance,
        "dashboard_project_monthly_reviews": dashboard_project_monthly_reviews,
        "selected_project_id": str(dashboard_project.pk) if dashboard_project else "",
        "project_selection_invalid": bool(multi_project_dashboard and requested_project_id and not dashboard_project),
        "dashboard_actions": dashboard_actions,
        "dashboard_layout_preview_type": (
            file_preview_type(dashboard_project.layout_diagram.name)
            if dashboard_project and dashboard_project.layout_diagram
            else ""
        ),
        "projects": projects[:6],
        "my_tasks": my_tasks.exclude(status="done")[:8],
        "notifications": recent_notifications,
    }
    if not single_project_dashboard:
        context.update({
            "project_count": projects.count(),
            "active_project_count": active_projects.count(),
        })
        if not multi_project_dashboard:
            context.update({
                "my_task_count": my_tasks.count(),
                "pending_task_count": my_tasks.exclude(status="done").count(),
            })
    return render(request, "business/dashboard.html", context)


@login_required
@require_module_permission("projects", "view")
def project_list(request):
    projects = accessible_projects(request.user).annotate(
        member_count=Count("memberships", filter=Q(memberships__active=True, memberships__user__is_active=True))
    ).prefetch_related(Prefetch(
        "memberships",
        queryset=ProjectMembership.objects.filter(active=True, user__is_active=True).select_related("user"),
        to_attr="active_members",
    ))
    return render(request, "business/project_list.html", {"projects": projects})


@login_required
@require_GET
def project_layout_diagram(request, project_id):
    project = project_or_404(request.user, project_id)
    if not has_project_permission(request.user, project, "projects", "view"):
        raise PermissionDenied
    if not project.layout_diagram:
        raise Http404("Project layout diagram not found.")

    stored_name = project.layout_diagram.name
    extension = Path(stored_name).suffix.lower()
    filename = f"{project.code}-layout{extension}"
    content_type = mimetypes.guess_type(filename)[0] or "application/octet-stream"
    return private_project_file_response(
        request,
        file_field=project.layout_diagram,
        resource_name="Project layout diagram",
        filename=filename,
        content_type=content_type,
        project=project,
        module="projects",
        preview_type=file_preview_type(stored_name),
        audit_object=project,
    )


@login_required
@atomic_for_write_methods
def project_overview_update(request, project_id):
    project = project_or_404(request.user, project_id)
    if not can_manage_project_overview(request.user, project):
        raise PermissionDenied("Only Admin, Sub Admin, Project Coordinator, Office Manager, and TL can edit project overview details.")

    form = ProjectOverviewForm(request.POST or None, request.FILES or None, instance=project)
    stretch_formset = ProjectStretchFormSet(
        request.POST or None,
        instance=project,
        prefix="stretches",
    )
    feature_formset = ProjectFeatureFormSet(
        request.POST or None,
        instance=project,
        prefix="features",
    )
    if (
        request.method == "POST"
        and form.is_valid()
        and stretch_formset.is_valid()
        and feature_formset.is_valid()
    ):
        project = form.save()
        stretch_formset.save()
        feature_formset.save()
        audit(
            request,
            "project.overview_updated",
            project,
            details="Project division, total length, scope, salient issues, salient features, layout diagram, or stretches were updated.",
        )
        messages.success(request, "Project overview and stretches updated.")
        return redirect(f"{reverse('dashboard')}?project={project.pk}")

    return render(request, "business/project_overview_form.html", {
        "project": project,
        "form": form,
        "stretch_formset": stretch_formset,
        "feature_formset": feature_formset,
    })


@login_required
def project_detail(request, project_id):
    project = project_or_404(request.user, project_id)
    if not has_project_permission(request.user, project, "projects", "view"):
        raise PermissionDenied
    can_view_tasks = has_project_permission(request.user, project, "tasks", "view")
    can_view_documents = has_project_permission(request.user, project, "documents", "view")
    can_view_inspections = has_project_permission(request.user, project, "inspections", "view")
    can_view_attendance = project.attendance_enabled and has_project_permission(request.user, project, "site_attendance", "view")
    can_view_finance = has_project_permission(request.user, project, "finance", "view")
    tasks = Task.objects.filter(project=project).select_related("assigned_to") if can_view_tasks else Task.objects.none()
    document_queryset = Document.objects.filter(project=project)
    if not can_access_ra_bills(request.user):
        document_queryset = document_queryset.exclude(document_type="ra_bills")
    if not has_project_permission(request.user, project, "documents", "approve"):
        document_queryset = document_queryset.filter(Q(review_status="approved") | Q(owner=request.user))
    documents = document_queryset.select_related("owner")[:8] if can_view_documents else Document.objects.none()
    inspection_queryset = Inspection.objects.filter(project=project)
    if not has_project_permission(request.user, project, "inspections", "approve"):
        inspection_queryset = inspection_queryset.filter(Q(review_status="approved") | Q(inspector=request.user))
    inspections = inspection_queryset.select_related("stage", "inspector")[:8] if can_view_inspections else Inspection.objects.none()
    members = list(project.memberships.filter(active=True, user__is_active=True).select_related("user__business_profile__role"))
    project_designations = {}
    for membership in members:
        try:
            assigned_role = membership.user.business_profile.role
        except UserProfile.DoesNotExist:
            assigned_role = None
        project_designations[membership.user_id] = membership.project_role or (assigned_role.name if assigned_role else "Not specified")
    remarks = list(project.remarks.select_related("author__business_profile__role").all())
    for remark in remarks:
        author = remark.author
        remark.author_display_name = (author.get_full_name().strip() or author.username) if author else "Former user"
        remark.author_designation = project_designations.get(remark.author_id, "Not specified")
        try:
            remark.author_mobile_number = author.business_profile.phone if author else ""
            if author and remark.author_designation == "Not specified" and author.business_profile.role_id:
                remark.author_designation = author.business_profile.role.name
        except UserProfile.DoesNotExist:
            remark.author_mobile_number = ""
    if has_project_permission(request.user, project, "tasks", "edit"):
        editable_task_ids = list(tasks.values_list("id", flat=True))
    else:
        editable_task_ids = []
    return render(request, "business/project_detail.html", {
        "project": project, "tasks": tasks, "documents": documents,
        "task_attachments": TaskAttachment.objects.filter(task__project=project).select_related("task", "uploaded_by") if can_view_tasks else TaskAttachment.objects.none(),
        "legacy_task_attachments": tasks.exclude(attachment=""),
        "inspections": inspections, "members": members,
        "editable_task_ids": editable_task_ids,
        "can_view_tasks": can_view_tasks,
        "can_view_documents": can_view_documents,
        "can_view_inspections": can_view_inspections,
        "can_view_attendance": can_view_attendance,
        "financial_records": (
            project.financial_records.all()
            if can_access_ra_bills(request.user)
            else project.financial_records.exclude(record_type__in={"ra_bill_soc", "ra_bills"})
        )[:8] if can_view_finance else FinancialRecord.objects.none(),
        "can_view_finance": can_view_finance,
        "can_create_finance": has_project_permission(request.user, project, "finance", "create"),
        "can_record_attendance": project.attendance_enabled and has_project_permission(request.user, project, "site_attendance", "create"),
        "can_create_task": has_project_permission(request.user, project, "tasks", "create"),
        "can_create_document": has_project_permission(request.user, project, "documents", "create"),
        "can_create_inspection": has_project_permission(request.user, project, "inspections", "create"),
        "can_manage_inspection_setup": can_manage_inspection_setup(request.user, project),
        "can_manage_project_overview": can_manage_project_overview(request.user, project),
        "can_edit_project_completion": can_edit_project_completion(request.user),
        "remarks": remarks,
        "remark_form": ProjectRemarkForm() if can_post_project_remarks(request.user, project) else None,
        "can_post_project_remarks": can_post_project_remarks(request.user, project),
        "can_delete_project_remarks": can_delete_project_remarks(request.user),
    })


@login_required
@atomic_for_write_methods
def project_progress_update(request, project_id):
    project = project_or_404(request.user, project_id)
    if not has_project_permission(request.user, project, "projects", "view"):
        raise PermissionDenied
    if not can_edit_project_completion(request.user):
        raise PermissionDenied

    form = ProjectProgressForm(request.POST or None, instance=project)
    if request.method == "POST" and form.is_valid():
        previous_physical_percent = project.physical_completion_percent
        previous_financial_percent = project.financial_completion_percent
        project = form.save()
        audit(
            request,
            "project.progress_updated",
            project,
            details=(
                f"Physical completion changed from {previous_physical_percent}% to "
                f"{project.physical_completion_percent}%; financial completion changed from "
                f"{previous_financial_percent}% to {project.financial_completion_percent}%."
            ),
        )
        messages.success(request, "Project progress percentages updated.")
        return redirect("project_detail", project_id=project.pk)

    return render(request, "business/form_page.html", {
        "form": form,
        "title": "Update project progress",
        "form_help": "Set the physical and financial completion percentages from 0 to 100.",
        "back_url": f"/projects/{project.pk}/",
    })


@login_required
@require_POST
@atomic_for_write_methods
def project_remark_create(request, project_id):
    project = project_or_404(request.user, project_id)
    if not has_project_permission(request.user, project, "projects", "view"):
        raise PermissionDenied
    if not can_post_project_remarks(request.user, project):
        raise PermissionDenied

    form = ProjectRemarkForm(request.POST)
    if not form.is_valid():
        messages.error(request, "Enter a remark of 2,000 characters or fewer.")
        return redirect("project_detail", project_id=project.pk)

    remark = form.save(commit=False)
    remark.project = project
    remark.author = request.user
    remark.save()
    audit(request, "project.remark_created", remark, details=remark.text)
    messages.success(request, "Message posted.")
    return redirect("project_detail", project_id=project.pk)


@login_required
@require_POST
@atomic_for_write_methods
def project_remark_delete(request, project_id, remark_id):
    project = project_or_404(request.user, project_id)
    if not has_project_permission(request.user, project, "projects", "view"):
        raise PermissionDenied
    if not can_delete_project_remarks(request.user):
        raise PermissionDenied

    remark = get_object_or_404(ProjectRemark, pk=remark_id, project=project)
    audit(request, "project.remark_deleted", remark, details=remark.text)
    remark.delete()
    messages.success(request, "Project remark deleted.")
    return redirect("project_detail", project_id=project.pk)


def _can_view_all_project_attendance(user, project=None):
    if project is not None and not project.attendance_enabled:
        return False
    role = role_for(user)
    if is_admin(user):
        return True
    if role is None or role.slug not in {"office-manager", "tl", "sub-admin", "project-coordinator"}:
        return False
    if project is not None:
        return has_project_permission(user, project, "site_attendance", "view")
    return True


def _filter_attendance_records(request, records, projects, *, can_view_all, can_filter_project=False):
    search = request.GET.get("q", "").strip()[:120] if can_view_all else ""
    selected_project = request.GET.get("project", "").strip() if can_filter_project else ""
    if selected_project.isdigit() and projects.filter(pk=selected_project).exists():
        records = records.filter(project_id=selected_project)
    else:
        selected_project = ""

    role_choices = []
    selected_role = ""
    if can_view_all:
        role_choices = list(
            records.exclude(employee__business_profile__role__isnull=True)
            .values_list("employee__business_profile__role__slug", "employee__business_profile__role__name")
            .distinct()
            .order_by("employee__business_profile__role__name")
        )
        selected_role = request.GET.get("role", "").strip()
        valid_role_slugs = {slug for slug, _name in role_choices}
        if selected_role in valid_role_slugs:
            records = records.filter(employee__business_profile__role__slug=selected_role)
        else:
            selected_role = ""
        for search_term in search.split():
            records = records.filter(
                Q(employee__first_name__icontains=search_term)
                | Q(employee__last_name__icontains=search_term)
                | Q(employee__username__icontains=search_term)
                | Q(employee__business_profile__role__name__icontains=search_term)
                | Q(employee__business_profile__role__slug__icontains=search_term)
            )

    records = records.order_by("-recorded_at", "-pk")
    return records[:200], {
        "show_attendance_filters": can_view_all,
        "attendance_search": search,
        "attendance_role": selected_role,
        "attendance_roles": role_choices,
        "attendance_project": selected_project,
        "attendance_projects": projects if can_filter_project else Project.objects.none(),
        "can_filter_attendance_project": can_filter_project,
        "has_attendance_filters": bool(search or selected_role or selected_project),
    }


def _duplicate_attendance_response(request, project, event):
    logger.warning(
        "Duplicate project attendance submission handled for user_id=%s project_id=%s event=%s date=%s",
        request.user.pk,
        project.pk,
        event.event_type,
        event.event_date,
    )
    messages.error(
        request,
        f"Your project {event.get_event_type_display().lower()} was already recorded today.",
    )
    return redirect("project_attendance", project_id=project.pk)


@login_required
@require_module_permission("site_attendance", "view")
def site_attendance_list(request):
    projects = accessible_projects(request.user).filter(attendance_enabled=True)
    records = ProjectAttendance.objects.filter(project__in=projects).select_related(
        "project", "employee", "employee__business_profile__role",
    )
    can_view_all = _can_view_all_project_attendance(request.user)
    if not can_view_all:
        records = records.filter(employee=request.user)
    role = role_for(request.user)
    can_filter_project = is_admin(request.user) or bool(role and role.slug in {"sub-admin", "project-coordinator"})
    records, filter_context = _filter_attendance_records(
        request,
        records,
        projects,
        can_view_all=can_view_all,
        can_filter_project=can_filter_project,
    )
    return render(request, "business/site_attendance.html", {
        "records": records,
        "can_view_all": can_view_all,
        "can_record": bool(projects.exists() and has_module_permission(request.user, "site_attendance", "create")),
        **filter_context,
    })


@login_required
def project_attendance(request, project_id):
    project = project_or_404(request.user, project_id)
    if not project.attendance_enabled:
        raise Http404("Attendance is not enabled for this project.")
    if not has_project_permission(request.user, project, "site_attendance", "view"):
        raise PermissionDenied

    today = timezone.localdate()
    today_events = ProjectAttendance.objects.filter(project=project, employee=request.user, event_date=today)
    today_event_types = set(today_events.values_list("event_type", flat=True))
    has_checked_in = "check_in" in today_event_types
    has_checked_out = "check_out" in today_event_types
    can_record = has_project_permission(request.user, project, "site_attendance", "create")
    form = ProjectAttendanceForm()
    recording_action = ""

    if request.method == "POST":
        recording_action = request.POST.get("event_action", "")
        if not can_record or recording_action not in {"check_in", "check_out"}:
            raise PermissionDenied
        if recording_action == "check_in" and has_checked_in:
            messages.error(request, "You have already checked in for this project today.")
            return redirect("project_attendance", project_id=project.pk)
        if recording_action == "check_out" and (not has_checked_in or has_checked_out):
            messages.error(request, "Check in first, and check out only once per day.")
            return redirect("project_attendance", project_id=project.pk)

        form = ProjectAttendanceForm(request.POST, request.FILES)
        if form.is_valid():
            event = ProjectAttendance(
                project=project,
                employee=request.user,
                event_type=recording_action,
                event_date=today,
                latitude=form.cleaned_data["latitude"],
                longitude=form.cleaned_data["longitude"],
                accuracy_m=form.cleaned_data["accuracy_m"],
                photo=form.cleaned_data["photo"],
            )
            try:
                event.full_clean()
            except ValidationError:
                already_recorded = ProjectAttendance.objects.filter(
                    project=project,
                    employee=request.user,
                    event_date=today,
                    event_type=recording_action,
                ).exists()
                if already_recorded:
                    return _duplicate_attendance_response(request, project, event)
                form.add_error(None, "Attendance details could not be validated. Check your location and try again.")
            else:
                try:
                    # The savepoint allows the page to recover if two submissions
                    # race against the database's one-event-per-day constraint.
                    with transaction.atomic():
                        event.save()
                        audit(request, f"site_attendance.{recording_action}", event)
                        if recording_action == "check_in":
                            clear_daily_attendance_reminders(request.user)
                except IntegrityError:
                    already_recorded = ProjectAttendance.objects.filter(
                        project=project,
                        employee=request.user,
                        event_date=today,
                        event_type=recording_action,
                    ).exists()
                    if not already_recorded:
                        raise
                    return _duplicate_attendance_response(request, project, event)
                messages.success(request, f"Project {event.get_event_type_display().lower()} recorded.")
                return redirect("project_attendance", project_id=project.pk)

    records = ProjectAttendance.objects.filter(project=project).select_related(
        "employee", "employee__business_profile__role",
    )
    can_view_all = _can_view_all_project_attendance(request.user, project)
    if not can_view_all:
        records = records.filter(employee=request.user)
    records, filter_context = _filter_attendance_records(
        request,
        records,
        Project.objects.filter(pk=project.pk),
        can_view_all=can_view_all,
    )
    return render(request, "business/site_attendance.html", {
        "project": project,
        "records": records,
        "form": form,
        "today": today,
        "can_record": can_record,
        "can_check_in": can_record and not has_checked_in,
        "can_check_out": can_record and has_checked_in and not has_checked_out,
        "has_checked_in": has_checked_in,
        "has_checked_out": has_checked_out,
        "recording_action": recording_action,
        "can_view_all": can_view_all,
        **filter_context,
    })


@login_required
def project_attendance_photo(request, attendance_id):
    record = get_object_or_404(ProjectAttendance.objects.select_related("project"), pk=attendance_id)
    project = project_or_404(request.user, record.project_id)
    if not project.attendance_enabled:
        raise Http404("Attendance is not enabled for this project.")
    if not has_project_permission(request.user, project, "site_attendance", "view"):
        raise PermissionDenied
    if not _can_view_all_project_attendance(request.user, project) and record.employee_id != request.user.id:
        raise Http404("Attendance photo not found.")
    mime_type = mimetypes.guess_type(record.photo.name)[0] or "image/jpeg"
    return private_project_file_response(
        request,
        file_field=record.photo,
        resource_name="Attendance photo",
        filename=Path(record.photo.name).name,
        content_type=mime_type,
        project=project,
        module="site_attendance",
        preview_type="image",
        audit_object=record,
    )


@login_required
@require_module_permission("tasks", "create")
@atomic_for_write_methods
def task_create(request, project_id):
    project = project_or_404(request.user, project_id)
    if not has_project_permission(request.user, project, "tasks", "create"):
        raise PermissionDenied
    form = TaskForm(request.POST or None, request.FILES or None, project=project, actor=request.user)
    if request.method == "POST" and form.is_valid():
        task = form.save(commit=False)
        task.project = project
        task.created_by = request.user
        if task.status == "done":
            if is_admin(request.user):
                task.completion_review_status = "approved"
                task.completion_reviewed_by = request.user
                task.completion_reviewed_at = timezone.now()
            else:
                task.completion_review_status = "pending"
                task.completion_submitted_by = request.user
                task.completion_submitted_at = timezone.now()
        task.save()
        uploads = form.cleaned_data["attachments"]
        for upload in uploads:
            attachment = TaskAttachment.objects.create(
                task=task,
                file=upload,
                original_name=upload.name[:255],
                uploaded_by=request.user,
            )
            audit(request, "task.attachment_uploaded", attachment, details=task.title)
        audit(request, "task.created", task)
        confirmation = "Task completion submitted for approval." if task.completion_review_status == "pending" else "Task created."
        if uploads:
            confirmation += f" Uploaded {len(uploads)} related file{'s' if len(uploads) != 1 else ''}."
        messages.success(request, confirmation)
        return redirect("project_detail", project_id=project.pk)
    return render(request, "business/form_page.html", {"form": form, "title": "New task", "back_url": f"/projects/{project.pk}/", "multipart": True})


@login_required
@atomic_for_write_methods
def task_update(request, project_id, task_id):
    project = project_or_404(request.user, project_id)
    if not has_project_permission(request.user, project, "tasks", "edit"):
        raise PermissionDenied
    task = get_object_or_404(Task, pk=task_id, project=project)
    admin_editor = is_admin(request.user)
    if admin_editor:
        form = TaskForm(request.POST or None, request.FILES or None, instance=task, project=project, actor=request.user)
    else:
        form = TaskStatusForm(request.POST or None, instance=task, actor=request.user, project=project)
    if request.method == "POST" and form.is_valid():
        previous_status = task.status
        previous_review_status = task.completion_review_status
        task = form.save(commit=False)
        if admin_editor and task.status == "done":
            task.completion_review_status = "approved"
            task.completion_reviewed_by = request.user
            task.completion_reviewed_at = timezone.now()
            task.completion_submitted_by = None
            task.completion_submitted_at = None
            task.completion_review_comment = ""
        elif task.status == "done" and previous_review_status not in {"pending", "approved"}:
            task.completion_review_status = "pending"
            task.completion_submitted_by = request.user
            task.completion_submitted_at = timezone.now()
            task.completion_reviewed_by = None
            task.completion_reviewed_at = None
            task.completion_review_comment = ""
        elif task.status != "done" and previous_status == "done":
            task.completion_review_status = "not_submitted"
            task.completion_submitted_by = None
            task.completion_submitted_at = None
            task.completion_reviewed_by = None
            task.completion_reviewed_at = None
            task.completion_review_comment = ""
        task.save()
        uploads = form.cleaned_data.get("attachments", [])
        for upload in uploads:
            attachment = TaskAttachment.objects.create(
                task=task,
                file=upload,
                original_name=upload.name[:255],
                uploaded_by=request.user,
            )
            audit(request, "task.attachment_uploaded", attachment, details=task.title)
        audit(request, "task.updated", task)
        confirmation = (
            "Task completion submitted for approval."
            if task.completion_review_status == "pending" and previous_review_status != "pending"
            else "Task updated."
        )
        if uploads:
            confirmation += f" Uploaded {len(uploads)} related file{'s' if len(uploads) != 1 else ''}."
        messages.success(request, confirmation)
        return redirect("project_detail", project_id=project.pk)
    return render(request, "business/form_page.html", {"form": form, "title": "Edit task", "back_url": f"/projects/{project.pk}/", "multipart": True, "task": task})


@login_required
def task_attachment_download(request, project_id, task_id):
    project = project_or_404(request.user, project_id)
    if not has_project_permission(request.user, project, "tasks", "view"):
        raise PermissionDenied
    task = get_object_or_404(Task, pk=task_id, project=project)
    if not task.attachment:
        raise Http404("Task attachment not found.")
    filename = task.attachment_original_name or task.attachment.name.rsplit("/", 1)[-1]
    mime_type = mimetypes.guess_type(filename)[0] or "application/octet-stream"
    return private_project_file_response(
        request,
        file_field=task.attachment,
        resource_name="Task attachment",
        filename=filename,
        content_type=mime_type,
        project=project,
        module="tasks",
        preview_type=file_preview_type(filename),
        audit_object=task,
    )


@login_required
def task_attachment_open(request, project_id, attachment_id):
    attachment = get_object_or_404(
        TaskAttachment.objects.select_related("task__project"),
        pk=attachment_id,
        task__project_id=project_id,
    )
    project = project_or_404(request.user, project_id)
    if not has_project_permission(request.user, project, "tasks", "view"):
        raise PermissionDenied
    mime_type = mimetypes.guess_type(attachment.original_name)[0] or "application/octet-stream"
    return private_project_file_response(
        request,
        file_field=attachment.file,
        resource_name="Task attachment",
        filename=attachment.original_name,
        content_type=mime_type,
        project=project,
        module="tasks",
        preview_type=attachment.preview_type,
        audit_object=attachment,
    )


@login_required
@require_module_permission("documents", "view")
def document_list(request):
    projects = accessible_projects(request.user)
    visible_documents = Document.objects.filter(
        Q(owner=request.user, project__isnull=True) | Q(project__in=projects)
    ).exclude(document_type="ra_bills").select_related("project", "owner")
    if not has_module_permission(request.user, "documents", "approve"):
        visible_documents = visible_documents.filter(Q(review_status="approved") | Q(owner=request.user))
    documents = visible_documents

    search_text = request.GET.get("q", request.GET.get("name", "")).strip()
    project_filter = request.GET.get("project", "").strip()
    source_filter = request.GET.get("source", "").strip()
    type_filter = request.GET.get("type", "").strip()
    review_filter = request.GET.get("review_status", "").strip()
    owner_filter = request.GET.get("uploader", "").strip()
    date_from_input = request.GET.get("date_from", "").strip()
    date_to_input = request.GET.get("date_to", "").strip()
    date_from = parse_date(date_from_input)
    date_to = parse_date(date_to_input)
    legacy_date = parse_date(request.GET.get("date", "").strip())
    valid_types = {value for value, _label in Document.DOCUMENT_TYPES if value != "ra_bills"}
    valid_reviews = {value for value, _label in Document.REVIEW_STATUSES}
    valid_sources = {"documents", "tasks", "inspections", "finance"}
    if source_filter not in valid_sources:
        source_filter = ""

    if search_text:
        documents = documents.filter(
            Q(title__icontains=search_text)
            | Q(original_name__icontains=search_text)
            | Q(description__icontains=search_text)
            | Q(project__name__icontains=search_text)
            | Q(project__code__icontains=search_text)
            | Q(document_type__icontains=search_text)
            | Q(custom_document_type__icontains=search_text)
            | Q(owner__username__icontains=search_text)
            | Q(owner__first_name__icontains=search_text)
            | Q(owner__last_name__icontains=search_text)
        )
    if project_filter == "personal":
        documents = documents.filter(project__isnull=True, owner=request.user)
    elif project_filter.isdigit() and projects.filter(pk=project_filter).exists():
        documents = documents.filter(project_id=project_filter)
    else:
        project_filter = ""
    if type_filter == "__uncategorized__":
        documents = documents.filter(document_type="")
    elif type_filter in valid_types:
        documents = documents.filter(document_type=type_filter)
    else:
        type_filter = ""
    if review_filter in valid_reviews:
        documents = documents.filter(review_status=review_filter)
    else:
        review_filter = ""
    if owner_filter.isdigit():
        documents = documents.filter(owner_id=owner_filter)
    else:
        owner_filter = ""
    if date_from:
        documents = documents.filter(uploaded_at__date__gte=date_from)
    else:
        date_from_input = ""
    if date_to:
        documents = documents.filter(uploaded_at__date__lte=date_to)
    else:
        date_to_input = ""
    if legacy_date and not date_from and not date_to:
        documents = documents.filter(
            Q(uploaded_at__date=legacy_date)
            | Q(report_start_date__lte=legacy_date, report_end_date__gte=legacy_date)
            | Q(report_start_date=legacy_date, report_end_date__isnull=True)
        )
    if not legacy_date:
        legacy_date = None

    User = get_user_model()
    filters = {
        "q": search_text,
        "project": project_filter,
        "source": source_filter,
        "type": type_filter,
        "review_status": review_filter,
        "uploader": owner_filter,
        "date_from": date_from_input,
        "date_to": date_to_input,
    }
    has_search = any(filters.values()) or bool(legacy_date)
    projects = projects.order_by("name", "code")
    project_folders_by_id = {
        project.pk: {
            "name": project.name,
            "code": project.code,
            "project_id": project.pk,
            "categories": {},
            "document_count": 0,
        }
        for project in projects
    }
    personal_folder = None
    uploader_ids = set()

    def add_file(project_id, folder_name, entry):
        nonlocal personal_folder
        if source_filter and source_filter != entry["source"]:
            return
        if (type_filter or review_filter) and not entry.get("source_document"):
            return
        if project_filter == "personal" and project_id is not None:
            return
        if project_filter.isdigit() and str(project_id) != project_filter:
            return
        if owner_filter and str(entry["owner_id"] or "") != owner_filter:
            return
        uploaded_at = entry["uploaded_at"]
        uploaded_date = uploaded_at.date() if hasattr(uploaded_at, "date") else uploaded_at
        if date_from and uploaded_date and uploaded_date < date_from:
            return
        if date_to and uploaded_date and uploaded_date > date_to:
            return
        if legacy_date and not entry.get("source_document") and uploaded_date != legacy_date:
            return
        if search_text:
            project_info = project_folders_by_id.get(project_id, {}) if project_id is not None else {}
            searchable = " ".join(str(entry.get(key, "")) for key in (
                "title", "original_name", "source_label", "related_label", "related_meta", "owner_name",
            )) + f" {project_info.get('name', '')} {project_info.get('code', '')}"
            searchable = searchable.casefold()
            if search_text.casefold() not in searchable:
                return
        if entry["owner_id"]:
            uploader_ids.add(entry["owner_id"])
        if project_id is None:
            if personal_folder is None:
                personal_folder = {
                    "name": "Personal documents", "code": "", "project_id": None,
                    "categories": {}, "document_count": 0,
                }
            project_folder = personal_folder
        else:
            project_folder = project_folders_by_id.get(project_id)
            if project_folder is None:
                return
        project_folder["categories"].setdefault(folder_name, []).append(entry)
        project_folder["document_count"] += 1

    def file_entry(*, title, original_name, source, source_label, related_label, related_meta,
                   owner, uploaded_at, preview_type, file_url, related_url="", review_status="",
                   review_comment="", version="", type_label="", source_document=None):
        preview_url = f"{file_url}?preview=1" if preview_type and file_url else ""
        return {
            "title": title,
            "original_name": original_name,
            "source": source,
            "source_label": source_label,
            "related_label": related_label,
            "related_meta": related_meta,
            "owner_id": owner.pk if owner else None,
            "owner_name": (owner.get_full_name() or owner.username) if owner else "Unknown",
            "uploaded_at": uploaded_at,
            "preview_type": preview_type,
            "preview_url": preview_url,
            "file_url": file_url,
            "related_url": related_url,
            "review_status": review_status,
            "review_comment": review_comment,
            "version": version,
            "type_label": type_label,
            "source_document": source_document,
        }

    include_documents = source_filter in {"", "documents"}
    if include_documents:
        for document in documents.order_by("-uploaded_at", "-pk"):
            file_url = reverse("document_download", args=[document.pk])
            add_file(document.project_id, document.document_folder_label or "Uncategorized", file_entry(
                title=document.title,
                original_name=document.original_name,
                source="documents",
                source_label="Project document" if document.project_id else "Personal document",
                related_label=document.document_type_label or "Uncategorized",
                related_meta=document.description,
                owner=document.owner,
                uploaded_at=document.uploaded_at,
                preview_type=document.preview_type,
                file_url=file_url,
                related_url=reverse("project_detail", args=[document.project_id]) if document.project_id else "",
                review_status=document.get_review_status_display(),
                review_comment=document.review_comment,
                version=f"v{document.version}",
                type_label=document.document_type_label,
                source_document=document,
            ))

    can_view_task_files = has_module_permission(request.user, "tasks", "view")
    include_tasks = source_filter in {"", "tasks"} and not (type_filter or review_filter) and can_view_task_files
    if include_tasks:
        task_attachments = TaskAttachment.objects.filter(
            task__project__in=projects,
        ).select_related("task__project", "task__assigned_to", "uploaded_by")
        for attachment in task_attachments:
            task = attachment.task
            assigned = task.assigned_to.get_full_name() or task.assigned_to.username if task.assigned_to else "Unassigned"
            meta = f"{task.get_status_display()} · {task.completion_percent}% complete · Assigned to {assigned}"
            if task.due_date:
                meta += f" · Due {task.due_date:%d %b %Y}"
            file_url = reverse("task_attachment_open", args=[task.project_id, attachment.pk])
            add_file(task.project_id, f"Task · {task.title}", file_entry(
                title=attachment.original_name,
                original_name=attachment.original_name,
                source="tasks",
                source_label="Task attachment",
                related_label=task.title,
                related_meta=meta,
                owner=attachment.uploaded_by or task.created_by,
                uploaded_at=attachment.uploaded_at,
                preview_type=attachment.preview_type,
                file_url=file_url,
                related_url=reverse("project_detail", args=[task.project_id]),
            ))

        legacy_tasks = Task.objects.filter(
            project__in=projects,
        ).exclude(attachment="").select_related("project", "assigned_to", "created_by")
        for task in legacy_tasks:
            filename = task.attachment_original_name or Path(task.attachment.name).name
            assigned = task.assigned_to.get_full_name() or task.assigned_to.username if task.assigned_to else "Unassigned"
            meta = f"{task.get_status_display()} · {task.completion_percent}% complete · Assigned to {assigned}"
            if task.due_date:
                meta += f" · Due {task.due_date:%d %b %Y}"
            file_url = reverse("task_attachment_download", args=[task.project_id, task.pk])
            add_file(task.project_id, f"Task · {task.title}", file_entry(
                title=filename,
                original_name=filename,
                source="tasks",
                source_label="Task attachment",
                related_label=task.title,
                related_meta=meta,
                owner=task.created_by,
                uploaded_at=task.updated_at,
                preview_type=task.attachment_preview_type,
                file_url=file_url,
                related_url=reverse("project_detail", args=[task.project_id]),
            ))

    can_view_inspection_files = has_module_permission(request.user, "inspections", "view")
    can_review_inspection_files = has_module_permission(request.user, "inspections", "approve")
    include_inspections = source_filter in {"", "inspections"} and not (type_filter or review_filter) and can_view_inspection_files
    if include_inspections:
        inspection_attachments = InspectionAttachment.objects.filter(
            inspection__project__in=projects,
        ).select_related("inspection__project", "inspection__stage", "inspection__inspector", "uploaded_by")
        for attachment in inspection_attachments:
            inspection = attachment.inspection
            if inspection.review_status != "approved" and inspection.inspector_id != request.user.pk and not can_review_inspection_files:
                continue
            stage_name = inspection.stage.name if inspection.stage else "No stage"
            meta = f"{stage_name} · Inspected {inspection.inspected_on:%d %b %Y} · {inspection.get_status_display()}"
            file_url = reverse("inspection_attachment_open", args=[attachment.pk])
            add_file(inspection.project_id, f"Inspection · {inspection.title}", file_entry(
                title=attachment.original_name,
                original_name=attachment.original_name,
                source="inspections",
                source_label="Inspection attachment",
                related_label=inspection.title,
                related_meta=meta,
                owner=attachment.uploaded_by or inspection.inspector,
                uploaded_at=attachment.uploaded_at,
                preview_type=attachment.preview_type,
                file_url=file_url,
                related_url=reverse("inspection_detail", args=[inspection.pk]),
                review_status=inspection.get_review_status_display(),
                review_comment=inspection.review_comment,
            ))

        observations = Observation.objects.filter(
            inspection__project__in=projects,
        ).exclude(photo="").select_related("inspection__project", "inspection__stage", "inspection__inspector")
        for observation in observations:
            inspection = observation.inspection
            if inspection.review_status != "approved" and inspection.inspector_id != request.user.pk and not can_review_inspection_files:
                continue
            filename = Path(observation.photo.name).name
            stage_name = inspection.stage.name if inspection.stage else "No stage"
            meta = f"Inspection {inspection.title} · {stage_name} · {inspection.inspected_on:%d %b %Y} · {observation.get_status_display()}"
            file_url = reverse("observation_photo", args=[observation.pk])
            add_file(inspection.project_id, f"Inspection · {inspection.title}", file_entry(
                title=observation.title,
                original_name=filename,
                source="inspections",
                source_label="Inspection observation photo",
                related_label=observation.title,
                related_meta=meta,
                owner=inspection.inspector,
                uploaded_at=observation.created_at,
                preview_type="image",
                file_url=file_url,
                related_url=reverse("inspection_detail", args=[inspection.pk]),
                review_status=inspection.get_review_status_display(),
                review_comment=inspection.review_comment,
            ))

        checklist_photos = InspectionResult.objects.filter(
            inspection__project__in=projects,
        ).exclude(photo="").select_related(
            "inspection__project", "inspection__stage", "inspection__inspector", "checklist_item",
        )
        for result in checklist_photos:
            inspection = result.inspection
            if inspection.review_status != "approved" and inspection.inspector_id != request.user.pk and not can_review_inspection_files:
                continue
            stage_name = inspection.stage.name if inspection.stage else "No stage"
            meta = f"Inspection {inspection.title} · {stage_name} · {inspection.inspected_on:%d %b %Y} · {result.get_outcome_display()}"
            file_url = reverse("inspection_result_photo", args=[result.pk])
            add_file(inspection.project_id, f"Inspection · {inspection.title}", file_entry(
                title=f"Checklist photo · {result.checklist_item.text}",
                original_name=Path(result.photo.name).name,
                source="inspections",
                source_label="Inspection checklist photo",
                related_label=result.checklist_item.text,
                related_meta=meta,
                owner=inspection.inspector,
                uploaded_at=inspection.created_at,
                preview_type="image",
                file_url=file_url,
                related_url=reverse("inspection_detail", args=[inspection.pk]),
                review_status=inspection.get_review_status_display(),
                review_comment=inspection.review_comment,
            ))

    include_finance = source_filter in {"", "finance"} and not (type_filter or review_filter) and has_module_permission(request.user, "finance", "view")
    if include_finance:
        financial_records = FinancialRecord.objects.filter(
            project__in=projects,
        ).exclude(attachment="").select_related("project", "created_by")
        if not can_access_ra_bills(request.user):
            financial_records = financial_records.exclude(record_type__in={"ra_bill_soc", "ra_bills"})
        for record in financial_records:
            filename = record.attachment_name or Path(record.attachment.name).name
            reference = record.reference or f"Record #{record.pk}"
            period = ""
            if record.period_start_date and record.period_end_date:
                period = f" · Period {record.period_start_date:%d %b %Y} to {record.period_end_date:%d %b %Y}"
            meta = f"{reference} · Amount {record.amount} · {record.get_status_display()}{period}"
            file_url = reverse("finance_attachment", args=[record.pk])
            finance_query = urlencode({"project": record.project_id, "q": record.reference})
            add_file(record.project_id, f"Finance · {record.get_record_type_display()}", file_entry(
                title=filename,
                original_name=filename,
                source="finance",
                source_label="Finance record attachment",
                related_label=f"{record.get_record_type_display()} · {reference}",
                related_meta=meta,
                owner=record.created_by,
                uploaded_at=record.created_at,
                preview_type=record.preview_type,
                file_url=file_url,
                related_url=f"{reverse('finance_list')}?{finance_query}",
                review_status=record.get_status_display(),
                review_comment=record.review_comment,
            ))

        payments = IncomingPayment.objects.filter(
            project__in=projects,
        ).exclude(attachment="").select_related("project", "created_by")
        for payment in payments:
            filename = payment.attachment_name or Path(payment.attachment.name).name
            reference = payment.receipt_reference or f"Payment #{payment.pk}"
            meta = f"{payment.get_payment_mode_display()} · {payment.payment_date:%d %b %Y} · Amount {payment.amount}"
            if payment.payer:
                meta += f" · Paid by {payment.payer}"
            if payment.bill_reference:
                meta += f" · Bill {payment.bill_reference}"
            file_url = reverse("incoming_payment_attachment", args=[payment.pk])
            payment_query = urlencode({"project": payment.project_id, "q": payment.receipt_reference})
            add_file(payment.project_id, "Finance · Incoming Payments", file_entry(
                title=filename,
                original_name=filename,
                source="finance",
                source_label="Incoming payment receipt",
                related_label=f"Incoming payment · {reference}",
                related_meta=meta,
                owner=payment.created_by,
                uploaded_at=payment.created_at,
                preview_type=payment.preview_type,
                file_url=file_url,
                related_url=f"{reverse('incoming_payment_list')}?{payment_query}",
            ))

        if can_access_ra_bills(request.user):
            ra_documents = Document.objects.filter(
                document_type="ra_bills", project__in=projects,
            ).select_related("project", "owner")
            if not has_module_permission(request.user, "documents", "approve"):
                ra_documents = ra_documents.filter(Q(review_status="approved") | Q(owner=request.user))
            if type_filter:
                ra_documents = ra_documents.none()
            elif review_filter:
                ra_documents = ra_documents.filter(review_status=review_filter)
            if search_text:
                ra_documents = ra_documents.filter(
                    Q(title__icontains=search_text) | Q(original_name__icontains=search_text)
                    | Q(description__icontains=search_text) | Q(owner__username__icontains=search_text)
                    | Q(project__name__icontains=search_text) | Q(project__code__icontains=search_text)
                )
            if owner_filter:
                ra_documents = ra_documents.filter(owner_id=owner_filter)
            if date_from:
                ra_documents = ra_documents.filter(uploaded_at__date__gte=date_from)
            if date_to:
                ra_documents = ra_documents.filter(uploaded_at__date__lte=date_to)
            if legacy_date and not date_from and not date_to:
                ra_documents = ra_documents.filter(uploaded_at__date=legacy_date)
            for document in ra_documents.order_by("-uploaded_at", "-pk"):
                file_url = reverse("document_download", args=[document.pk])
                ra_query = urlencode({"name": document.title})
                add_file(document.project_id, "Finance · RA Bills", file_entry(
                    title=document.title,
                    original_name=document.original_name,
                    source="finance",
                    source_label="RA Bill document",
                    related_label=document.title,
                    related_meta=document.description,
                    owner=document.owner,
                    uploaded_at=document.uploaded_at,
                    preview_type=document.preview_type,
                    file_url=file_url,
                    related_url=f"{reverse('payment_details')}?{ra_query}",
                    review_status=document.get_review_status_display(),
                    review_comment=document.review_comment,
                    version=f"v{document.version}",
                    type_label=document.document_type_label,
                    source_document=document,
                ))

    if include_documents and has_module_permission(request.user, "projects", "view") and not (type_filter or review_filter):
        for project in projects:
            if not project.layout_diagram:
                continue
            stored_name = project.layout_diagram.name
            filename = Path(stored_name).name
            file_url = reverse("project_layout_diagram", args=[project.pk])
            add_file(project.pk, "Project information", file_entry(
                title="Project layout diagram",
                original_name=filename,
                source="documents",
                source_label="Project layout diagram",
                related_label=project.name,
                related_meta=f"Project code {project.code}",
                owner=project.created_by,
                uploaded_at=project.updated_at,
                preview_type=file_preview_type(stored_name),
                file_url=file_url,
                related_url=reverse("project_detail", args=[project.pk]),
                type_label="Layout diagram",
            ))

    uploaders = User.objects.filter(pk__in=uploader_ids).order_by("first_name", "last_name", "username")
    project_folders = []
    for project_folder in project_folders_by_id.values():
        if has_search and not project_folder["document_count"]:
            continue
        project_folder["categories"] = [
            {"name": name, "documents": sorted(files, key=lambda entry: entry["uploaded_at"], reverse=True)}
            for name, files in sorted(
                project_folder["categories"].items(),
                key=lambda item: (item[0] == "Uncategorized", item[0].casefold()),
            )
        ]
        project_folders.append(project_folder)

    if personal_folder and (not has_search or personal_folder["document_count"]):
        personal_folder["categories"] = [
            {"name": name, "documents": sorted(files, key=lambda entry: entry["uploaded_at"], reverse=True)}
            for name, files in sorted(
                personal_folder["categories"].items(),
                key=lambda item: (item[0] == "Uncategorized", item[0].casefold()),
            )
        ]
        project_folders.append(personal_folder)

    return render(request, "business/document_list.html", {
        "project_folders": project_folders,
        "can_upload": has_module_permission(request.user, "documents", "create"),
        "filters": filters,
        "projects": projects,
        "sources": [("documents", "Project documents"), ("tasks", "Task files"), ("inspections", "Inspection files"), ("finance", "Finance files")],
        "document_types": [(value, label) for value, label in Document.DOCUMENT_TYPES if value != "ra_bills"],
        "review_statuses": Document.REVIEW_STATUSES,
        "uploaders": uploaders,
        "has_search": has_search,
    })


@login_required
@require_module_permission("documents", "view")
@require_module_permission("projects", "view")
@atomic_for_write_methods
def mobilization(request):
    projects = accessible_projects(request.user)
    can_upload = can_upload_mobilization_documents(request.user)
    can_manage_requirements = can_manage_mobilization_requirements(request.user)
    action = request.POST.get("action", "upload_cv") if request.method == "POST" else ""
    cv_post = request.method == "POST" and action == "upload_cv"
    person_post = request.method == "POST" and action == "add_person"
    requirement_post = request.method == "POST" and action == "add_requirement"
    form = MobilizationCVForm(
        request.POST if cv_post else None,
        request.FILES if cv_post else None,
        projects=projects,
    ) if can_upload else None
    person_form = ExternalProjectPersonForm(
        request.POST if person_post else None,
        projects=projects,
    ) if can_upload else None
    position_requirement_form = MobilizationPositionRequirementForm(
        request.POST if requirement_post else None,
        projects=projects,
    ) if can_manage_requirements else None

    if request.method == "POST":
        if (person_post or cv_post) and not can_upload:
            raise PermissionDenied
        if requirement_post and not can_manage_requirements:
            raise PermissionDenied

    if person_post:
        if person_form.is_valid():
            person = person_form.save(commit=False)
            person.added_by = request.user
            person.save()
            audit(request, "mobilization.external_person_added", person)
            messages.success(request, f"{person.name} was added to {person.project.name} as non-PMS project personnel.")
            return redirect(f"{reverse('mobilization')}?project={person.project_id}")
    elif requirement_post:
        if position_requirement_form.is_valid():
            requirement = position_requirement_form.save(commit=False)
            requirement.created_by = request.user
            requirement.save()
            audit(request, "mobilization.position_requirement_added", requirement)
            messages.success(request, f"Position requirement for {requirement.designation} was added.")
            return redirect(f"{reverse('mobilization')}?project={requirement.project_id}&show_requirements=1")
    elif cv_post:
        if not can_upload:
            raise PermissionDenied
        if form.is_valid():
            uploads = form.cleaned_data["files"]
            base_title = form.cleaned_data["title"].strip()
            project = form.cleaned_data["project"]
            for upload in uploads:
                title = base_title if len(uploads) == 1 else f"{base_title} - {upload.name}"
                document = Document.objects.create(
                    title=title[:180],
                    description=form.cleaned_data["description"],
                    document_type="cv",
                    project=project,
                    owner=request.user,
                    file=upload,
                    original_name=upload.name[:255],
                    review_status=_document_review_status_for(request.user),
                )
                audit(request, "mobilization.cv_uploaded", document)
            review_message = "" if is_admin(request.user) else " for approval"
            messages.success(request, f"Uploaded {len(uploads)} CV document{'s' if len(uploads) != 1 else ''}{review_message}.")
            return redirect("mobilization")
    elif request.method == "POST":
        raise Http404("Mobilization action not found.")

    memberships = ProjectMembership.objects.filter(
        project__in=projects,
        active=True,
        user__is_active=True,
    ).select_related("project", "user").order_by("project__name", "user__first_name", "user__last_name", "user__username")
    cv_documents = Document.objects.filter(
        document_type="cv",
        project__in=projects,
    ).select_related("project", "owner").order_by("-uploaded_at", "-pk")
    position_requirements = MobilizationPositionRequirement.objects.filter(
        project__in=projects,
    ).select_related("project", "created_by")
    external_personnel = ExternalProjectPerson.objects.filter(
        project__in=projects,
        active=True,
    ).select_related("project", "added_by").order_by("project__name", "name", "pk")

    filter_q = request.GET.get("q", "").strip()[:120]
    filter_project = request.GET.get("project", "").strip()
    if filter_project.isdigit() and projects.filter(pk=filter_project).exists():
        memberships = memberships.filter(project_id=filter_project)
        cv_documents = cv_documents.filter(project_id=filter_project)
        external_personnel = external_personnel.filter(project_id=filter_project)
        position_requirements = position_requirements.filter(project_id=filter_project)
    else:
        filter_project = ""

    if filter_q:
        memberships = memberships.filter(
            Q(user__first_name__icontains=filter_q)
            | Q(user__last_name__icontains=filter_q)
            | Q(user__username__icontains=filter_q)
            | Q(project__name__icontains=filter_q)
            | Q(project__code__icontains=filter_q)
            | Q(project_role__icontains=filter_q)
        )
        external_personnel = external_personnel.filter(
            Q(name__icontains=filter_q)
            | Q(designation__icontains=filter_q)
            | Q(organization__icontains=filter_q)
            | Q(mobile_number__icontains=filter_q)
            | Q(project__name__icontains=filter_q)
            | Q(project__code__icontains=filter_q)
        )
        position_requirements = position_requirements.filter(
            Q(designation__icontains=filter_q)
            | Q(project__name__icontains=filter_q)
            | Q(project__code__icontains=filter_q)
            | Q(created_by__first_name__icontains=filter_q)
            | Q(created_by__last_name__icontains=filter_q)
            | Q(created_by__username__icontains=filter_q)
        )
        cv_documents = cv_documents.filter(
            Q(title__icontains=filter_q)
            | Q(original_name__icontains=filter_q)
            | Q(owner__first_name__icontains=filter_q)
            | Q(owner__last_name__icontains=filter_q)
            | Q(owner__username__icontains=filter_q)
            | Q(project__name__icontains=filter_q)
            | Q(project__code__icontains=filter_q)
        )

    filter_status = request.GET.get("status", "").strip()
    valid_review_statuses = dict(Document.REVIEW_STATUSES)
    if filter_status in valid_review_statuses:
        cv_documents = cv_documents.filter(review_status=filter_status)
    else:
        filter_status = ""

    filter_date_input = request.GET.get("uploaded", "").strip()
    filter_date = parse_date(filter_date_input)
    if filter_date:
        cv_documents = cv_documents.filter(uploaded_at__date=filter_date)
    else:
        filter_date_input = ""

    filter_sort = request.GET.get("sort", "newest")
    sort_orders = {
        "newest": ("-uploaded_at", "-pk"),
        "oldest": ("uploaded_at", "pk"),
        "name_az": ("title", "original_name"),
        "name_za": ("-title", "-original_name"),
    }
    if filter_sort not in sort_orders:
        filter_sort = "newest"
    cv_documents = cv_documents.order_by(*sort_orders[filter_sort])
    has_filters = bool(filter_q or filter_project or filter_status or filter_date or filter_sort != "newest")
    if person_form is not None and not person_form.is_bound and filter_project:
        person_form.initial["project"] = filter_project
    if position_requirement_form is not None and not position_requirement_form.is_bound and filter_project:
        position_requirement_form.initial["project"] = filter_project

    return render(request, "business/mobilization.html", {
        "memberships": memberships,
        "external_personnel": external_personnel,
        "cv_documents": cv_documents,
        "position_requirements": position_requirements,
        "position_requirement_form": position_requirement_form,
        "can_upload": can_upload,
        "can_manage_requirements": can_manage_requirements,
        "form": form,
        "person_form": person_form,
        "can_manage_personnel": can_upload,
        "projects": projects,
        "filter_q": filter_q,
        "filter_project": filter_project,
        "filter_status": filter_status,
        "filter_date": filter_date_input,
        "filter_sort": filter_sort,
        "review_statuses": Document.REVIEW_STATUSES,
        "has_filters": has_filters,
        "show_requirements": request.GET.get("show_requirements") == "1" or bool(position_requirement_form and position_requirement_form.errors),
    })


@login_required
@require_module_permission("documents", "view")
@require_module_permission("projects", "view")
@require_POST
@atomic_for_write_methods
def mobilization_person_remove(request, person_id):
    if not can_upload_mobilization_documents(request.user):
        raise PermissionDenied
    person = get_object_or_404(
        ExternalProjectPerson.objects.select_related("project"),
        pk=person_id,
    )
    if not is_admin(request.user) and not accessible_projects(request.user).filter(pk=person.project_id).exists():
        raise Http404("Project personnel not found.")
    if person.active:
        person.active = False
        person.save(update_fields=("active", "updated_at"))
        audit(request, "mobilization.external_person_removed", person)
        messages.success(request, f"{person.name} was removed from the active on-site personnel list.")
    return redirect(f"{reverse('mobilization')}?project={person.project_id}")


@login_required
@require_module_permission("documents", "view")
@atomic_for_write_methods
def payment_details(request):
    if not can_access_ra_bills(request.user):
        raise PermissionDenied
    can_upload = has_module_permission(request.user, "documents", "create")
    projects = accessible_projects(request.user)
    form = PaymentDocumentForm(request.POST or None, request.FILES or None, projects=projects)
    if request.method == "POST":
        if not can_upload:
            raise PermissionDenied
        if form.is_valid():
            uploads = form.cleaned_data["files"]
            base_title = form.cleaned_data["title"].strip()
            for upload in uploads:
                title = base_title or upload.name
                if base_title and len(uploads) > 1:
                    title = f"{base_title} - {upload.name}"
                document = Document.objects.create(
                    title=title[:180],
                    description=form.cleaned_data["description"],
                    document_type="ra_bills",
                    project=form.cleaned_data["project"],
                    file=upload,
                    original_name=upload.name[:255],
                    owner=request.user,
                    review_status=_document_review_status_for(request.user),
                )
                audit(request, "payment.ra_bill_uploaded", document)
            review_message = "" if is_admin(request.user) else " for approval"
            messages.success(request, f"Uploaded {len(uploads)} RA Bill file{'s' if len(uploads) != 1 else ''}{review_message}.")
            return redirect("payment_details")

    documents = Document.objects.filter(document_type="ra_bills", project__in=projects).select_related("owner", "project")
    if not has_module_permission(request.user, "documents", "approve"):
        documents = documents.filter(Q(review_status="approved") | Q(owner=request.user))
    search_name = request.GET.get("name", "").strip()
    search_date_input = request.GET.get("date", "").strip()
    search_date = parse_date(search_date_input)
    if search_name:
        documents = documents.filter(
            Q(title__icontains=search_name)
            | Q(original_name__icontains=search_name)
            | Q(owner__first_name__icontains=search_name)
            | Q(owner__last_name__icontains=search_name)
            | Q(owner__username__icontains=search_name)
        )
    if search_date:
        documents = documents.filter(uploaded_at__date=search_date)

    sort = request.GET.get("sort", "newest")
    sort_orders = {
        "newest": ("-uploaded_at", "-pk"),
        "oldest": ("uploaded_at", "pk"),
        "name_az": ("title", "original_name"),
        "name_za": ("-title", "-original_name"),
    }
    if sort not in sort_orders:
        sort = "newest"
    documents = documents.order_by(*sort_orders[sort])
    return render(request, "business/payment_details.html", {
        "form": form,
        "documents": documents,
        "can_upload": can_upload,
        "search_name": search_name,
        "search_date": search_date_input if search_date else "",
        "has_search": bool(search_name or search_date),
        "sort": sort,
        "upload_open": request.method == "POST",
    })


@login_required
@require_module_permission("documents", "create")
@atomic_for_write_methods
def document_create(request):
    projects = accessible_projects(request.user)
    initial = {}
    if request.method == "GET":
        project_id = request.GET.get("project")
        if project_id and projects.filter(pk=project_id).exists():
            initial["project"] = project_id
        if request.GET.get("document_type") == "dpr":
            initial["document_type"] = "dpr"
            report_date = parse_date(request.GET.get("report_start_date", ""))
            if report_date:
                initial["report_start_date"] = report_date
    form = DocumentForm(
        request.POST or None,
        request.FILES or None,
        projects=projects,
        initial=initial,
    )
    if request.method == "POST" and form.is_valid():
        uploads = form.cleaned_data["files"]
        base_title = form.cleaned_data["title"]
        for upload in uploads:
            title = base_title if len(uploads) == 1 else f"{base_title} - {upload.name}"
            document = Document.objects.create(
                title=title[:180],
                description=form.cleaned_data["description"],
                document_type=form.cleaned_data["document_type"],
                custom_document_type=form.cleaned_data["custom_document_type"],
                report_start_date=form.cleaned_data["report_start_date"],
                report_end_date=form.cleaned_data["report_end_date"],
                project=form.cleaned_data["project"],
                owner=request.user,
                file=upload,
                original_name=upload.name[:255],
                review_status=_document_review_status_for(request.user),
            )
            audit(request, "document.uploaded", document)
        report_project = form.cleaned_data["project"]
        report_date = form.cleaned_data["report_start_date"]
        if form.cleaned_data["document_type"] == "dpr" and report_project and report_date:
            Notification.objects.filter(
                recipient=request.user,
                url=dpr_upload_url(report_project.pk, report_date),
            ).delete()
        review_message = "" if is_admin(request.user) else " for approval"
        messages.success(request, f"Uploaded {len(uploads)} document{'s' if len(uploads) != 1 else ''}{review_message}.")
        return redirect("document_list")
    return render(request, "business/form_page.html", {"form": form, "title": "Upload documents", "back_url": "/documents/", "multipart": True})


@login_required
def document_download(request, document_id):
    document = get_object_or_404(Document.objects.select_related("project"), pk=document_id)
    if document.document_type == "ra_bills" and not can_access_ra_bills(request.user):
        raise PermissionDenied
    if document.project_id:
        project = project_or_404(request.user, document.project_id)
        if not has_project_permission(request.user, project, "documents", "view"):
            raise PermissionDenied
    elif document.owner_id != request.user.id:
        raise Http404("Document not found.")
    if not has_module_permission(request.user, "documents", "view"):
        raise PermissionDenied
    if document.review_status != "approved" and document.owner_id != request.user.pk:
        can_review = (
            has_project_permission(request.user, document.project, "documents", "approve")
            if document.project_id
            else is_admin(request.user) and has_module_permission(request.user, "documents", "approve")
        )
        if not can_review:
            raise Http404("Document not found.")
    mime_type = mimetypes.guess_type(document.original_name)[0] or "application/octet-stream"
    return private_project_file_response(
        request,
        file_field=document.file,
        resource_name="Document",
        filename=document.original_name,
        content_type=mime_type,
        project=document.project if document.project_id else None,
        module="documents",
        preview_type=document.preview_type,
        audit_object=document,
    )


@login_required
@require_POST
@require_module_permission("documents", "view")
@atomic_for_write_methods
def document_report_wrong(request, document_id):
    document = get_object_or_404(Document.objects.select_related("project"), pk=document_id)
    if not document.project_id:
        raise Http404("Project document not found.")
    if document.document_type == "ra_bills" and not can_access_ra_bills(request.user):
        raise PermissionDenied
    project = project_or_404(request.user, document.project_id)
    if not has_project_permission(request.user, project, "documents", "view"):
        raise PermissionDenied

    User = get_user_model()
    admins = User.objects.filter(is_active=True).filter(
        Q(is_superuser=True) | Q(business_profile__role__slug="admin")
    ).distinct()
    if not admins.exists():
        messages.error(request, "No active Admin account is configured to receive document reports.")
        return redirect("document_list")

    reason = request.POST.get("reason", "").strip()[:500]
    reporter = request.user.get_full_name() or request.user.username
    project_name = document.project.name
    description = reason or "No additional details were provided."
    message = (
        f"{reporter} reported '{document.title}' ({document.original_name}) in "
        f"{project_name} as incorrect. Reason: {description}"
    )
    for admin_user in admins:
        Notification.objects.create(
            recipient=admin_user,
            title="Document reported as incorrect",
            message=message,
            url=reverse("document_download", args=[document.pk]),
        )
    audit(request, "document.reported_wrong", document, details=reason)
    messages.success(request, "Your report was sent to the Admin team.")
    return redirect("document_list")


@login_required
@require_module_permission("inspections", "view")
def inspection_list(request):
    projects = accessible_projects(request.user)
    inspections = Inspection.objects.filter(project__in=projects).select_related("project", "stage", "inspector")
    if not is_admin(request.user):
        approvable_projects = projects if has_module_permission(request.user, "inspections", "approve") else Project.objects.none()
        inspections = inspections.filter(Q(review_status="approved") | Q(inspector=request.user) | Q(project__in=approvable_projects))
    return render(request, "business/inspection_list.html", {"inspections": inspections})


@login_required
@require_module_permission("inspections", "create")
@atomic_for_write_methods
def inspection_create(request, project_id):
    project = project_or_404(request.user, project_id)
    if not has_project_permission(request.user, project, "inspections", "create"):
        raise PermissionDenied
    form = InspectionForm(request.POST or None, project=project)
    observation_form = ObservationForm(request.POST or None, request.FILES or None, prefix="observation")
    attachment_form = InspectionAttachmentForm(request.POST or None, request.FILES or None)
    observation_form.fields["title"].required = False
    if request.method == "POST":
        inspection_valid = form.is_valid()
        observation_valid = observation_form.is_valid()
        attachments_valid = attachment_form.is_valid()
        if inspection_valid and observation_valid and attachments_valid:
            inspection = form.save(commit=False)
            inspection.project = project
            inspection.inspector = request.user
            inspection.review_status = "pending"
            inspection.save()
            if observation_form.cleaned_data.get("title"):
                observation = observation_form.save(commit=False)
                observation.inspection = inspection
                observation.save()
            uploads = attachment_form.cleaned_data["files"]
            for upload in uploads:
                attachment = InspectionAttachment.objects.create(
                    inspection=inspection,
                    file=upload,
                    original_name=upload.name[:255],
                    uploaded_by=request.user,
                )
                audit(request, "inspection.attachment_uploaded", attachment, details=inspection.title)
            audit(request, "inspection.created", inspection)
            confirmation = "Inspection submitted for approval."
            if uploads:
                confirmation += f" Uploaded {len(uploads)} supporting file{'s' if len(uploads) != 1 else ''}."
            messages.success(request, confirmation)
            return redirect("inspection_list")
    return render(request, "business/inspection_form.html", {
        "form": form, "observation_form": observation_form,
        "attachment_form": attachment_form, "project": project,
    })


@login_required
@atomic_for_write_methods
def project_inspection_setup(request, project_id):
    project = project_or_404(request.user, project_id)
    if not can_manage_inspection_setup(request.user, project):
        raise PermissionDenied("Only Admin, Sub Admin, Office Managers, and TLs can manage inspection stages and checklist items.")

    action = request.POST.get("action", "") if request.method == "POST" else ""
    stage_form = InspectionStageForm(request.POST if action == "add_stage" else None)
    checklist_form = InspectionChecklistItemForm(
        request.POST if action == "add_checklist_item" else None,
        project=project,
    )

    if request.method == "POST" and action == "add_stage" and stage_form.is_valid():
        stage = stage_form.save(commit=False)
        stage.project = project
        stage.save()
        audit(request, "inspection.stage_created", stage)
        messages.success(request, f"Inspection stage {stage.name} created.")
        return redirect("project_inspection_setup", project_id=project.pk)

    if request.method == "POST" and action == "add_checklist_item" and checklist_form.is_valid():
        checklist_item = checklist_form.save()
        audit(request, "inspection.checklist_item_created", checklist_item)
        messages.success(request, "Inspection checklist item created.")
        return redirect("project_inspection_setup", project_id=project.pk)

    if request.method == "POST" and action not in {"add_stage", "add_checklist_item"}:
        messages.error(request, "Choose whether to add a stage or a checklist item.")

    stages = project.inspection_stages.prefetch_related("checklist_items")
    return render(request, "business/inspection_setup.html", {
        "project": project,
        "stages": stages,
        "stage_form": stage_form,
        "checklist_form": checklist_form,
    })


@login_required
@require_POST
@atomic_for_write_methods
def inspection_resubmit(request, inspection_id):
    inspection = get_object_or_404(Inspection.objects.select_related("project"), pk=inspection_id)
    project = project_or_404(request.user, inspection.project_id)
    if not has_project_permission(request.user, project, "inspections", "edit"):
        raise PermissionDenied
    if inspection.review_status != "returned":
        messages.info(request, "This inspection is not waiting for changes.")
        return redirect("inspection_detail", inspection_id=inspection.pk)

    inspection.status = "complete"
    inspection.review_status = "pending"
    inspection.reviewed_by = None
    inspection.reviewed_at = None
    inspection.review_comment = ""
    inspection.save(update_fields=["status", "review_status", "reviewed_by", "reviewed_at", "review_comment"])
    audit(request, "inspection.resubmitted", inspection)
    messages.success(request, "Inspection resubmitted for approval.")
    return redirect("inspection_detail", inspection_id=inspection.pk)


@login_required
@atomic_for_write_methods
def inspection_detail(request, inspection_id):
    inspection = get_object_or_404(Inspection.objects.select_related("project", "stage"), pk=inspection_id)
    project = project_or_404(request.user, inspection.project_id)
    if not has_project_permission(request.user, project, "inspections", "view"):
        raise PermissionDenied
    if (
        inspection.review_status != "approved"
        and inspection.inspector_id != request.user.pk
        and not has_project_permission(request.user, project, "inspections", "approve")
    ):
        raise Http404("Inspection not found.")
    checklist_items = inspection.stage.checklist_items.all() if inspection.stage_id else []
    current_results = {result.checklist_item_id: result for result in inspection.results.all()}
    initial_results = [
        {
            "checklist_item": item.pk,
            "outcome": current_results[item.pk].outcome if item.pk in current_results else "pass",
            "note": current_results[item.pk].note if item.pk in current_results else "",
        }
        for item in checklist_items
    ]
    result_formset = InspectionResultFormSet(initial=initial_results, form_kwargs={"stage": inspection.stage})
    can_edit = has_project_permission(request.user, project, "inspections", "edit")
    if request.method == "POST":
        if not can_edit or not inspection.stage_id:
            raise PermissionDenied
        result_formset = InspectionResultFormSet(request.POST, form_kwargs={"stage": inspection.stage})
        if result_formset.is_valid():
            for form in result_formset:
                data = form.cleaned_data
                InspectionResult.objects.update_or_create(
                    inspection=inspection,
                    checklist_item=data["checklist_item"],
                    defaults={"outcome": data["outcome"], "note": data["note"]},
                )
            if inspection.review_status != "pending":
                inspection.review_status = "pending"
                inspection.reviewed_by = None
                inspection.reviewed_at = None
                inspection.review_comment = ""
                inspection.save(update_fields=["review_status", "reviewed_by", "reviewed_at", "review_comment"])
            audit(request, "inspection.checklist_saved", inspection)
            messages.success(request, "Checklist results saved.")
            return redirect("inspection_detail", inspection_id=inspection.pk)
    return render(request, "business/inspection_detail.html", {
        "inspection": inspection,
        "observations": inspection.observations.all(),
        "results": inspection.results.select_related("checklist_item"),
        "result_formset": result_formset,
        "attachments": inspection.attachments.select_related("uploaded_by"),
        "attachment_form": InspectionAttachmentForm(),
        "can_edit": can_edit,
        "can_resubmit": can_edit and inspection.review_status == "returned",
    })


@login_required
@require_POST
@atomic_for_write_methods
def inspection_attachment_upload(request, inspection_id):
    inspection = get_object_or_404(Inspection.objects.select_related("project"), pk=inspection_id)
    project = project_or_404(request.user, inspection.project_id)
    if not has_project_permission(request.user, project, "inspections", "edit"):
        raise PermissionDenied

    form = InspectionAttachmentForm(request.POST, request.FILES)
    if not form.is_valid():
        errors = [error for field_errors in form.errors.values() for error in field_errors]
        messages.error(request, " ".join(errors) or "Choose at least one file or photo to upload.")
        return redirect("inspection_detail", inspection_id=inspection.pk)

    uploads = form.cleaned_data["files"]
    if not uploads:
        messages.error(request, "Choose at least one file or photo to upload.")
        return redirect("inspection_detail", inspection_id=inspection.pk)

    for upload in uploads:
        attachment = InspectionAttachment.objects.create(
            inspection=inspection,
            file=upload,
            original_name=upload.name[:255],
            uploaded_by=request.user,
        )
        audit(request, "inspection.attachment_uploaded", attachment, details=inspection.title)
    if inspection.review_status != "pending":
        inspection.review_status = "pending"
        inspection.reviewed_by = None
        inspection.reviewed_at = None
        inspection.review_comment = ""
        inspection.save(update_fields=["review_status", "reviewed_by", "reviewed_at", "review_comment"])
    messages.success(request, f"Uploaded {len(uploads)} inspection file{'s' if len(uploads) != 1 else ''}.")
    return redirect("inspection_detail", inspection_id=inspection.pk)


@login_required
def inspection_attachment_open(request, attachment_id):
    attachment = get_object_or_404(
        InspectionAttachment.objects.select_related("inspection__project"),
        pk=attachment_id,
    )
    project = project_or_404(request.user, attachment.inspection.project_id)
    if not has_project_permission(request.user, project, "inspections", "view"):
        raise PermissionDenied
    inspection = attachment.inspection
    if (
        inspection.review_status != "approved"
        and inspection.inspector_id != request.user.pk
        and not has_project_permission(request.user, project, "inspections", "approve")
    ):
        raise Http404("Inspection attachment not found.")
    mime_type = mimetypes.guess_type(attachment.original_name)[0] or "application/octet-stream"
    return private_project_file_response(
        request,
        file_field=attachment.file,
        resource_name="Inspection attachment",
        filename=attachment.original_name,
        content_type=mime_type,
        project=project,
        module="inspections",
        preview_type=attachment.preview_type,
        audit_object=attachment,
    )


@login_required
def observation_photo(request, observation_id):
    observation = get_object_or_404(Observation.objects.select_related("inspection__project"), pk=observation_id)
    project = project_or_404(request.user, observation.inspection.project_id)
    if not has_project_permission(request.user, project, "inspections", "view"):
        raise PermissionDenied
    inspection = observation.inspection
    if (
        inspection.review_status != "approved"
        and inspection.inspector_id != request.user.pk
        and not has_project_permission(request.user, project, "inspections", "approve")
    ):
        raise Http404("Observation photo not found.")
    if not observation.photo:
        raise Http404("Photo not found.")
    mime_type = mimetypes.guess_type(observation.photo.name)[0] or "image/jpeg"
    return private_project_file_response(
        request,
        file_field=observation.photo,
        resource_name="Observation photo",
        filename=Path(observation.photo.name).name,
        content_type=mime_type,
        project=project,
        module="inspections",
        preview_type="image",
        audit_object=observation,
    )


@login_required
def inspection_result_photo(request, result_id):
    result = get_object_or_404(
        InspectionResult.objects.select_related("inspection__project", "inspection__inspector"),
        pk=result_id,
    )
    inspection = result.inspection
    project = project_or_404(request.user, inspection.project_id)
    if not has_project_permission(request.user, project, "inspections", "view"):
        raise PermissionDenied
    if (
        inspection.review_status != "approved"
        and inspection.inspector_id != request.user.pk
        and not has_project_permission(request.user, project, "inspections", "approve")
    ):
        raise Http404("Inspection checklist photo not found.")
    if not result.photo:
        raise Http404("Photo not found.")
    filename = Path(result.photo.name).name
    mime_type = mimetypes.guess_type(filename)[0] or "image/jpeg"
    return private_project_file_response(
        request,
        file_field=result.photo,
        resource_name="Inspection checklist photo",
        filename=filename,
        content_type=mime_type,
        project=project,
        module="inspections",
        preview_type="image",
        audit_object=result,
    )


def _report_projects(request):
    projects = accessible_projects(request.user)
    search = request.GET.get("q", "").strip()
    project_filter = request.GET.get("project", "").strip()
    status = request.GET.get("status", "").strip()
    date_from_input = request.GET.get("date_from", "").strip()
    date_to_input = request.GET.get("date_to", "").strip()
    date_from = parse_date(date_from_input)
    date_to = parse_date(date_to_input)
    valid_statuses = {value for value, _label in Project.STATUSES}

    if search:
        projects = projects.filter(Q(name__icontains=search) | Q(code__icontains=search) | Q(client_name__icontains=search))
    if project_filter.isdigit() and accessible_projects(request.user).filter(pk=project_filter).exists():
        projects = projects.filter(pk=project_filter)
    else:
        project_filter = ""
    if status in valid_statuses:
        projects = projects.filter(status=status)
    else:
        status = ""
    if date_from:
        projects = projects.filter(start_date__gte=date_from)
    else:
        date_from_input = ""
    if date_to:
        projects = projects.filter(start_date__lte=date_to)
    else:
        date_to_input = ""

    today = timezone.localdate()
    projects = projects.annotate(
        task_count=Count("tasks", distinct=True),
        open_task_count=Count("tasks", filter=~Q(tasks__status="done"), distinct=True),
        overdue_task_count=Count(
            "tasks",
            filter=Q(tasks__due_date__lt=today) & ~Q(tasks__status="done"),
            distinct=True,
        ),
        inspection_count=Count("inspections", distinct=True),
        pending_document_count=Count("documents", filter=Q(documents__review_status="pending"), distinct=True),
        pending_inspection_count=Count("inspections", filter=Q(inspections__review_status="pending"), distinct=True),
        pending_task_completion_count=Count(
            "tasks",
            filter=Q(tasks__completion_review_status="pending"),
            distinct=True,
        ),
        mobilized_employee_count=Count(
            "memberships",
            filter=Q(memberships__active=True, memberships__user__is_active=True),
            distinct=True,
        ),
        cv_document_count=Count(
            "documents",
            filter=Q(documents__document_type="cv"),
            distinct=True,
        ),
        pending_cv_count=Count(
            "documents",
            filter=Q(documents__document_type="cv", documents__review_status="pending"),
            distinct=True,
        ),
    )
    return projects, {
        "q": search,
        "project": project_filter,
        "status": status,
        "date_from": date_from_input,
        "date_to": date_to_input,
    }


def _report_finance_metrics(project_ids, *, can_view_ra_bills):
    metrics = {}
    record_queryset = FinancialRecord.objects.filter(project_id__in=project_ids)
    if not can_view_ra_bills:
        record_queryset = record_queryset.exclude(record_type__in={"ra_bill_soc", "ra_bills"})
    records = record_queryset.values("project_id").annotate(
        record_count=Count("pk"),
        amount_total=Sum("amount"),
        paid_count=Count("pk", filter=Q(status="paid")),
        paid_amount=Sum("amount", filter=Q(status="paid")),
    )
    for row in records:
        metrics[row["project_id"]] = {
            "finance_record_count": row["record_count"],
            "finance_total_amount": row["amount_total"] or Decimal("0.00"),
            "paid_finance_record_count": row["paid_count"],
            "paid_finance_total": row["paid_amount"] or Decimal("0.00"),
            "incoming_payment_count": 0,
            "incoming_payment_total": Decimal("0.00"),
        }
    incoming = IncomingPayment.objects.filter(project_id__in=project_ids).values("project_id").annotate(
        payment_count=Count("pk"),
        amount_total=Sum("amount"),
    )
    for row in incoming:
        metrics.setdefault(row["project_id"], {
            "finance_record_count": 0,
            "finance_total_amount": Decimal("0.00"),
            "paid_finance_record_count": 0,
            "paid_finance_total": Decimal("0.00"),
            "incoming_payment_count": 0,
            "incoming_payment_total": Decimal("0.00"),
        })
        metrics[row["project_id"]]["incoming_payment_count"] = row["payment_count"]
        metrics[row["project_id"]]["incoming_payment_total"] = row["amount_total"] or Decimal("0.00")
    return metrics


def _report_enrich_projects(projects, *, can_view_finance, can_view_ra_bills=True):
    project_rows = list(projects)
    finance_metrics = (
        _report_finance_metrics([project.pk for project in project_rows], can_view_ra_bills=can_view_ra_bills)
        if can_view_finance else {}
    )
    defaults = {
        "finance_record_count": 0,
        "finance_total_amount": Decimal("0.00"),
        "paid_finance_record_count": 0,
        "paid_finance_total": Decimal("0.00"),
        "incoming_payment_count": 0,
        "incoming_payment_total": Decimal("0.00"),
    }
    for project in project_rows:
        for name, value in {**defaults, **finance_metrics.get(project.pk, {})}.items():
            setattr(project, name, value)
    return project_rows


@login_required
def audit_history(request):
    if not can_view_audit_history(request.user):
        raise PermissionDenied("Audit history is available to Admin, Office Manager, and Sub Admin roles only.")

    logs = AuditLog.objects.select_related("actor", "project")
    visible_projects = accessible_projects(request.user)
    if not is_admin(request.user):
        logs = logs.filter(project__in=visible_projects)
    visible_logs = logs

    search = request.GET.get("q", "").strip()
    project_filter = request.GET.get("project", "").strip()
    actor_filter = request.GET.get("actor", "").strip()
    action_filter = request.GET.get("action", "").strip()
    object_filter = request.GET.get("object_type", "").strip()
    date_from = parse_date(request.GET.get("date_from", "").strip())
    date_to = parse_date(request.GET.get("date_to", "").strip())

    if project_filter.isdigit() and visible_projects.filter(pk=project_filter).exists():
        logs = logs.filter(project_id=project_filter)
    else:
        project_filter = ""
    if actor_filter.isdigit():
        logs = logs.filter(actor_id=actor_filter)
    else:
        actor_filter = ""
    if action_filter:
        logs = logs.filter(action__icontains=action_filter[:80])
    if object_filter:
        logs = logs.filter(object_type__iexact=object_filter[:80])
    if date_from:
        logs = logs.filter(created_at__date__gte=date_from)
    if date_to:
        logs = logs.filter(created_at__date__lte=date_to)
    if search:
        logs = logs.filter(
            Q(action__icontains=search)
            | Q(object_type__icontains=search)
            | Q(object_id__icontains=search)
            | Q(details__icontains=search)
            | Q(actor__username__icontains=search)
            | Q(actor__first_name__icontains=search)
            | Q(actor__last_name__icontains=search)
            | Q(project__name__icontains=search)
            | Q(project__code__icontains=search)
        )

    from django.core.paginator import Paginator
    page = Paginator(logs.order_by("-created_at", "-pk"), 50).get_page(request.GET.get("page"))
    actor_ids = visible_logs.exclude(actor_id__isnull=True).order_by().values_list("actor_id", flat=True).distinct()
    available_actors = get_user_model().objects.filter(pk__in=actor_ids).order_by("username")
    object_types = visible_logs.order_by().values_list("object_type", flat=True).distinct().order_by("object_type")
    return render(request, "business/audit_history.html", {
        "page_obj": page,
        "projects": visible_projects,
        "actors": available_actors,
        "object_types": object_types,
        "filters": {
            "q": search,
            "project": project_filter,
            "actor": actor_filter,
            "action": action_filter,
            "object_type": object_filter,
            "date_from": request.GET.get("date_from", "") if date_from else "",
            "date_to": request.GET.get("date_to", "") if date_to else "",
        },
    })


@login_required
@require_GET
def monthly_reviews(request):
    if not can_access_monthly_reviews(request.user):
        raise PermissionDenied
    projects = accessible_projects(request.user)
    reviews = MonthlyProjectReview.objects.filter(project__in=projects).select_related(
        "project", "created_by", "updated_by", "assigned_to",
    )
    role = role_for(request.user)
    if role and role.slug in {"tl", "office-manager"}:
        reviews = reviews.filter(
            Q(assigned_to=request.user)
            | Q(assigned_to__isnull=True, created_by=request.user)
        )
    project_id = request.GET.get("project", "").strip()
    if project_id.isdigit() and projects.filter(pk=project_id).exists():
        reviews = reviews.filter(project_id=project_id)
    else:
        project_id = ""
    status = request.GET.get("status", "").strip()
    if status in dict(MonthlyProjectReview.STATUSES):
        reviews = reviews.filter(status=status)
    else:
        status = ""
    review_rows = list(reviews[:500])
    for review in review_rows:
        review.can_edit = can_edit_monthly_review(request.user, review)
    return render(request, "business/monthly_review_list.html", {
        "reviews": review_rows,
        "projects": projects,
        "project_filter": project_id,
        "status_filter": status,
        "statuses": MonthlyProjectReview.STATUSES,
        "can_assign_reviews": can_assign_monthly_reviews(request.user),
    })


def _monthly_review_form_page(request, review=None):
    if not can_access_monthly_reviews(request.user):
        raise PermissionDenied
    projects = accessible_projects(request.user)
    initial = {}
    if review:
        initial = {**(review.responses or {}), "project": review.project_id, "review_month": review.review_month}
    else:
        project_id = request.GET.get("project", "").strip()
        selected = projects.filter(pk=project_id).first() if project_id.isdigit() else None
        if selected:
            initial["project"] = selected.pk
        elif projects.count() == 1:
            initial["project"] = projects.first().pk

    form = MonthlyProjectReviewForm(request.POST or None, projects=projects, initial=initial)
    if review:
        form.fields["project"].disabled = True
        form.fields["review_month"].disabled = True

    existing_review = None
    if request.method == "POST" and form.is_valid():
        project = form.cleaned_data["project"]
        review_month = form.cleaned_data["review_month"]
        duplicates = MonthlyProjectReview.objects.filter(project=project, review_month=review_month)
        if review:
            duplicates = duplicates.exclude(pk=review.pk)
        existing_review = duplicates.first()
        if existing_review:
            form.add_error("review_month", "A review already exists for this project and month.")
        elif request.POST.get("action") == "submit":
            form.validate_for_submission()

        if not form.errors:
            is_submitted = request.POST.get("action") == "submit"
            was_submitted = bool(review and review.status == "submitted")
            changed = form.has_changed()
            saved_review = review
            saved_review.responses = form.response_data()
            saved_review.status = "submitted" if is_submitted else "draft"
            saved_review.updated_by = request.user
            saved_review.submitted_at = timezone.now() if is_submitted else None
            saved_review.save()
            action_name = "submitted" if is_submitted else "saved"
            audit(request, f"monthly_review.{action_name}", saved_review, details=f"{project.code}, {review_month:%B %Y}")

            if is_submitted and (not was_submitted or changed):
                User = get_user_model()
                admin_ids = User.objects.filter(is_active=True).filter(
                    Q(is_superuser=True) | Q(business_profile__role__slug="admin")
                ).values_list("pk", flat=True)
                project_lead_ids = User.objects.filter(
                    is_active=True,
                    business_profile__role__slug__in=["sub-admin", "project-coordinator"],
                    project_memberships__project=project,
                    project_memberships__active=True,
                ).values_list("pk", flat=True)
                recipient_ids = set(admin_ids) | set(project_lead_ids)
                submitter_name = request.user.get_full_name() or request.user.username
                for recipient_id in recipient_ids - {request.user.pk}:
                    Notification.objects.create(
                        recipient_id=recipient_id,
                        title="Monthly project review submitted",
                        message=f"{project.code} — {project.name}: {review_month:%B %Y} review was submitted by {submitter_name}.",
                        url=reverse("monthly_review_detail", args=[saved_review.pk]),
                    )
            messages.success(
                request,
                "Monthly review submitted to Admin, Sub Admin, and Project Coordinator." if is_submitted else "Monthly review saved as a draft.",
            )
            return redirect("monthly_review_detail", review_id=saved_review.pk)

    return render(request, "business/monthly_review_form.html", {
        "form": form,
        "review": review,
        "existing_review": existing_review,
        "can_edit": True,
    })


@login_required
@atomic_for_write_methods
def monthly_review_new(request):
    if request.method not in {"GET", "POST"}:
        raise PermissionDenied
    if not can_assign_monthly_reviews(request.user):
        raise PermissionDenied
    projects = accessible_projects(request.user)
    project_id = request.GET.get("project", "").strip()
    selected_project = projects.filter(pk=project_id).first() if project_id.isdigit() else None
    form = MonthlyReviewAssignmentForm(
        request.POST or None,
        projects=projects,
        initial={"project": selected_project.pk} if selected_project else None,
    )
    existing_review = None
    if request.method == "POST" and form.is_valid():
        project = form.cleaned_data["project"]
        review_month = form.cleaned_data["review_month"]
        assigned_to = form.cleaned_data["assigned_to"]
        existing_review = MonthlyProjectReview.objects.filter(project=project, review_month=review_month).first()
        if existing_review:
            form.add_error("review_month", "A review is already assigned for this project and month.")
        else:
            try:
                with transaction.atomic():
                    review = MonthlyProjectReview.objects.create(
                        project=project,
                        review_month=review_month,
                        assigned_to=assigned_to,
                        created_by=request.user,
                        status="assigned",
                    )
            except IntegrityError:
                form.add_error("review_month", "A review is already assigned for this project and month.")
            else:
                audit(
                    request,
                    "monthly_review.assigned",
                    review,
                    details=f"{project.code}, {review_month:%B %Y}; assigned to {assigned_to.get_full_name() or assigned_to.username}.",
                )
                Notification.objects.create(
                    recipient=assigned_to,
                    title="Monthly project review assigned",
                    message=f"{project.code} — {project.name}: complete the monthly project review for {review_month:%B %Y}.",
                    url=reverse("monthly_review_edit", args=[review.pk]),
                )
                messages.success(request, "Monthly project review assigned. The TL or Office Manager has been notified.")
                return redirect("monthly_review_detail", review_id=review.pk)
    return render(request, "business/monthly_review_assignment.html", {
        "form": form,
        "existing_review": existing_review,
    })


@login_required
@atomic_for_write_methods
def monthly_review_edit(request, review_id):
    if request.method not in {"GET", "POST"}:
        raise PermissionDenied
    review = get_object_or_404(
        MonthlyProjectReview.objects.select_related("project", "created_by", "assigned_to"),
        pk=review_id,
        project__in=accessible_projects(request.user),
    )
    if not can_edit_monthly_review(request.user, review):
        raise PermissionDenied
    return _monthly_review_form_page(request, review=review)


@login_required
@require_GET
def monthly_review_detail(request, review_id):
    if not can_access_monthly_reviews(request.user):
        raise PermissionDenied
    review = get_object_or_404(
        MonthlyProjectReview.objects.select_related("project", "created_by", "updated_by", "assigned_to"),
        pk=review_id,
        project__in=accessible_projects(request.user),
    )
    if not can_view_monthly_review(request.user, review):
        raise PermissionDenied
    sections = deepcopy(MONTHLY_REVIEW_SECTIONS)
    for section in sections:
        for grid in section["tables"]:
            for row in grid["rows"]:
                for cell in row["cells"]:
                    if cell["kind"] == "field":
                        cell["value"] = (review.responses or {}).get(cell["name"], "")
    return render(request, "business/monthly_review_detail.html", {
        "review": review,
        "review_sections": sections,
        "can_edit": can_edit_monthly_review(request.user, review),
    })


@login_required
@require_GET
def monthly_review_download_word(request, review_id):
    if not can_access_monthly_reviews(request.user):
        raise PermissionDenied
    review = get_object_or_404(
        MonthlyProjectReview.objects.select_related("project", "assigned_to", "created_by"),
        pk=review_id,
        project__in=accessible_projects(request.user),
    )
    if not can_view_monthly_review(request.user, review):
        raise PermissionDenied
    response = HttpResponse(
        build_monthly_review_docx(review),
        content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    )
    response["Content-Disposition"] = f'attachment; filename="{monthly_review_filename(review)}"'
    return response


@login_required
@require_module_permission("finance", "view")
def finance_list(request):
    projects = accessible_projects(request.user)
    allow_ra_bills = can_access_ra_bills(request.user)
    finance_role = role_for(request.user)
    finance_filters_first = is_admin(request.user) or bool(
        finance_role and finance_role.slug in {"sub-admin", "project-coordinator"}
    )
    records = FinancialRecord.objects.filter(project__in=projects).select_related(
        "project", "created_by", "reviewed_by", "paid_by",
    )
    if not allow_ra_bills:
        records = records.exclude(record_type__in={"ra_bill_soc", "ra_bills"})
    record_type = request.GET.get("type", "").strip()
    status = request.GET.get("status", "").strip()
    project_id = request.GET.get("project", "").strip()
    search = request.GET.get("q", "").strip()
    date_from = parse_date(request.GET.get("date_from", "").strip())
    date_to = parse_date(request.GET.get("date_to", "").strip())
    record_types = [
        (value, label) for value, label in FinancialRecord.TYPES
        if allow_ra_bills or value != "ra_bill_soc"
    ]
    valid_types = {value for value, _label in record_types}
    valid_statuses = {value for value, _label in FinancialRecord.STATUSES}
    if record_type in valid_types:
        records = records.filter(record_type=record_type)
    else:
        record_type = ""
    if status in valid_statuses:
        records = records.filter(status=status)
    else:
        status = ""
    if project_id.isdigit() and projects.filter(pk=project_id).exists():
        records = records.filter(project_id=project_id)
    else:
        project_id = ""
    issue_project = projects.filter(pk=project_id).first() if project_id else None
    if issue_project is None and not project_id and projects.count() == 1:
        issue_project = projects.first()
    outstanding_issues = list(issue_project.outstanding_issues.all()) if issue_project else []
    can_edit_outstanding_issue = bool(
        issue_project and can_edit_project_outstanding_issue(request.user, issue_project)
    )
    for issue in outstanding_issues:
        issue.edit_form = ProjectOutstandingIssueForm(instance=issue, prefix=f"issue-{issue.pk}")
    outstanding_summary_items = (
        ProjectOutstandingSummaryItem.objects.filter(project=issue_project)
        if issue_project else ProjectOutstandingSummaryItem.objects.none()
    )
    outstanding_summary_total = outstanding_summary_items.aggregate(total=Sum("amount"))["total"] or Decimal("0.00")
    if date_from:
        records = records.filter(record_date__gte=date_from)
    if date_to:
        records = records.filter(record_date__lte=date_to)
    if search:
        records = records.filter(
            Q(reference__icontains=search)
            | Q(counterparty__icontains=search)
            | Q(description__icontains=search)
            | Q(project__name__icontains=search)
            | Q(project__code__icontains=search)
        )
    aggregates = records.aggregate(total=Sum("amount"))
    return render(request, "business/finance_list.html", {
        "records": records[:500],
        "projects": projects,
        "record_types": record_types,
        "statuses": FinancialRecord.STATUSES,
        "filters": {
            "type": record_type, "status": status, "project": project_id, "q": search,
            "date_from": request.GET.get("date_from", "") if date_from else "",
            "date_to": request.GET.get("date_to", "") if date_to else "",
        },
        "total_amount": aggregates["total"] or 0,
        "can_create": has_module_permission(request.user, "finance", "create"),
        "can_approve": has_module_permission(request.user, "finance", "approve"),
        "can_edit": has_module_permission(request.user, "finance", "edit"),
        "issue_project": issue_project,
        "finance_filters_first": finance_filters_first,
        "outstanding_issues": outstanding_issues,
        "can_edit_outstanding_issue": can_edit_outstanding_issue,
        "new_outstanding_issue_form": ProjectOutstandingIssueForm() if can_edit_outstanding_issue else None,
        "outstanding_summary_items": outstanding_summary_items,
        "outstanding_summary_total": outstanding_summary_total,
    })


@login_required
@require_module_permission("finance", "view")
def incoming_payment_list(request):
    projects = accessible_projects(request.user)
    payments = IncomingPayment.objects.filter(project__in=projects).select_related("project", "created_by")
    project_id = request.GET.get("project", "").strip()
    search = request.GET.get("q", "").strip()
    date_from_value = request.GET.get("date_from", "").strip()
    date_to_value = request.GET.get("date_to", "").strip()
    date_from = parse_date(date_from_value)
    date_to = parse_date(date_to_value)

    if project_id.isdigit() and projects.filter(pk=project_id).exists():
        payments = payments.filter(project_id=project_id)
    else:
        project_id = ""
    if date_from:
        payments = payments.filter(payment_date__gte=date_from)
    if date_to:
        payments = payments.filter(payment_date__lte=date_to)
    if search:
        payments = payments.filter(
            Q(project__name__icontains=search)
            | Q(project__code__icontains=search)
            | Q(payer__icontains=search)
            | Q(receipt_reference__icontains=search)
            | Q(bill_reference__icontains=search)
            | Q(description__icontains=search)
        )
    total = payments.aggregate(total=Sum("amount"))["total"] or Decimal("0.00")
    return render(request, "business/incoming_payment_list.html", {
        "payments": payments[:500],
        "projects": projects,
        "filters": {
            "project": project_id,
            "q": search,
            "date_from": date_from_value if date_from else "",
            "date_to": date_to_value if date_to else "",
        },
        "total_amount": total,
        "can_create": has_module_permission(request.user, "finance", "create"),
    })


@login_required
@require_module_permission("finance", "create")
@atomic_for_write_methods
def incoming_payment_create(request):
    projects = accessible_projects(request.user)
    initial = {"project": request.GET.get("project")} if request.method == "GET" and request.GET.get("project", "").isdigit() else None
    form = IncomingPaymentForm(
        request.POST or None,
        request.FILES or None,
        projects=projects,
        initial=initial,
    )
    if request.method == "POST" and form.is_valid():
        payment = form.save(commit=False)
        payment.created_by = request.user
        payment.attachment_name = payment.attachment.name if payment.attachment else ""
        payment.save()
        audit(
            request,
            "finance.incoming_payment_recorded",
            payment,
            details=f"{payment.project.code}: {payment.amount} received on {payment.payment_date:%d %b %Y}",
        )
        messages.success(request, "Incoming payment recorded.")
        return redirect("incoming_payment_list")
    return render(request, "business/form_page.html", {
        "form": form,
        "title": "Record incoming payment",
        "form_help": "Record a payment received for a project. Add the receipt or transaction reference and related bill reference where available.",
        "back_url": reverse("incoming_payment_list"),
        "multipart": True,
    })


@login_required
@require_module_permission("finance", "view")
def incoming_payment_attachment(request, payment_id):
    payment = get_object_or_404(
        IncomingPayment.objects.select_related("project"),
        pk=payment_id,
        project__in=accessible_projects(request.user),
    )
    if not payment.attachment:
        raise Http404("Incoming payment attachment not found.")
    filename = payment.attachment_name or Path(payment.attachment.name).name
    mime_type = mimetypes.guess_type(filename)[0] or "application/octet-stream"
    return private_project_file_response(
        request,
        file_field=payment.attachment,
        resource_name="Incoming payment attachment",
        filename=filename,
        content_type=mime_type,
        project=payment.project,
        module="finance",
        preview_type=payment.preview_type,
        audit_object=payment,
    )


@login_required
@require_module_permission("finance", "view")
@atomic_for_write_methods
def finance_outstanding_summary(request):
    projects = accessible_projects(request.user)
    can_edit_summary = is_admin(request.user)
    selection = request.POST if request.method == "POST" else request.GET
    project_id = selection.get("project", "").strip()
    project = projects.filter(pk=project_id).first() if project_id.isdigit() else None
    if project is None and projects.count() == 1:
        project = projects.first()
    if request.method == "POST" and (not can_edit_summary or project is None):
        raise PermissionDenied

    formset = None
    if can_edit_summary and project is not None:
        formset = ProjectOutstandingSummaryFormSet(
            request.POST or None,
            instance=project,
            prefix="items",
        )

    if request.method == "POST" and formset and formset.is_valid():
        items = formset.save(commit=False)
        for item in items:
            item.project = project
            if item.created_by_id is None:
                item.created_by = request.user
            item.updated_by = request.user
            item.save()
        for item in formset.deleted_objects:
            item.delete()
        formset.save_m2m()
        audit(request, "finance.outstanding_summary_updated", project, details="Project Outstanding Summary updated.")
        messages.success(request, "Outstanding Summary saved.")
        return redirect(f"{reverse('finance_outstanding_summary')}?project={project.pk}")

    summary_items = (
        ProjectOutstandingSummaryItem.objects.filter(project=project).select_related("created_by", "updated_by")
        if project else ProjectOutstandingSummaryItem.objects.none()
    )
    total_amount = summary_items.aggregate(total=Sum("amount"))["total"] or Decimal("0.00")
    return render(request, "business/finance_outstanding_summary.html", {
        "projects": projects,
        "project": project,
        "summary_items": summary_items,
        "total_amount": total_amount,
        "can_edit_summary": can_edit_summary,
        "formset": formset,
    })


@login_required
@require_POST
@atomic_for_write_methods
def finance_outstanding_issue_save(request, project_id, issue_id=None):
    project = project_or_404(request.user, project_id)
    if not can_edit_project_outstanding_issue(request.user, project):
        raise PermissionDenied

    if issue_id is None:
        issue = ProjectOutstandingIssue(project=project, created_by=request.user)
    else:
        issue = get_object_or_404(ProjectOutstandingIssue, pk=issue_id, project=project)
    form = ProjectOutstandingIssueForm(
        request.POST,
        instance=issue,
        prefix=f"issue-{issue.pk}" if issue_id is not None else None,
    )
    return_to = request.POST.get("return_to", "")
    if not url_has_allowed_host_and_scheme(
        return_to,
        allowed_hosts={request.get_host()},
        require_https=request.is_secure(),
    ):
        return_to = reverse("project_detail", args=[project.pk])
    if form.is_valid():
        issue = form.save(commit=False)
        issue.project = project
        if issue.created_by_id is None:
            issue.created_by = request.user
        issue.save()
        action = "created" if issue_id is None else "updated"
        audit(request, f"finance.outstanding_issue_{action}", issue, details=f"Project {project.code}: issue {action}.")
        messages.success(request, f"Outstanding Issue {action}.")
    else:
        messages.error(request, "Could not save the outstanding issue. Please try again.")
    return redirect(return_to)


@login_required
@require_module_permission("finance", "create")
@atomic_for_write_methods
def finance_create(request):
    projects = accessible_projects(request.user)
    initial = {"project": request.GET.get("project")} if request.method == "GET" and request.GET.get("project", "").isdigit() else None
    form = FinancialRecordForm(
        request.POST or None, request.FILES or None, projects=projects,
        allow_ra_bills=can_access_ra_bills(request.user), initial=initial,
    )
    if request.method == "POST" and form.is_valid():
        record = form.save(commit=False)
        record.created_by = request.user
        record.status = "draft"
        record.attachment_name = record.attachment.name if record.attachment else ""
        record.save()
        audit(request, "finance.created", record, details=f"{record.get_record_type_display()}: {record.reference or record.amount}")
        messages.success(request, "Financial record saved as a draft.")
        return redirect("finance_list")
    return render(request, "business/form_page.html", {
        "form": form, "title": "Add project financial record",
        "form_help": "Add an E-Invoice, RA Bill (SOC), or Escalation Bill (PVC), including the period, then submit it for review.",
        "back_url": reverse("finance_list"), "multipart": True,
    })


@login_required
@require_module_permission("finance", "view")
@atomic_for_write_methods
def finance_edit(request, record_id):
    record = get_object_or_404(
        FinancialRecord.objects.select_related("project", "created_by"),
        pk=record_id,
        project__in=accessible_projects(request.user),
    )
    if not has_project_permission(request.user, record.project, "finance", "edit"):
        raise PermissionDenied
    if record.record_type in {"ra_bill_soc", "ra_bills"} and not can_access_ra_bills(request.user):
        raise PermissionDenied
    if record.record_type in FinancialRecord.LEGACY_TYPE_LABELS:
        messages.error(request, "Legacy finance records are kept for history and cannot be edited. Create a new record using one of the current bill types.")
        return redirect("finance_list")
    if record.created_by_id != request.user.pk and not is_admin(request.user):
        raise PermissionDenied
    if record.status not in {"draft", "rejected"}:
        messages.error(request, "Only draft records or records returned for changes can be edited.")
        return redirect("finance_list")
    projects = accessible_projects(request.user)
    form = FinancialRecordForm(
        request.POST or None, request.FILES or None, instance=record, projects=projects,
        allow_ra_bills=can_access_ra_bills(request.user),
    )
    if request.method == "POST" and form.is_valid():
        record = form.save(commit=False)
        record.attachment_name = record.attachment.name if record.attachment else ""
        record.save()
        audit(request, "finance.updated", record, details=f"{record.get_record_type_display()}: {record.reference or record.amount}")
        messages.success(request, "Financial record updated.")
        return redirect("finance_list")
    return render(request, "business/form_page.html", {
        "form": form, "title": "Edit project financial record",
        "form_help": "Update this draft or returned financial record.",
        "back_url": reverse("finance_list"), "multipart": True,
    })


@login_required
@require_POST
@require_module_permission("finance", "view")
@atomic_for_write_methods
def finance_transition(request, record_id):
    record = get_object_or_404(
        FinancialRecord.objects.select_related("project", "created_by"),
        pk=record_id,
        project__in=accessible_projects(request.user),
    )
    if record.record_type in {"ra_bill_soc", "ra_bills"} and not can_access_ra_bills(request.user):
        raise PermissionDenied
    transition = request.POST.get("transition", "")
    comment = request.POST.get("comment", "").strip()[:1000]
    if transition == "submit":
        if (
            not has_project_permission(request.user, record.project, "finance", "edit")
            or record.created_by_id != request.user.pk
            or record.status not in {"draft", "rejected"}
        ):
            raise PermissionDenied
        record.status = "submitted"
        record.reviewed_by = None
        record.reviewed_at = None
        record.review_comment = ""
        action = "finance.submitted"
        message = "Financial record submitted for approval."
    elif transition in {"approve", "reject"}:
        if (
            not has_project_permission(request.user, record.project, "finance", "approve")
            or record.created_by_id == request.user.pk
            or record.status != "submitted"
        ):
            raise PermissionDenied
        record.status = "approved" if transition == "approve" else "rejected"
        record.reviewed_by = request.user
        record.reviewed_at = timezone.now()
        record.review_comment = comment
        action = f"finance.{record.status}"
        message = "Financial record approved." if transition == "approve" else "Financial record returned for changes."
        if record.created_by_id:
            Notification.objects.create(
                recipient=record.created_by,
                title=f"Financial record {record.status}",
                message=f"{record.get_record_type_display()} {record.reference or record.pk} for {record.project.name}: {comment or message}",
                url=reverse("finance_list"),
                priority="high",
            )
    elif transition == "pay":
        if (
            not has_project_permission(request.user, record.project, "finance", "approve")
            or record.record_type not in {"expense", "invoice", "ra_bill_soc", "escalation_bill_pvc", "e_invoice"}
            or record.status != "approved"
        ):
            raise PermissionDenied
        record.status = "paid"
        record.paid_by = request.user
        record.paid_at = timezone.now()
        action = "finance.paid"
        message = "Financial record marked as paid."
    else:
        raise PermissionDenied

    record.save(update_fields=[
        "status", "reviewed_by", "reviewed_at", "review_comment",
        "paid_by", "paid_at", "updated_at",
    ])
    audit(request, action, record, details=comment or f"{record.get_record_type_display()} {record.reference or record.pk}")
    messages.success(request, message)
    return redirect("finance_list")


@login_required
@require_module_permission("finance", "view")
def finance_attachment(request, record_id):
    record = get_object_or_404(
        FinancialRecord.objects.select_related("project"),
        pk=record_id,
        project__in=accessible_projects(request.user),
    )
    if record.record_type in {"ra_bill_soc", "ra_bills"} and not can_access_ra_bills(request.user):
        raise PermissionDenied
    if not record.attachment:
        raise Http404("Financial record attachment not found.")
    filename = record.attachment_name or Path(record.attachment.name).name
    mime_type = mimetypes.guess_type(filename)[0] or "application/octet-stream"
    return private_project_file_response(
        request,
        file_field=record.attachment,
        resource_name="Financial record attachment",
        filename=filename,
        content_type=mime_type,
        project=record.project,
        module="finance",
        preview_type=record.preview_type,
        audit_object=record,
    )


@login_required
@require_module_permission("reports", "view")
def report_view(request):
    projects, filters = _report_projects(request)
    project_ids = projects.values("pk")
    today = timezone.localdate()
    role = role_for(request.user)
    show_project_filter = is_admin(request.user) or bool(
        role and role.slug in {"sub-admin", "project-coordinator"}
    )
    can_view_mobilization = (
        has_module_permission(request.user, "projects", "view")
        and has_module_permission(request.user, "documents", "view")
    )
    can_view_finance = has_module_permission(request.user, "finance", "view")
    totals = {
        "projects": projects.count(),
        "tasks": Task.objects.filter(project_id__in=project_ids).count(),
        "open_tasks": Task.objects.filter(project_id__in=project_ids).exclude(status="done").count(),
        "overdue_tasks": Task.objects.filter(project_id__in=project_ids, due_date__lt=today).exclude(status="done").count(),
        "inspections": Inspection.objects.filter(project_id__in=project_ids).count(),
        "pending_documents": Document.objects.filter(project_id__in=project_ids, review_status="pending").count(),
        "pending_inspections": Inspection.objects.filter(project_id__in=project_ids, review_status="pending").count(),
        "pending_task_completions": Task.objects.filter(project_id__in=project_ids, completion_review_status="pending").count(),
    }
    completion_averages = projects.aggregate(
        physical=Avg("physical_completion_percent"),
        financial=Avg("financial_completion_percent"),
    )
    totals["average_physical"] = round(completion_averages["physical"] or 0)
    totals["average_financial"] = round(completion_averages["financial"] or 0)
    project_rows = _report_enrich_projects(
        projects,
        can_view_finance=can_view_finance,
        can_view_ra_bills=can_access_ra_bills(request.user),
    )
    if can_view_mobilization:
        totals["mobilized_employees"] = sum(project.mobilized_employee_count for project in project_rows)
        totals["cv_documents"] = sum(project.cv_document_count for project in project_rows)
        totals["pending_cvs"] = sum(project.pending_cv_count for project in project_rows)
    if can_view_finance:
        totals["finance_records"] = sum(project.finance_record_count for project in project_rows)
        totals["finance_total_amount"] = sum((project.finance_total_amount for project in project_rows), Decimal("0.00"))
        totals["paid_finance_total"] = sum((project.paid_finance_total for project in project_rows), Decimal("0.00"))
        totals["incoming_payments"] = sum(project.incoming_payment_count for project in project_rows)
        totals["incoming_payment_total"] = sum((project.incoming_payment_total for project in project_rows), Decimal("0.00"))
    return render(request, "business/reports.html", {
        "projects": project_rows,
        "project_choices": accessible_projects(request.user).order_by("name", "code"),
        "totals": totals,
        "filters": filters,
        "statuses": Project.STATUSES,
        "show_project_filter": show_project_filter,
        "can_view_mobilization": can_view_mobilization,
        "can_view_finance": can_view_finance,
        "can_export": (
            can_download_project_data(request.user)
            and has_module_permission(request.user, "reports", "export")
        ),
    })


@login_required
@require_module_permission("reports", "export")
def report_csv(request):
    if not can_download_project_data(request.user):
        raise PermissionDenied("Only Admin and Sub Admin can export project data.")
    projects, _filters = _report_projects(request)
    can_view_mobilization = has_module_permission(request.user, "projects", "view") and has_module_permission(request.user, "documents", "view")
    can_view_finance = has_module_permission(request.user, "finance", "view")
    AuditLog.objects.create(
        actor=request.user,
        action="report.exported",
        object_type="ProjectReport",
        object_id="csv",
        details=f"CSV export for {projects.count()} accessible project(s).",
        ip_address=request.META.get("REMOTE_ADDR"),
    )
    response = HttpResponse(content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = 'attachment; filename="project-summary.csv"'
    response.write("\ufeff")
    writer = csv.writer(response)
    project_rows = _report_enrich_projects(
        projects,
        can_view_finance=can_view_finance,
        can_view_ra_bills=can_access_ra_bills(request.user),
    )
    headers, rows = _report_export_data(
        project_rows,
        can_view_mobilization=can_view_mobilization,
        can_view_finance=can_view_finance,
    )
    writer.writerow(headers)

    def spreadsheet_safe(value):
        value = str(value)
        if value.startswith(("=", "+", "-", "@", "\t", "\r")):
            return "'" + value
        return value

    for row in rows:
        writer.writerow([spreadsheet_safe(value) for value in row])
    return response


def _report_export_data(projects, *, can_view_mobilization=True, can_view_finance=True):
    headers = [
        "Project code", "Project", "Client", "Status", "Project cost",
        "Physical completion (%)", "Financial completion (%)", "Tasks",
        "Open tasks", "Overdue tasks", "Inspections", "Pending documents",
        "Pending inspections", "Pending task completions",
    ]
    if can_view_mobilization:
        headers.extend(["Active project members", "CVs uploaded", "CVs awaiting approval"])
    if can_view_finance:
        headers.extend([
            "Finance records", "Bill amount", "Paid bills", "Amount paid",
            "Incoming payments", "Amount received",
        ])
    rows = []
    for project in projects:
        row = [
            project.code, project.name, project.client_name, project.get_status_display(),
            project.cost if project.cost is not None else "",
            project.physical_completion_percent, project.financial_completion_percent,
            project.task_count, project.open_task_count, project.overdue_task_count,
            project.inspection_count, project.pending_document_count,
            project.pending_inspection_count, project.pending_task_completion_count,
        ]
        if can_view_mobilization:
            row.extend([project.mobilized_employee_count, project.cv_document_count, project.pending_cv_count])
        if can_view_finance:
            row.extend([
                project.finance_record_count, project.finance_total_amount,
                project.paid_finance_record_count, project.paid_finance_total,
                project.incoming_payment_count, project.incoming_payment_total,
            ])
        rows.append(row)
    return headers, rows


@login_required
@require_module_permission("reports", "export")
def report_xlsx(request):
    if not can_download_project_data(request.user):
        raise PermissionDenied("Only Admin and Sub Admin can export project data.")
    projects, _filters = _report_projects(request)
    can_view_mobilization = has_module_permission(request.user, "projects", "view") and has_module_permission(request.user, "documents", "view")
    can_view_finance = has_module_permission(request.user, "finance", "view")
    AuditLog.objects.create(
        actor=request.user,
        action="report.exported",
        object_type="ProjectReport",
        object_id="xlsx",
        details=f"Excel export for {projects.count()} accessible project(s).",
        ip_address=request.META.get("REMOTE_ADDR"),
    )
    project_rows = _report_enrich_projects(
        projects,
        can_view_finance=can_view_finance,
        can_view_ra_bills=can_access_ra_bills(request.user),
    )
    headers, rows = _report_export_data(
        project_rows,
        can_view_mobilization=can_view_mobilization,
        can_view_finance=can_view_finance,
    )
    sheet_rows = [headers, *rows]

    def column_name(index):
        name = ""
        while index:
            index, remainder = divmod(index - 1, 26)
            name = chr(65 + remainder) + name
        return name

    worksheet_rows = []
    def xml_text(value):
        text_value = str(value)
        text_value = "".join(
            character for character in text_value
            if ord(character) in {9, 10, 13}
            or 0x20 <= ord(character) <= 0xD7FF
            or 0xE000 <= ord(character) <= 0xFFFD
            or 0x10000 <= ord(character) <= 0x10FFFF
        )
        return escape(text_value)

    for row_index, values in enumerate(sheet_rows, start=1):
        cells = []
        for column_index, value in enumerate(values, start=1):
            cell_ref = f"{column_name(column_index)}{row_index}"
            if isinstance(value, (int, float, Decimal)) and not isinstance(value, bool):
                cells.append(f'<c r="{cell_ref}" t="n"><v>{escape(str(value))}</v></c>')
            else:
                text_value = xml_text(value)
                cells.append(f'<c r="{cell_ref}" t="inlineStr"><is><t xml:space="preserve">{text_value}</t></is></c>')
        worksheet_rows.append(f'<row r="{row_index}">{"".join(cells)}</row>')

    workbook_parts = {
        "[Content_Types].xml": (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
            '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
            '</Types>'
        ),
        "_rels/.rels": (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
            '</Relationships>'
        ),
        "xl/workbook.xml": (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            '<sheets><sheet name="Project Summary" sheetId="1" r:id="rId1"/></sheets></workbook>'
        ),
        "xl/_rels/workbook.xml.rels": (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>'
            '</Relationships>'
        ),
        "xl/worksheets/sheet1.xml": (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            f'<sheetData>{"".join(worksheet_rows)}</sheetData></worksheet>'
        ),
    }
    buffer = BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as workbook:
        for filename, content in workbook_parts.items():
            workbook.writestr(filename, content)
    response = HttpResponse(
        buffer.getvalue(),
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    response["Content-Disposition"] = 'attachment; filename="project-summary.xlsx"'
    return response


@login_required
@require_module_permission("reports", "export")
def report_pdf(request):
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    if not can_download_project_data(request.user):
        raise PermissionDenied("Only Admin and Sub Admin can export project data.")
    projects, _filters = _report_projects(request)
    can_view_mobilization = has_module_permission(request.user, "projects", "view") and has_module_permission(request.user, "documents", "view")
    can_view_finance = has_module_permission(request.user, "finance", "view")
    AuditLog.objects.create(
        actor=request.user,
        action="report.exported",
        object_type="ProjectReport",
        object_id="pdf",
        details=f"PDF export for {projects.count()} accessible project(s).",
        ip_address=request.META.get("REMOTE_ADDR"),
    )
    project_rows = _report_enrich_projects(
        projects,
        can_view_finance=can_view_finance,
        can_view_ra_bills=can_access_ra_bills(request.user),
    )
    headers, rows = _report_export_data(
        project_rows,
        can_view_mobilization=can_view_mobilization,
        can_view_finance=can_view_finance,
    )
    styles = getSampleStyleSheet()
    header_style = ParagraphStyle("ProjectReportHeader", parent=styles["Normal"], fontName="Helvetica-Bold", fontSize=6.5, leading=8, textColor=colors.white)
    cell_style = ParagraphStyle("ProjectReportCell", parent=styles["Normal"], fontName="Helvetica", fontSize=6.5, leading=8)

    def pdf_cell(value, style):
        safe_text = str(value).encode("cp1252", "replace").decode("cp1252")
        return Paragraph(escape(safe_text).replace("\n", "<br/>"), style)

    buffer = BytesIO()
    document = SimpleDocTemplate(
        buffer, pagesize=landscape(A4), rightMargin=12 * mm, leftMargin=12 * mm,
        topMargin=12 * mm, bottomMargin=12 * mm, title="Project Operational and Finance Report",
    )
    story = [
        Paragraph("Project operational and finance report", styles["Title"]),
        Spacer(1, 3 * mm),
        Paragraph(f"Generated {timezone.localtime():%d %b %Y, %H:%M} · {len(project_rows)} project(s)", styles["Normal"]),
        Spacer(1, 5 * mm),
    ]
    index_by_header = {header: index for index, header in enumerate(headers)}
    table_groups = [(
        "Project delivery summary",
        ["Project code", "Project", "Client", "Status", "Project cost", "Physical completion (%)", "Financial completion (%)", "Tasks", "Open tasks", "Overdue tasks", "Inspections", "Pending documents", "Pending inspections", "Pending task completions"],
        [38, 95, 75, 43, 58, 47, 47, 36, 38, 40, 44, 43, 43, 48],
    )]
    if can_view_mobilization:
        table_groups.append((
            "Mobilization",
            ["Project code", "Project", "Active project members", "CVs uploaded", "CVs awaiting approval"],
            [42, 145, 75, 65, 105],
        ))
    if can_view_finance:
        table_groups.append((
            "Finance",
            ["Project code", "Project", "Finance records", "Bill amount", "Paid bills", "Amount paid", "Incoming payments", "Amount received"],
            [42, 135, 65, 85, 55, 80, 75, 90],
        ))

    for group_title, group_headers, col_widths in table_groups:
        group_indexes = [index_by_header[header] for header in group_headers]
        table_data = [[pdf_cell(header, header_style) for header in group_headers]]
        for row in rows:
            table_data.append([pdf_cell(row[index], cell_style) for index in group_indexes])
        table = Table(table_data, repeatRows=1, colWidths=col_widths, hAlign="LEFT")
        table.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1557a0")),
            ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
            ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
            ("FONTSIZE", (0, 0), (-1, -1), 7),
            ("LEADING", (0, 0), (-1, -1), 9),
            ("GRID", (0, 0), (-1, -1), 0.25, colors.HexColor("#d8e0ea")),
            ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f3f6fa")]),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("LEFTPADDING", (0, 0), (-1, -1), 4),
            ("RIGHTPADDING", (0, 0), (-1, -1), 4),
        ]))
        story.extend([Paragraph(group_title, styles["Heading2"]), Spacer(1, 2 * mm), table, Spacer(1, 5 * mm)])
    document.build(story)
    response = HttpResponse(buffer.getvalue(), content_type="application/pdf")
    response["Content-Disposition"] = 'attachment; filename="project-summary.pdf"'
    return response


@login_required
def review_queue(request):
    projects = accessible_projects(request.user)
    can_review_documents = has_module_permission(request.user, "documents", "approve")
    can_review_inspections = has_module_permission(request.user, "inspections", "approve")
    can_review_tasks = has_module_permission(request.user, "tasks", "approve")

    documents = Document.objects.none()
    my_documents = Document.objects.filter(
        owner=request.user,
        review_status="pending",
    ).exclude(document_type="ra_bills").filter(
        Q(project__isnull=True) | Q(project__in=projects),
    ).select_related("project", "owner")
    inspections = Inspection.objects.none()
    tasks = Task.objects.none()
    if can_review_documents:
        documents = Document.objects.filter(review_status="pending").exclude(owner=request.user).select_related("project", "owner")
        if not is_admin(request.user):
            documents = documents.filter(project__in=projects)
    if can_review_inspections:
        inspections = Inspection.objects.filter(
            review_status="pending", project__in=projects,
        ).select_related("project", "stage", "inspector").exclude(inspector=request.user)
    if can_review_tasks:
        tasks = Task.objects.filter(
            completion_review_status="pending", project__in=projects,
        ).select_related("project", "assigned_to", "completion_submitted_by").exclude(completion_submitted_by=request.user)

    return render(request, "business/review_queue.html", {
        "documents": documents,
        "my_documents": my_documents,
        "inspections": inspections,
        "tasks": tasks,
        "can_review_documents": can_review_documents,
        "can_review_inspections": can_review_inspections,
        "can_review_tasks": can_review_tasks,
    })


@login_required
@require_POST
@atomic_for_write_methods
def review_decision(request, item_type, item_id):
    form = ReviewDecisionForm(request.POST)
    if not form.is_valid():
        messages.error(request, "Choose approve or request changes, then try again.")
        return redirect("review_queue")

    if item_type == "document":
        item = get_object_or_404(Document.objects.select_related("project", "owner"), pk=item_id)
        module = "documents"
        submitter = item.owner
        if item.project_id:
            allowed = has_project_permission(request.user, item.project, module, "approve")
        else:
            allowed = is_admin(request.user) and has_module_permission(request.user, module, "approve")
        current_status = item.review_status
        status_field = "review_status"
        reviewed_by_field = "reviewed_by"
        reviewed_at_field = "reviewed_at"
        comment_field = "review_comment"
        destination = reverse("document_list")
    elif item_type == "inspection":
        item = get_object_or_404(Inspection.objects.select_related("project", "inspector"), pk=item_id)
        module = "inspections"
        submitter = item.inspector
        allowed = has_project_permission(request.user, item.project, module, "approve")
        current_status = item.review_status
        status_field = "review_status"
        reviewed_by_field = "reviewed_by"
        reviewed_at_field = "reviewed_at"
        comment_field = "review_comment"
        destination = reverse("inspection_detail", args=[item.pk])
    elif item_type == "task":
        item = get_object_or_404(Task.objects.select_related("project", "completion_submitted_by"), pk=item_id)
        module = "tasks"
        submitter = item.completion_submitted_by
        allowed = has_project_permission(request.user, item.project, module, "approve")
        current_status = item.completion_review_status
        status_field = "completion_review_status"
        reviewed_by_field = "completion_reviewed_by"
        reviewed_at_field = "completion_reviewed_at"
        comment_field = "completion_review_comment"
        destination = reverse("project_detail", args=[item.project_id])
    else:
        raise Http404("Review item not found.")

    if not allowed:
        raise Http404("Review item not found.")
    if submitter is not None and submitter.pk == request.user.pk:
        raise PermissionDenied("You cannot approve your own submission.")
    if current_status != "pending":
        messages.info(request, "This item has already been reviewed.")
        return redirect("review_queue")

    decision = form.cleaned_data["decision"]
    comment = form.cleaned_data["comment"].strip()
    approved = decision == "approve"
    setattr(item, status_field, "approved" if approved else "returned")
    setattr(item, reviewed_by_field, request.user)
    setattr(item, reviewed_at_field, timezone.now())
    setattr(item, comment_field, comment)
    if item_type == "task" and not approved:
        item.status = "in_progress"
    item.save()
    action_name = "approved" if approved else "returned"
    audit(request, f"{item_type}.{action_name}", item, details=comment)

    review_word = "approved" if approved else "returned for changes"
    if submitter is not None:
        Notification.objects.create(
            recipient=submitter,
            title=f"{item_type.title()} {review_word}",
            message=comment or f"Your {item_type} submission was {review_word}.",
            url=destination,
            priority="normal" if approved else "high",
        )
    reminder_url = f"{reverse('review_queue')}?item={item_type}-{item.pk}#review-{item_type}-{item.pk}"
    Notification.objects.filter(url=reminder_url).delete()
    messages.success(request, f"{item_type.title()} {review_word}.")
    return redirect("review_queue")


@login_required
@require_module_permission("notifications", "view")
def notification_list(request):
    sync_overdue_dpr_reminders(request.user)
    notifications = Notification.objects.filter(
        recipient=request.user,
        dismissed_at__isnull=True,
    )
    return render(request, "business/notifications.html", {
        "notifications": notifications[:100],
        "can_delete_notifications": True,
    })


@login_required
@require_POST
@atomic_for_write_methods
def notification_read(request, notification_id):
    notification = get_object_or_404(
        Notification.objects.filter(dismissed_at__isnull=True),
        pk=notification_id,
        recipient=request.user,
    )
    if not has_module_permission(request.user, "notifications", "view"):
        raise PermissionDenied
    notification.read_at = timezone.now()
    notification.save(update_fields=["read_at"])
    return redirect("notifications")


@login_required
@require_POST
@atomic_for_write_methods
def notification_delete(request, notification_id):
    if not has_module_permission(request.user, "notifications", "view"):
        raise PermissionDenied
    notification = get_object_or_404(
        Notification.objects.filter(dismissed_at__isnull=True),
        pk=notification_id,
        recipient=request.user,
    )
    notification.dismissed_at = timezone.now()
    notification.save(update_fields=["dismissed_at"])
    messages.success(request, "Notification deleted.")
    return redirect("notifications")


@login_required
@atomic_for_write_methods
def my_profile(request):
    profile, _ = UserProfile.objects.get_or_create(user=request.user)
    form = MyProfileForm(request.POST or None, user=request.user, profile=profile)
    if request.method == "POST" and form.is_valid():
        form.save()
        audit(request, "profile.updated", profile)
        messages.success(request, "Profile updated.")
        return redirect("my_profile")
    return render(request, "business/form_page.html", {
        "form": form, "title": "My profile", "back_url": "/",
        "form_help": "Update the contact details shown to your company.",
    })



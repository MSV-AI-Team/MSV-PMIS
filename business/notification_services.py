from datetime import timedelta
from urllib.parse import urlencode

from django.urls import reverse
from django.utils import timezone

from .models import Document, Inspection, Notification, ProjectAttendance, Task
from .permissions import accessible_projects, has_module_permission, is_admin, role_for


def dpr_upload_url(project_id, attendance_date):
    query = urlencode({
        "project": project_id,
        "document_type": "dpr",
        "report_start_date": attendance_date.isoformat(),
    })
    return f"{reverse('document_create')}?{query}"


ATTENDANCE_REMINDER_TITLE = "Attendance not recorded"


def attendance_reminder_url(reminder_date):
    query = urlencode({"attendance_reminder": reminder_date.isoformat()})
    return f"{reverse('project_list')}?{query}"


def clear_daily_attendance_reminders(user):
    Notification.objects.filter(
        recipient=user,
        title=ATTENDANCE_REMINDER_TITLE,
    ).delete()


def sync_overdue_dpr_reminders(user, current_time=None):
    """Create reminders for attendance, DPR, overdue tasks, reviews, and stale CV approvals."""
    if not user.is_authenticated or not user.is_active:
        return

    role = role_for(user)
    now = timezone.localtime(current_time or timezone.now())
    today = now.date()
    enabled_projects = accessible_projects(user).filter(attendance_enabled=True)

    attendance_url = attendance_reminder_url(today)
    attendance_reminders = Notification.objects.filter(
        recipient=user,
        title=ATTENDANCE_REMINDER_TITLE,
    )
    if is_admin(user) or not has_module_permission(user, "site_attendance", "create") or not enabled_projects.exists():
        attendance_reminders.delete()
    else:
        attendance_reminders.exclude(url=attendance_url).delete()
        has_checked_in_today = ProjectAttendance.objects.filter(
            employee=user,
            project__in=enabled_projects,
            event_type="check_in",
            event_date=today,
        ).exists()
        if has_checked_in_today:
            attendance_reminders.filter(url=attendance_url).delete()
        else:
            Notification.objects.get_or_create(
                recipient=user,
                url=attendance_url,
                title=ATTENDANCE_REMINDER_TITLE,
                defaults={
                    "message": "You have not recorded attendance today. Check in for your assigned project.",
                    "priority": "normal",
                },
            )

    if role is not None and "engineer" in f"{role.slug} {role.name}".casefold():
        disabled_checkins = ProjectAttendance.objects.filter(
            employee=user,
            project__attendance_enabled=False,
            event_type="check_in",
        ).values_list("project_id", "event_date").distinct()
        for project_id, attendance_date in disabled_checkins:
            Notification.objects.filter(
                recipient=user,
                url=dpr_upload_url(project_id, attendance_date),
            ).delete()

        latest_due_attendance_date = today - timedelta(days=1)
        if now.hour < 10:
            latest_due_attendance_date -= timedelta(days=1)
        attendance_days = ProjectAttendance.objects.filter(
            employee=user,
            project__attendance_enabled=True,
            event_type="check_in",
            event_date__lte=latest_due_attendance_date,
        ).order_by("event_date", "project_id").values(
            "project_id", "project__name", "event_date"
        ).distinct()

        for attendance in attendance_days:
            attendance_date = attendance["event_date"]
            reminder_url = dpr_upload_url(attendance["project_id"], attendance_date)
            dpr_exists = Document.objects.filter(
                owner=user,
                project_id=attendance["project_id"],
                document_type="dpr",
                report_start_date=attendance_date,
            ).exists()
            if dpr_exists:
                Notification.objects.filter(recipient=user, url=reminder_url).delete()
                continue
            Notification.objects.get_or_create(
                recipient=user,
                url=reminder_url,
                defaults={
                    "title": "Upload your DPR",
                    "message": (
                        f"You recorded attendance for {attendance['project__name']} on "
                        f"{attendance_date:%d %b %Y}. Upload the DPR for that project day."
                    ),
                    "priority": "high",
                },
            )

    overdue_tasks = Task.objects.filter(
        assigned_to=user,
        due_date__lt=today,
    ).exclude(status="done").select_related("project")
    active_task_urls = []
    for task in overdue_tasks:
        url = f"{reverse('project_detail', args=[task.project_id])}?task={task.pk}"
        active_task_urls.append(url)
        days_late = (today - task.due_date).days
        Notification.objects.get_or_create(
            recipient=user,
            url=url,
            defaults={
                "title": "Overdue task",
                "message": f"{task.title} for {task.project.name} is {days_late} day(s) overdue.",
                "priority": "high",
            },
        )
    Notification.objects.filter(recipient=user, title="Overdue task").exclude(url__in=active_task_urls).delete()

    active_escalation_urls = []
    if has_module_permission(user, "tasks", "approve"):
        escalation_cutoff = today - timedelta(days=3)
        escalated_tasks = Task.objects.filter(
            project__in=accessible_projects(user),
            assigned_to__isnull=False,
            due_date__lte=escalation_cutoff,
        ).exclude(status="done").select_related("project", "assigned_to")
        for task in escalated_tasks:
            if task.assigned_to_id == user.pk:
                continue
            url = f"{reverse('project_detail', args=[task.project_id])}?task={task.pk}"
            active_escalation_urls.append(url)
            days_late = (today - task.due_date).days
            Notification.objects.get_or_create(
                recipient=user,
                url=url,
                defaults={
                    "title": "Task overdue escalation",
                    "message": f"{task.title}, assigned to {task.assigned_to}, is {days_late} day(s) overdue.",
                    "priority": "high",
                },
            )
    Notification.objects.filter(recipient=user, title="Task overdue escalation").exclude(url__in=active_escalation_urls).delete()

    review_cutoff = now - timedelta(days=2)
    active_review_urls = []
    project_scope = accessible_projects(user)
    review_items = []
    if has_module_permission(user, "documents", "approve"):
        documents = Document.objects.filter(
            review_status="pending", uploaded_at__lt=review_cutoff,
        ).exclude(owner=user).select_related("project", "owner")
        if not is_admin(user):
            documents = documents.filter(project__in=project_scope)
        review_items.extend(("document", item.pk, item.title, item.uploaded_at, item.project_id, item.project.name if item.project_id else "") for item in documents)
    if has_module_permission(user, "inspections", "approve"):
        inspections = Inspection.objects.filter(
            review_status="pending", created_at__lt=review_cutoff, project__in=project_scope,
        ).exclude(inspector=user).select_related("project")
        review_items.extend(("inspection", item.pk, item.title, item.created_at, item.project_id, item.project.name) for item in inspections)
    if has_module_permission(user, "tasks", "approve"):
        tasks = Task.objects.filter(
            completion_review_status="pending",
            completion_submitted_at__lt=review_cutoff,
            project__in=project_scope,
        ).exclude(completion_submitted_by=user).select_related("project")
        review_items.extend(("task", item.pk, item.title, item.completion_submitted_at, item.project_id, item.project.name) for item in tasks)

    for item_type, item_id, title, submitted_at, _project_id, project_name in review_items:
        item_url = f"{reverse('review_queue')}?item={item_type}-{item_id}#review-{item_type}-{item_id}"
        active_review_urls.append(item_url)
        age_days = (now.date() - timezone.localtime(submitted_at).date()).days if submitted_at else 0
        Notification.objects.get_or_create(
            recipient=user,
            url=item_url,
            defaults={
                "title": f"Pending review: {item_type.title()}",
                "message": f"{title}{f' for {project_name}' if project_name else ''} has awaited review for {age_days} day(s).",
                "priority": "high",
            },
        )
    Notification.objects.filter(recipient=user, title__startswith="Pending review:").exclude(url__in=active_review_urls).delete()

    cv_review_cutoff = now - timedelta(days=14)
    active_cv_escalation_urls = []
    if has_module_permission(user, "documents", "approve"):
        overdue_cvs = Document.objects.filter(
            document_type="cv",
            review_status="pending",
            uploaded_at__lte=cv_review_cutoff,
        ).exclude(owner=user).select_related("project", "owner")
        if not is_admin(user):
            overdue_cvs = overdue_cvs.filter(project__in=project_scope)
        for document in overdue_cvs:
            cv_url = f"{reverse('review_queue')}?item=document-{document.pk}#review-document-{document.pk}"
            active_cv_escalation_urls.append(cv_url)
            project_name = document.project.name if document.project_id else ""
            Notification.objects.get_or_create(
                recipient=user,
                title="CV approval overdue",
                url=cv_url,
                defaults={
                    "message": (
                        f"{document.title}{f' for {project_name}' if project_name else ''} "
                        "has been waiting for CV approval for at least 14 days."
                    ),
                    "priority": "high",
                },
            )
    Notification.objects.filter(
        recipient=user,
        title="CV approval overdue",
    ).exclude(url__in=active_cv_escalation_urls).delete()

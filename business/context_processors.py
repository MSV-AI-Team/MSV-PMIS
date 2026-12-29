from .models import CompanySettings, Notification
from .permissions import (
    can_download_project_data as user_can_download_project_data,
    can_expand_file_preview as user_can_expand_file_preview,
    can_use_preview_actions as user_can_use_preview_actions,
    has_module_permission,
    has_valid_project_assignment,
)


def company_context(request):
    if not request.user.is_authenticated:
        return {
            "company_name": "MSV Inc",
            "can_download_project_data": False,
            "can_expand_file_preview": False,
            "can_use_preview_actions": False,
            "project_assignment_conflict": False,
            "notification_unread_count": 0,
        }
    company = CompanySettings.objects.filter(pk=1).first()
    unread_notification_count = 0
    if has_module_permission(request.user, "notifications", "view"):
        unread_notification_count = Notification.objects.filter(
            recipient=request.user,
            dismissed_at__isnull=True,
            read_at__isnull=True,
        ).count()
    return {
        "company_name": company.name if company else "MSV Inc",
        "can_download_project_data": user_can_download_project_data(request.user),
        "can_expand_file_preview": user_can_expand_file_preview(request.user),
        "can_use_preview_actions": user_can_use_preview_actions(request.user),
        "project_assignment_conflict": not has_valid_project_assignment(request.user),
        "notification_unread_count": unread_notification_count,
    }

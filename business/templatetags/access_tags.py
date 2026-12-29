from django import template
from django.utils.html import format_html_join
import re
from datetime import datetime

from django.utils import timezone
from business.formatters import format_indian_cost
from business.models import MULTI_PROJECT_ROLE_SLUGS
from business.permissions import (
    accessible_projects,
    can_access_ra_bills,
    can_access_monthly_reviews as user_can_access_monthly_reviews,
    can_download_project_data as user_can_download_project_data,
    can_view_audit_history as user_can_view_audit_history,
    has_module_permission,
    is_admin,
    role_for,
)

register = template.Library()

COMPLETED_STATUSES = {"done", "complete", "completed", "resolved", "closed", "paid"}


@register.filter
def indian_cost(value):
    return format_indian_cost(value)


@register.filter
def is_overdue(value):
    due_date = getattr(value, "due_date", None)
    if due_date is None:
        return False
    if isinstance(due_date, datetime):
        due_date = timezone.localtime(due_date).date() if timezone.is_aware(due_date) else due_date.date()
    if due_date >= timezone.localdate():
        return False
    return getattr(value, "status", "") not in COMPLETED_STATUSES


@register.filter
def numbered_lines(value):
    lines = []
    for line in str(value or "").splitlines():
        line = line.strip()
        if not line:
            continue
        line = re.sub(r"^(?:\d+\s*[-.)]\s*|[-*•]\s*)", "", line).strip()
        if line:
            lines.append(line)
    return format_html_join("<br>", "{}- {}", ((index, line) for index, line in enumerate(lines, start=1)))


@register.simple_tag(takes_context=True)
def can(context, module, action="view"):
    request = context.get("request")
    return bool(request and has_module_permission(request.user, module, action))


@register.simple_tag(takes_context=True)
def can_see_project_list_menu(context):
    request = context.get("request")
    if not request or not request.user.is_authenticated:
        return False
    role = role_for(request.user)
    return bool(is_admin(request.user) or (role and role.slug in MULTI_PROJECT_ROLE_SLUGS))


@register.simple_tag(takes_context=True)
def can_view_enabled_attendance(context):
    request = context.get("request")
    return bool(
        request
        and has_module_permission(request.user, "site_attendance", "view")
        and accessible_projects(request.user).filter(attendance_enabled=True).exists()
    )


@register.simple_tag(takes_context=True)
def is_app_admin(context):
    request = context.get("request")
    return bool(request and is_admin(request.user))


@register.simple_tag(takes_context=True)
def can_see_ra_bills(context):
    request = context.get("request")
    return bool(request and can_access_ra_bills(request.user))


@register.simple_tag(takes_context=True)
def can_view_audit_history(context):
    request = context.get("request")
    return bool(request and user_can_view_audit_history(request.user))


@register.simple_tag(takes_context=True)
def can_access_monthly_reviews(context):
    request = context.get("request")
    return bool(request and user_can_access_monthly_reviews(request.user))


@register.simple_tag(takes_context=True)
def can_download_project_data(context, project=None):
    request = context.get("request")
    return bool(request and user_can_download_project_data(request.user, project))

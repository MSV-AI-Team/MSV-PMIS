"""Shared request error handling for the business workspace."""
import logging
from functools import wraps

from django.core.exceptions import PermissionDenied, SuspiciousOperation
from django.db import transaction
from django.http import FileResponse, Http404, HttpResponse
from django.template.loader import get_template


logger = logging.getLogger("business")


def atomic_for_write_methods(view_func):
    """Keep each write request's database changes and audit rows together."""

    @wraps(view_func)
    def wrapped(request, *args, **kwargs):
        if request.method in {"POST", "PUT", "PATCH", "DELETE"}:
            with transaction.atomic():
                return view_func(request, *args, **kwargs)
        return view_func(request, *args, **kwargs)

    return wrapped


def private_file_response(file_field, *, resource_name, filename=None,
                          content_type="application/octet-stream", as_attachment=False,
                          allow_same_origin_frame=False):
    """Open a permission-checked private upload, treating a missing file as 404."""
    if not file_field:
        raise Http404(f"{resource_name} not found.")

    try:
        file_handle = file_field.open("rb")
    except FileNotFoundError as exc:
        logger.exception(
            "Stored file is missing for %s (storage name: %s)",
            resource_name,
            getattr(file_field, "name", ""),
        )
        raise Http404(f"{resource_name} is unavailable.") from exc

    response_options = {"content_type": content_type}
    if as_attachment:
        response_options["as_attachment"] = True
        if filename:
            response_options["filename"] = filename
    elif filename:
        response_options["filename"] = filename

    response = FileResponse(file_handle, **response_options)
    if allow_same_origin_frame:
        response["X-Frame-Options"] = "SAMEORIGIN"
    return response


def _render_error(request, status, title, message):
    # Do not invoke project context processors here: they may query the same
    # database that caused the original server error.
    template = get_template("errors/error.html")
    return HttpResponse(
        template.render({"status_code": status, "title": title, "message": message}),
        status=status,
    )


def bad_request(request, exception=None):
    return _render_error(
        request,
        400,
        "Request could not be processed",
        "Check the information you submitted and try again.",
    )


def permission_denied(request, exception=None):
    return _render_error(
        request,
        403,
        "Access denied",
        "You do not have permission to view or change this page.",
    )


def page_not_found(request, exception=None):
    return _render_error(
        request,
        404,
        "Page not found",
        "The page or file may have been moved or is no longer available.",
    )


def server_error(request):
    return _render_error(
        request,
        500,
        "Something went wrong",
        "The request could not be completed. Please try again, and contact your administrator if the problem continues.",
    )


def csrf_failure(request, reason=""):
    return _render_error(
        request,
        403,
        "Request could not be verified",
        "Refresh the page and submit the form again.",
    )


class RequestExceptionMiddleware:
    """Log unhandled view exceptions and keep technical details out of responses."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)

    def process_exception(self, request, exception):
        if isinstance(exception, Http404):
            return page_not_found(request, exception)
        if isinstance(exception, PermissionDenied):
            return permission_denied(request, exception)
        if isinstance(exception, SuspiciousOperation):
            logger.warning(
                "Rejected malformed request: %s %s (%s)",
                request.method,
                request.path,
                exception.__class__.__name__,
            )
            return bad_request(request, exception)

        logger.error(
            "Unhandled request exception: %s %s",
            request.method,
            request.path,
            exc_info=(type(exception), exception, exception.__traceback__),
        )
        return server_error(request)

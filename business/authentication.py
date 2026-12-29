from datetime import timedelta

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.forms import AuthenticationForm
from django.contrib.auth.views import LoginView
from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from .models import LoginThrottle


MAX_FAILED_LOGINS = 8
LOGIN_WINDOW = timedelta(minutes=15)
LOGIN_LOCK = timedelta(minutes=15)


class RateLimitedAuthenticationMixin:
    """Apply a temporary IP-based lock without revealing account validity."""

    def _client_ip(self):
        return (self.request.META.get("REMOTE_ADDR") or "0.0.0.0")[:45]

    def _record_failure(self, ip_address, now):
        with transaction.atomic():
            attempt, _ = LoginThrottle.objects.select_for_update().get_or_create(
                ip_address=ip_address,
                defaults={"window_started_at": now},
            )
            if now - attempt.window_started_at >= LOGIN_WINDOW:
                attempt.failed_attempts = 0
                attempt.window_started_at = now
                attempt.locked_until = None
            attempt.failed_attempts += 1
            if attempt.failed_attempts >= MAX_FAILED_LOGINS:
                attempt.locked_until = now + LOGIN_LOCK
            attempt.save(update_fields=["failed_attempts", "window_started_at", "locked_until"])

    def clean(self):
        ip_address = self._client_ip()
        now = timezone.now()
        attempt = LoginThrottle.objects.filter(ip_address=ip_address).first()
        if attempt and attempt.locked_until and attempt.locked_until > now:
            raise self.get_invalid_login_error()

        try:
            cleaned_data = super().clean()
        except ValidationError:
            self._record_failure(ip_address, now)
            raise
        LoginThrottle.objects.filter(ip_address=ip_address).delete()
        return cleaned_data


class RateLimitedAuthenticationForm(RateLimitedAuthenticationMixin, AuthenticationForm):
    def clean_username(self):
        username = (self.cleaned_data.get("username") or "").strip()
        if "@" not in username:
            return username
        user_model = get_user_model()
        if user_model._default_manager.filter(username=username).exists():
            return username
        matches = list(user_model._default_manager.filter(email__iexact=username).only("username")[:2])
        if len(matches) == 1:
            return matches[0].get_username()
        return username


class WorkspaceLoginView(LoginView):
    """Use the app's login screen and honor its remember-me choice."""

    def form_valid(self, form):
        response = super().form_valid(form)
        if self.request.POST.get("remember_me") == "on":
            self.request.session.set_expiry(settings.SESSION_COOKIE_AGE)
        else:
            self.request.session.set_expiry(0)
        return response

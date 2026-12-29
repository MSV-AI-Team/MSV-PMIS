import logging
from urllib.parse import urljoin

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.mail import send_mail
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from business.models import Notification
from business.notification_services import sync_overdue_dpr_reminders


logger = logging.getLogger("business")


class Command(BaseCommand):
    help = "Refresh reminder notifications and email unsent high-priority reminders."

    def add_arguments(self, parser):
        parser.add_argument("--sync-only", action="store_true", help="Create/update in-app reminders without emailing.")

    def handle(self, *args, **options):
        user_model = get_user_model()
        try:
            for user in user_model.objects.filter(is_active=True).iterator():
                sync_overdue_dpr_reminders(user)
        except Exception as exc:
            logger.exception("Scheduled reminder refresh failed.")
            raise CommandError("Reminder refresh failed; see business-app.log for details.") from exc

        if options["sync_only"]:
            logger.info("Scheduled reminder refresh completed without email delivery.")
            self.stdout.write(self.style.SUCCESS("Reminder notifications refreshed."))
            return

        backend = settings.EMAIL_BACKEND
        email_configured = (
            backend.endswith("console.EmailBackend")
            or backend.endswith("locmem.EmailBackend")
            or bool(settings.EMAIL_HOST)
        )
        if not email_configured:
            logger.info("Reminder refresh completed; email delivery is not configured.")
            self.stdout.write("In-app reminders refreshed; configure EMAIL_HOST to enable email delivery.")
            return

        sent = 0
        failed = 0
        notifications = Notification.objects.filter(
            priority="high",
            emailed_at__isnull=True,
            read_at__isnull=True,
            dismissed_at__isnull=True,
            recipient__is_active=True,
        ).exclude(recipient__email="").select_related("recipient").order_by("created_at")
        for notification in notifications.iterator():
            subject = f"{settings.EMAIL_SUBJECT_PREFIX if hasattr(settings, 'EMAIL_SUBJECT_PREFIX') else ''}{notification.title}"
            body = notification.message
            if notification.url:
                link = urljoin(f"{settings.BUSINESS_APP_URL}/", notification.url.lstrip("/")) if settings.BUSINESS_APP_URL else notification.url
                body = f"{body}\n\nOpen the workspace: {link}"
            try:
                delivered = send_mail(
                    subject,
                    body,
                    settings.DEFAULT_FROM_EMAIL,
                    [notification.recipient.email],
                    fail_silently=False,
                )
                if not delivered:
                    failed += 1
                    continue
            except Exception:
                failed += 1
                logger.exception("Could not email reminder notification id=%s", notification.pk)
                continue
            with transaction.atomic():
                Notification.objects.filter(pk=notification.pk, emailed_at__isnull=True).update(
                    emailed_at=timezone.now(),
                )
            sent += 1

        self.stdout.write(self.style.SUCCESS(f"Reminder notifications refreshed; emails sent: {sent}, failed: {failed}."))
        logger.info("Scheduled reminder refresh completed; emails sent=%s failed=%s.", sent, failed)

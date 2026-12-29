import logging
from importlib import import_module

from django.conf import settings
from django.contrib.auth import SESSION_KEY, get_user_model
from django.db import transaction
from django.db.models.signals import post_delete, post_save, pre_save
from django.dispatch import receiver
from django.utils import timezone

from .models import Document


logger = logging.getLogger("business")


def _delete_stored_file(storage, name):
    try:
        storage.delete(name)
    except Exception:
        logger.exception("Could not delete stored document file %s", name)


@receiver(post_delete, sender=Document, dispatch_uid="business.delete_document_file")
def delete_document_file(sender, instance, using, **kwargs):
    if not instance.file:
        return

    storage = instance.file.storage
    name = instance.file.name
    transaction.on_commit(
        lambda: _delete_stored_file(storage, name),
        using=using,
    )


def _invalidate_user_sessions(user_id, using):
    try:
        session_store_class = import_module(settings.SESSION_ENGINE).SessionStore
        session_model = getattr(session_store_class, "model", None)
    except (ImportError, AttributeError):
        logger.exception("Could not load the configured session backend to invalidate user sessions")
        return

    # Database-backed session stores can locate and remove sessions by user ID.
    # Cache-only and signed-cookie stores do not expose sessions for enumeration.
    if session_model is None:
        logger.warning("Cannot enumerate sessions for user %s with the configured session backend", user_id)
        return

    session_keys = []
    sessions = session_model.objects.using(using).filter(
        expire_date__gt=timezone.now(),
    ).only("session_key", "session_data")
    for session in sessions.iterator(chunk_size=500):
        try:
            decoded = session_store_class(session.session_key).decode(session.session_data)
        except Exception:
            logger.exception("Could not decode session %s while invalidating user sessions", session.session_key)
            continue
        if str(decoded.get(SESSION_KEY, "")) == str(user_id):
            session_keys.append(session.session_key)

    for session_key in session_keys:
        try:
            session_store_class(session_key).delete()
        except Exception:
            logger.exception("Could not delete session %s for user %s", session_key, user_id)


@receiver(pre_save, sender=get_user_model(), dispatch_uid="business.capture_user_auth_state")
def capture_user_auth_state(sender, instance, using, raw=False, **kwargs):
    if raw:
        return
    if not instance.pk:
        instance._auth_state_before_save = None
        return
    instance._auth_state_before_save = sender.objects.using(using).filter(pk=instance.pk).values(
        "password", "is_active",
    ).first()


@receiver(post_save, sender=get_user_model(), dispatch_uid="business.invalidate_changed_user_sessions")
def invalidate_changed_user_sessions(sender, instance, created, using, raw=False, **kwargs):
    previous = getattr(instance, "_auth_state_before_save", None)
    instance._auth_state_before_save = None
    if raw or created or not previous:
        return
    password_changed = previous["password"] != instance.password
    user_deactivated = previous["is_active"] and not instance.is_active
    if password_changed or user_deactivated:
        user_id = instance.pk
        transaction.on_commit(
            lambda: _invalidate_user_sessions(user_id, using),
            using=using,
        )


@receiver(post_delete, sender=get_user_model(), dispatch_uid="business.invalidate_deleted_user_sessions")
def invalidate_deleted_user_sessions(sender, instance, using, **kwargs):
    user_id = instance.pk
    transaction.on_commit(
        lambda: _invalidate_user_sessions(user_id, using),
        using=using,
    )

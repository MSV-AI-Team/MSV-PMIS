import hashlib
import secrets
from datetime import timedelta
from functools import wraps

from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from .authentication import RateLimitedAuthenticationForm
from .error_handling import atomic_for_write_methods
from .forms import AdminDirectMessageForm, PasswordHelpRequestForm, SupportMessageForm
from .models import AuditLog, Notification, SupportConversation, SupportMessage
from .permissions import is_admin


User = get_user_model()


def admin_required(view_func):
    @wraps(view_func)
    @login_required
    def wrapped(request, *args, **kwargs):
        if not is_admin(request.user):
            raise PermissionDenied
        return view_func(request, *args, **kwargs)
    return wrapped


def _token_hash(token):
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _find_account(identifier):
    account = User.objects.filter(username=identifier).first()
    if account:
        return account
    if "@" not in identifier:
        return None
    matches = list(User.objects.filter(email__iexact=identifier).only("pk")[:2])
    return matches[0] if len(matches) == 1 else None


def _active_admins():
    return User.objects.filter(is_active=True).filter(
        Q(is_superuser=True) | Q(business_profile__role__slug="admin"),
    ).distinct()


def _audit_message(request, conversation, action, details=""):
    AuditLog.objects.create(
        actor=request.user if request.user.is_authenticated else None,
        action=action[:80],
        object_type="SupportConversation",
        object_id=str(conversation.pk),
        details=(details or conversation.subject)[:500],
        ip_address=request.META.get("REMOTE_ADDR") or None,
    )


def _notify_admins(conversation, message):
    destination = reverse("admin_message_detail", args=[conversation.pk])
    notification_title = "Password change help requested" if conversation.kind == "password_help" else "New direct message"
    for admin_user in _active_admins():
        Notification.objects.create(
            recipient=admin_user,
            title=notification_title,
            message=f"{conversation.user_identifier}: {message[:350]}",
            url=destination,
        )


def _notify_user(conversation, message):
    if not conversation.user_id:
        return
    Notification.objects.create(
        recipient=conversation.user,
        title="New message from Admin",
        message=f"{conversation.subject}: {message[:350]}",
        url=reverse("user_message_thread", args=[conversation.pk]),
    )


def _render_login_help_error(request, help_form):
    return render(request, "registration/login.html", {
        "form": RateLimitedAuthenticationForm(request=request),
        "password_help_form": help_form,
        "show_password_help": True,
        "next": request.POST.get("next", ""),
    })


@require_POST
@atomic_for_write_methods
def password_help_request(request):
    form = PasswordHelpRequestForm(request.POST)
    if not form.is_valid():
        return _render_login_help_error(request, form)

    identifier = form.cleaned_data["identifier"].strip()
    remote_ip = request.META.get("REMOTE_ADDR") or None
    if remote_ip and SupportConversation.objects.filter(
        kind="password_help",
        request_ip=remote_ip,
        created_at__gte=timezone.now() - timedelta(hours=1),
    ).count() >= 5:
        form.add_error(None, "Too many help requests were sent from this connection. Please try again later.")
        return _render_login_help_error(request, form)

    token = secrets.token_urlsafe(32)
    account = _find_account(identifier)
    with transaction.atomic():
        conversation = SupportConversation.objects.create(
            user=account,
            user_identifier=identifier,
            kind="password_help",
            subject="Password change assistance",
            access_token_hash=_token_hash(token),
            request_ip=remote_ip,
        )
        initial_message = form.cleaned_data["message"].strip()
        SupportMessage.objects.create(
            conversation=conversation,
            sender=account,
            sender_side="user",
            body=initial_message,
        )
        _notify_admins(conversation, initial_message)
        _audit_message(request, conversation, "password_help.requested", initial_message)
    return redirect("password_help_token", token=token)


def _conversation_from_token(request, token):
    conversation = get_object_or_404(
        SupportConversation.objects.prefetch_related("messages__sender").select_related("user"),
        access_token_hash=_token_hash(token),
        kind="password_help",
    )
    if (
        request.user.is_authenticated
        and not is_admin(request.user)
        and conversation.user_id
        and conversation.user_id != request.user.pk
    ):
        raise PermissionDenied
    return conversation


def _save_user_reply(request, conversation, body):
    sender = conversation.user if conversation.user_id else None
    SupportMessage.objects.create(
        conversation=conversation,
        sender=sender,
        sender_side="user",
        body=body,
    )
    conversation.status = "open"
    conversation.save(update_fields=("status", "updated_at"))
    _notify_admins(conversation, body)
    _audit_message(request, conversation, "message.user_replied", body)


def _render_password_help_thread(request, conversation, token, form):
    return render(request, "registration/password_help_thread.html", {
        "conversation": conversation,
        "thread_messages": conversation.messages.select_related("sender").all(),
        "form": form,
        "token": token,
    })


@atomic_for_write_methods
def password_help_token(request, token):
    conversation = _conversation_from_token(request, token)
    form = SupportMessageForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        _save_user_reply(request, conversation, form.cleaned_data["message"])
        messages.success(request, "Your reply was sent to Admin.")
        return redirect("password_help_token", token=token)
    return _render_password_help_thread(request, conversation, token, form)


@login_required
def user_messages(request):
    conversations = SupportConversation.objects.filter(user=request.user).order_by("-updated_at", "-pk")
    return render(request, "business/message_inbox.html", {"conversations": conversations, "is_admin_inbox": False})


@login_required
def user_message_thread(request, conversation_id):
    conversation = get_object_or_404(
        SupportConversation.objects.prefetch_related("messages__sender"),
        pk=conversation_id,
        user=request.user,
    )
    return render(request, "business/message_thread.html", {
        "conversation": conversation,
        "thread_messages": conversation.messages.select_related("sender").all(),
        "form": SupportMessageForm(),
        "is_admin_inbox": False,
    })


@login_required
@require_POST
@atomic_for_write_methods
def user_message_reply(request, conversation_id):
    conversation = get_object_or_404(SupportConversation, pk=conversation_id, user=request.user)
    form = SupportMessageForm(request.POST)
    if form.is_valid():
        _save_user_reply(request, conversation, form.cleaned_data["message"])
        messages.success(request, "Your reply was sent to Admin.")
    else:
        messages.error(request, "Enter a message before replying.")
    return redirect("user_message_thread", conversation_id=conversation.pk)


@admin_required
def admin_message_list(request):
    conversations = SupportConversation.objects.select_related("user").order_by("-updated_at", "-pk")
    query = request.GET.get("q", "").strip()[:120]
    status = request.GET.get("status", "").strip()
    kind = request.GET.get("kind", "").strip()
    if query:
        conversations = conversations.filter(
            Q(subject__icontains=query)
            | Q(user_identifier__icontains=query)
            | Q(user__first_name__icontains=query)
            | Q(user__last_name__icontains=query)
        )
    if status in dict(SupportConversation.STATUSES):
        conversations = conversations.filter(status=status)
    if kind in dict(SupportConversation.KINDS):
        conversations = conversations.filter(kind=kind)
    return render(request, "business/message_inbox.html", {
        "conversations": conversations,
        "is_admin_inbox": True,
        "query": query,
        "selected_status": status,
        "selected_kind": kind,
        "conversation_kinds": SupportConversation.KINDS,
    })


@admin_required
def admin_message_new(request):
    form = AdminDirectMessageForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        target = form.cleaned_data["user"]
        token = secrets.token_urlsafe(32)
        with transaction.atomic():
            conversation = SupportConversation.objects.create(
                user=target,
                user_identifier=target.get_username(),
                kind="direct",
                subject=form.cleaned_data["subject"].strip(),
                access_token_hash=_token_hash(token),
            )
            body = form.cleaned_data["message"].strip()
            SupportMessage.objects.create(
                conversation=conversation,
                sender=request.user,
                sender_side="admin",
                body=body,
            )
            _notify_user(conversation, body)
            _audit_message(request, conversation, "message.admin_started", body)
        messages.success(request, f"Your message was sent to {target.get_full_name() or target.username}.")
        return redirect("admin_message_detail", conversation_id=conversation.pk)
    return render(request, "business/message_direct_new.html", {"form": form})


@admin_required
def admin_message_detail(request, conversation_id):
    conversation = get_object_or_404(
        SupportConversation.objects.select_related("user").prefetch_related("messages__sender"),
        pk=conversation_id,
    )
    action = request.POST.get("action") if request.method == "POST" else ""
    form = SupportMessageForm(request.POST if action == "reply" else None)
    if request.method == "POST" and action == "close":
        conversation.status = "closed"
        conversation.save(update_fields=("status", "updated_at"))
        _audit_message(request, conversation, "message.closed")
        messages.success(request, "Conversation marked closed.")
        return redirect("admin_message_detail", conversation_id=conversation.pk)
    if request.method == "POST" and action == "reply" and form.is_valid():
        body = form.cleaned_data["message"]
        with transaction.atomic():
            SupportMessage.objects.create(
                conversation=conversation,
                sender=request.user,
                sender_side="admin",
                body=body,
            )
            conversation.status = "open"
            conversation.save(update_fields=("status", "updated_at"))
            _notify_user(conversation, body)
            _audit_message(request, conversation, "message.admin_replied", body)
        messages.success(request, "Your reply was sent to the user.")
        return redirect("admin_message_detail", conversation_id=conversation.pk)
    return render(request, "business/message_thread.html", {
        "conversation": conversation,
        "thread_messages": conversation.messages.select_related("sender").all(),
        "form": form,
        "is_admin_inbox": True,
    })

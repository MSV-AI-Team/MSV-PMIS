import io
import json
import shutil
import sqlite3
import uuid
import zipfile
from datetime import date
from pathlib import Path
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core import mail
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from business.models import (
    AuditLog,
    Document,
    FinancialRecord,
    Inspection,
    LoginThrottle,
    ModulePermission,
    Notification,
    Project,
    ProjectMembership,
    Role,
    UserProfile,
)


class UpgradeTestCase(TestCase):
    def role(self, slug, permissions):
        role, _ = Role.objects.get_or_create(
            slug=slug,
            defaults={"name": slug.replace("-", " ").title()},
        )
        rows = []
        for module, action in permissions:
            permission, _ = ModulePermission.objects.get_or_create(module=module, action=action)
            rows.append(permission)
        role.permissions.set(rows)
        return role

    def user(self, username, role, email=""):
        user = get_user_model().objects.create_user(
            username=username,
            password="long-test-password",
            email=email,
        )
        UserProfile.objects.create(user=user, role=role)
        return user

    def project(self, code):
        return Project.objects.create(code=code, name=f"{code} project", status="active")

    def member(self, project, user):
        ProjectMembership.objects.create(project=project, user=user, active=True)


class FinanceWorkflowTests(UpgradeTestCase):
    def test_financial_record_submission_approval_and_paid_transition(self):
        owner_role = self.role("finance-owner", {
            ("projects", "view"), ("finance", "view"), ("finance", "create"),
            ("finance", "edit"), ("finance", "approve"),
        })
        reviewer_role = self.role("finance-reviewer", {
            ("projects", "view"), ("finance", "view"), ("finance", "approve"),
        })
        owner = self.user("finance-owner", owner_role)
        reviewer = self.user("finance-reviewer", reviewer_role)
        project = self.project("FIN-1")
        self.member(project, owner)
        self.member(project, reviewer)

        self.client.force_login(owner)
        response = self.client.post(reverse("finance_create"), {
            "project": project.pk,
            "record_type": "invoice",
            "reference": "INV-001",
            "counterparty": "North Supply",
            "amount": "12500.00",
            "record_date": date.today().isoformat(),
            "due_date": "",
            "description": "Materials for foundation",
        })
        self.assertEqual(response.status_code, 302)
        record = FinancialRecord.objects.get(reference="INV-001")
        self.client.post(reverse("finance_transition", args=[record.pk]), {"transition": "submit"})
        record.refresh_from_db()
        self.assertEqual(record.status, "submitted")

        response = self.client.post(
            reverse("finance_transition", args=[record.pk]),
            {"transition": "approve", "comment": "Invoice checked."},
        )
        self.assertEqual(response.status_code, 403)
        record.refresh_from_db()
        self.assertEqual(record.status, "submitted")

        self.client.force_login(reviewer)
        response = self.client.post(
            reverse("finance_transition", args=[record.pk]),
            {"transition": "approve", "comment": "Invoice checked."},
        )
        self.assertEqual(response.status_code, 302)
        record.refresh_from_db()
        self.assertEqual(record.status, "approved")
        self.assertEqual(record.reviewed_by, reviewer)
        self.client.post(reverse("finance_transition", args=[record.pk]), {"transition": "pay"})
        record.refresh_from_db()
        self.assertEqual(record.status, "paid")
        self.assertEqual(record.paid_by, reviewer)
        self.assertTrue(AuditLog.objects.filter(project=project, action="finance.paid").exists())

    def test_finance_register_is_limited_to_project_memberships(self):
        role = self.role("finance-reader", {("projects", "view"), ("finance", "view")})
        user = self.user("finance-reader", role)
        visible = self.project("VISIBLE-F")
        hidden = self.project("HIDDEN-F")
        self.member(visible, user)
        FinancialRecord.objects.create(project=visible, record_type="expense", amount="10.00")
        FinancialRecord.objects.create(project=hidden, record_type="expense", amount="999.00")

        self.client.force_login(user)
        response = self.client.get(reverse("finance_list"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "VISIBLE-F")
        self.assertNotContains(response, "HIDDEN-F")
        self.assertNotContains(response, "999.00")


class ResubmissionTests(UpgradeTestCase):
    def test_returned_inspection_can_be_resubmitted_and_reopens_review(self):
        role = self.role("inspection-resubmitter", {
            ("projects", "view"), ("inspections", "view"), ("inspections", "edit"),
        })
        user = self.user("inspection-resubmitter", role)
        project = self.project("RE-1")
        self.member(project, user)
        inspection = Inspection.objects.create(
            project=project,
            title="Returned foundation inspection",
            inspector=user,
            status="complete",
            review_status="returned",
            review_comment="Attach the updated photo.",
        )

        self.client.force_login(user)
        response = self.client.post(reverse("inspection_resubmit", args=[inspection.pk]))
        self.assertEqual(response.status_code, 302)
        inspection.refresh_from_db()
        self.assertEqual(inspection.review_status, "pending")
        self.assertEqual(inspection.status, "complete")
        self.assertEqual(inspection.review_comment, "")
        self.assertTrue(AuditLog.objects.filter(project=project, action="inspection.resubmitted").exists())


class SecurityAndAuditTests(UpgradeTestCase):
    def test_document_library_filters_by_project_type_status_uploader_and_upload_range(self):
        role = self.role("document-filter-user", {
            ("projects", "view"), ("documents", "view"),
        })
        user = self.user("document-filter-user", role)
        other_user = self.user("other-document-owner", role)
        visible = self.project("DOC-FILTER")
        hidden = self.project("DOC-HIDDEN-FILTER")
        self.member(visible, user)
        self.member(hidden, other_user)
        Document.objects.create(
            project=visible,
            owner=user,
            title="Foundation progress report",
            file="business/foundation.pdf",
            original_name="foundation.pdf",
            document_type="dpr",
            review_status="approved",
        )
        Document.objects.create(
            project=visible,
            owner=user,
            title="Foundation pending report",
            file="business/pending-foundation.pdf",
            original_name="pending-foundation.pdf",
            document_type="dpr",
            review_status="pending",
        )
        Document.objects.create(
            project=hidden,
            owner=other_user,
            title="Foundation hidden report",
            file="business/hidden-foundation.pdf",
            original_name="hidden-foundation.pdf",
            document_type="dpr",
            review_status="approved",
        )

        self.client.force_login(user)
        response = self.client.get(reverse("document_list"), {
            "q": "foundation",
            "project": visible.pk,
            "type": "dpr",
            "review_status": "approved",
            "uploader": user.pk,
            "date_from": timezone.localdate().isoformat(),
            "date_to": timezone.localdate().isoformat(),
        })
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Foundation progress report")
        self.assertNotContains(response, "Foundation pending report")
        self.assertNotContains(response, "Foundation hidden report")

    def test_login_is_temporarily_locked_after_eight_failed_attempts(self):
        user_model = get_user_model()
        user_model.objects.create_user("login-user", password="correct-long-password")
        for _ in range(8):
            self.client.post(reverse("login"), {"username": "login-user", "password": "wrong-password"})
        self.assertEqual(LoginThrottle.objects.get(ip_address="127.0.0.1").failed_attempts, 8)

        response = self.client.post(reverse("login"), {
            "username": "login-user",
            "password": "correct-long-password",
        })
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_private_document_download_requires_project_membership(self):
        role = self.role("private-doc-reader", {("projects", "view"), ("documents", "view")})
        user = self.user("private-reader", role)
        owner = self.user("private-owner", role)
        visible = self.project("DOC-VISIBLE")
        hidden = self.project("DOC-HIDDEN")
        self.member(visible, user)
        self.member(hidden, owner)
        hidden_document = Document.objects.create(
            project=hidden, owner=owner, title="Private invoice",
            file="business/private.pdf", original_name="private.pdf",
        )
        visible_document = Document.objects.create(
            project=visible, owner=user, title="Visible report",
            file="business/visible.pdf", original_name="visible.pdf",
        )

        self.client.force_login(user)
        denied = self.client.get(reverse("document_download", args=[hidden_document.pk]))
        self.assertEqual(denied.status_code, 404)

        storage = Document._meta.get_field("file").storage
        with patch.object(storage, "open", return_value=io.BytesIO(b"private file bytes")):
            allowed = self.client.get(reverse("document_download", args=[visible_document.pk]))
            self.assertEqual(allowed.status_code, 200)
            self.assertIn(b"private file bytes", b"".join(allowed.streaming_content))

    def test_audit_search_only_shows_accessible_projects(self):
        role = self.role("audit-reader", {("projects", "view"), ("reports", "view")})
        user = self.user("audit-reader", role)
        visible = self.project("AUDIT-VISIBLE")
        hidden = self.project("AUDIT-HIDDEN")
        self.member(visible, user)
        AuditLog.objects.create(actor=user, project=visible, action="finance.approved", object_type="FinancialRecord", object_id="1", details="Visible activity")
        AuditLog.objects.create(actor=user, project=hidden, action="finance.approved", object_type="FinancialRecord", object_id="2", details="Hidden activity")

        self.client.force_login(user)
        response = self.client.get(reverse("audit_history"), {"q": "activity"})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "AUDIT-VISIBLE")
        self.assertNotContains(response, "AUDIT-HIDDEN")


class AutomatedOperationsTests(UpgradeTestCase):
    @override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
    def test_scheduled_reminder_command_emails_high_priority_notification_once(self):
        role = self.role("reminder-recipient", set())
        recipient = self.user("reminder-recipient", role, "worker@example.com")
        Notification.objects.create(
            recipient=recipient,
            title="Manual high priority reminder",
            message="A project task is overdue.",
            url="/finance/",
            priority="high",
        )

        call_command("send_business_reminders", stdout=io.StringIO())
        notification = Notification.objects.get(recipient=recipient)
        self.assertIsNotNone(notification.emailed_at)
        self.assertEqual(len(mail.outbox), 1)
        call_command("send_business_reminders", stdout=io.StringIO())
        self.assertEqual(len(mail.outbox), 1)

    def test_backup_command_writes_sqlite_media_archive_and_manifest(self):
        temporary_path = Path.cwd() / "tmp" / f"backup-test-{uuid.uuid4().hex}"
        temporary_path.mkdir(parents=True)
        try:
            media_root = temporary_path / "media"
            media_root.mkdir()
            (media_root / "sample.txt").write_text("private upload", encoding="utf-8")
            destination = temporary_path / "backups"
            with override_settings(MEDIA_ROOT=media_root):
                call_command("backup_workspace", destination=str(destination), stdout=io.StringIO())

            manifest_path = next(destination.glob("business-backup-*.json"))
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            database_path = destination / manifest["database_file"]
            database = sqlite3.connect(database_path)
            try:
                self.assertEqual(database.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            finally:
                database.close()
            archive_path = destination / manifest["media_archive"]
            with zipfile.ZipFile(archive_path) as archive:
                self.assertEqual(archive.read("sample.txt"), b"private upload")
        finally:
            workspace_temp_root = (Path.cwd() / "tmp").resolve()
            if temporary_path.parent.resolve() == workspace_temp_root and temporary_path.name.startswith("backup-test-"):
                shutil.rmtree(temporary_path)

    def test_project_report_has_valid_excel_and_pdf_exports(self):
        role = self.role("report-exporter", {
            ("projects", "view"), ("reports", "view"), ("reports", "export"),
        })
        user = self.user("report-exporter", role)
        project = self.project("EX-1")
        self.member(project, user)
        self.client.force_login(user)

        excel = self.client.get(reverse("report_xlsx"))
        self.assertEqual(excel.status_code, 200)
        with zipfile.ZipFile(io.BytesIO(excel.content)) as workbook:
            self.assertIn("xl/worksheets/sheet1.xml", workbook.namelist())
            self.assertIn("EX-1", workbook.read("xl/worksheets/sheet1.xml").decode("utf-8"))

        pdf = self.client.get(reverse("report_pdf"))
        self.assertEqual(pdf.status_code, 200)
        self.assertEqual(pdf["Content-Type"], "application/pdf")
        self.assertTrue(pdf.content.startswith(b"%PDF"))

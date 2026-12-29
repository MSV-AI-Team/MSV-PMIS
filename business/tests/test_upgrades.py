import csv
import io
from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import RequestFactory, TestCase
from django.urls import reverse
from django.utils import timezone
from PIL import Image

from business.error_handling import RequestExceptionMiddleware
from business.models import (
    AuditLog,
    Document,
    Inspection,
    ModulePermission,
    Notification,
    Project,
    ProjectAttendance,
    ProjectMembership,
    Role,
    Task,
    UserProfile,
)
from business.notification_services import sync_overdue_dpr_reminders


class BusinessTestCase(TestCase):
    def create_role(self, slug, permissions):
        role, _ = Role.objects.get_or_create(
            slug=slug,
            defaults={"name": slug.replace("-", " ").title()},
        )
        permission_rows = []
        for module, action in permissions:
            permission, _ = ModulePermission.objects.get_or_create(module=module, action=action)
            permission_rows.append(permission)
        role.permissions.set(permission_rows)
        return role

    def create_user(self, username, role):
        user = get_user_model().objects.create_user(username=username, password="a-long-test-password")
        UserProfile.objects.create(user=user, role=role)
        return user

    def create_project(self, code="P-1", name="Test Project"):
        return Project.objects.create(code=code, name=name, status="active")

    def add_member(self, project, user):
        return ProjectMembership.objects.create(project=project, user=user, active=True)

    @staticmethod
    def png_upload(name="proof.png"):
        image = Image.new("RGB", (1, 1), color="white")
        stream = io.BytesIO()
        image.save(stream, format="PNG")
        return SimpleUploadedFile(name, stream.getvalue(), content_type="image/png")


class AttendanceWorkflowTests(BusinessTestCase):
    def test_duplicate_check_in_is_reported_without_creating_a_second_row(self):
        role = self.create_role("site-engineer", {
            ("dashboard", "view"), ("projects", "view"),
            ("site_attendance", "view"), ("site_attendance", "create"),
        })
        user = self.create_user("engineer", role)
        project = self.create_project()
        self.add_member(project, user)
        self.client.force_login(user)

        photo_storage = ProjectAttendance._meta.get_field("photo").storage
        with patch.object(photo_storage, "save", side_effect=lambda name, content, max_length=None: name):
            response = self.client.post(reverse("project_attendance", args=[project.pk]), {
                "event_action": "check_in",
                "latitude": "19.076000",
                "longitude": "72.877700",
                "accuracy_m": "8.00",
                "photo": self.png_upload(),
            })
            self.assertEqual(response.status_code, 302)
            duplicate = self.client.post(reverse("project_attendance", args=[project.pk]), {
                "event_action": "check_in",
                "latitude": "19.076000",
                "longitude": "72.877700",
                "accuracy_m": "8.00",
                "photo": self.png_upload("duplicate.png"),
            }, follow=True)

        self.assertEqual(ProjectAttendance.objects.filter(project=project, employee=user).count(), 1)
        self.assertContains(duplicate, "already checked in")


class ReportingTests(BusinessTestCase):
    def test_report_filters_projects_and_exports_delivery_metrics(self):
        role = self.create_role("report-viewer", {
            ("dashboard", "view"), ("projects", "view"),
            ("reports", "view"), ("reports", "export"),
        })
        user = self.create_user("reporter", role)
        visible = self.create_project("VISIBLE", "Visible Works")
        visible.physical_completion_percent = 65
        visible.financial_completion_percent = 42
        visible.save()
        hidden = self.create_project("HIDDEN", "Hidden Works")
        self.add_member(visible, user)

        Task.objects.create(
            project=visible,
            title="Late task",
            status="in_progress",
            due_date=timezone.localdate() - timedelta(days=1),
        )
        Inspection.objects.create(project=visible, title="Pending inspection", inspector=user, review_status="pending")
        Document.objects.create(
            project=visible,
            owner=user,
            title="Pending drawing",
            file="business/pending.pdf",
            original_name="pending.pdf",
            review_status="pending",
        )
        self.client.force_login(user)

        page = self.client.get(reverse("reports"), {"status": "active", "q": "Visible"})
        self.assertEqual(page.status_code, 200)
        self.assertEqual(page.context["totals"]["projects"], 1)
        self.assertEqual(page.context["totals"]["overdue_tasks"], 1)
        self.assertEqual(page.context["totals"]["pending_documents"], 1)
        self.assertContains(page, visible.name)
        self.assertNotContains(page, hidden.name)

        response = self.client.get(reverse("report_csv"), {"status": "active", "q": "Visible"})
        rows = list(csv.reader(io.StringIO(response.content.decode("utf-8-sig"))))
        self.assertEqual(rows[0][0:4], ["Project code", "Project", "Client", "Status"])
        self.assertEqual(rows[1][0:2], ["VISIBLE", "Visible Works"])
        self.assertEqual(rows[1][9], "1")


class ReviewWorkflowTests(BusinessTestCase):
    def test_marking_task_done_submits_completion_for_approval(self):
        role = self.create_role("site-engineer", {
            ("dashboard", "view"), ("projects", "view"),
            ("tasks", "view"), ("tasks", "edit"),
        })
        user = self.create_user("task-finisher", role)
        project = self.create_project()
        self.add_member(project, user)
        task = Task.objects.create(project=project, title="Pour slab", status="in_progress", completion_percent=75)
        self.client.force_login(user)

        response = self.client.post(reverse("task_update", args=[project.pk, task.pk]), {
            "description": "Work completed",
            "status": "done",
            "completion_percent": "100",
        })

        task.refresh_from_db()
        self.assertEqual(response.status_code, 302)
        self.assertEqual(task.status, "done")
        self.assertEqual(task.completion_review_status, "pending")
        self.assertEqual(task.completion_submitted_by, user)
        self.assertIsNotNone(task.completion_submitted_at)

    def test_reviewer_can_return_inspection_with_note_and_audit_it(self):
        reviewer_role = self.create_role("reviewer", {
            ("dashboard", "view"), ("projects", "view"),
            ("inspections", "view"), ("inspections", "approve"),
        })
        engineer_role = self.create_role("engineer", {("dashboard", "view"), ("projects", "view"), ("inspections", "view")})
        reviewer = self.create_user("reviewer", reviewer_role)
        submitter = self.create_user("submitter", engineer_role)
        project = self.create_project()
        self.add_member(project, reviewer)
        self.add_member(project, submitter)
        inspection = Inspection.objects.create(
            project=project,
            title="Foundation check",
            inspector=submitter,
            review_status="pending",
        )
        self.client.force_login(reviewer)

        response = self.client.post(reverse("review_decision", args=["inspection", inspection.pk]), {
            "decision": "return",
            "comment": "Attach a clear photo of the reinforcement before resubmitting.",
        })

        inspection.refresh_from_db()
        self.assertEqual(response.status_code, 302)
        self.assertEqual(inspection.review_status, "returned")
        self.assertEqual(inspection.reviewed_by, reviewer)
        self.assertEqual(inspection.review_comment, "Attach a clear photo of the reinforcement before resubmitting.")
        self.assertTrue(AuditLog.objects.filter(action="inspection.returned", object_id=str(inspection.pk)).exists())
        self.assertTrue(Notification.objects.filter(recipient=submitter, title="Inspection returned for changes").exists())

    def test_submitter_cannot_review_own_document(self):
        role = self.create_role("document-reviewer", {
            ("dashboard", "view"), ("projects", "view"), ("documents", "view"), ("documents", "approve"),
        })
        user = self.create_user("self-reviewer", role)
        project = self.create_project()
        self.add_member(project, user)
        document = Document.objects.create(
            project=project,
            owner=user,
            title="Own upload",
            file="business/own.pdf",
            original_name="own.pdf",
            review_status="pending",
        )
        self.client.force_login(user)

        response = self.client.post(reverse("review_decision", args=["document", document.pk]), {"decision": "approve"})
        self.assertEqual(response.status_code, 403)
        document.refresh_from_db()
        self.assertEqual(document.review_status, "pending")


class ReminderTests(BusinessTestCase):
    def test_overdue_task_and_aged_review_notifications_are_deduplicated(self):
        engineer_role = self.create_role("site-engineer", {
            ("dashboard", "view"), ("projects", "view"), ("tasks", "view"),
        })
        reviewer_role = self.create_role("office-manager", {
            ("dashboard", "view"), ("projects", "view"), ("tasks", "approve"),
        })
        engineer = self.create_user("task-owner", engineer_role)
        reviewer = self.create_user("task-reviewer", reviewer_role)
        project = self.create_project()
        self.add_member(project, engineer)
        self.add_member(project, reviewer)
        now = timezone.now()

        Task.objects.create(
            project=project,
            title="Overdue site visit",
            assigned_to=engineer,
            due_date=timezone.localdate() - timedelta(days=5),
            status="in_progress",
        )
        Task.objects.create(
            project=project,
            title="Completion awaiting review",
            assigned_to=engineer,
            due_date=timezone.localdate() - timedelta(days=1),
            status="done",
            completion_review_status="pending",
            completion_submitted_by=engineer,
            completion_submitted_at=now - timedelta(days=3),
        )

        sync_overdue_dpr_reminders(engineer, current_time=now)
        sync_overdue_dpr_reminders(reviewer, current_time=now)
        sync_overdue_dpr_reminders(engineer, current_time=now)
        sync_overdue_dpr_reminders(reviewer, current_time=now)

        self.assertEqual(Notification.objects.filter(recipient=engineer, title="Overdue task").count(), 1)
        self.assertEqual(Notification.objects.filter(recipient=reviewer, title="Task overdue escalation").count(), 1)
        self.assertEqual(Notification.objects.filter(recipient=reviewer, title="Pending review: Task").count(), 1)


class ErrorResponseTests(TestCase):
    def test_unhandled_view_exception_is_logged_and_hidden_from_response(self):
        request = RequestFactory().get("/projects/3/attendance/")
        middleware = RequestExceptionMiddleware(lambda _request: None)
        exception = RuntimeError("database credentials and traceback details")

        with self.assertLogs("business", level="ERROR") as captured:
            response = middleware.process_exception(request, exception)

        self.assertEqual(response.status_code, 500)
        self.assertNotContains(response, "database credentials", status_code=500)
        self.assertIn("database credentials", "\n".join(captured.output))

    def test_service_worker_is_root_scoped_and_offline_page_loads(self):
        worker = self.client.get(reverse("service_worker"))
        offline = self.client.get(reverse("offline"))
        self.assertEqual(worker.status_code, 200)
        self.assertEqual(worker["Service-Worker-Allowed"], "/")
        self.assertEqual(offline.status_code, 200)
        self.assertContains(offline, "You’re offline")

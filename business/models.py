"""Core records for a modular business management platform."""
import uuid
from pathlib import Path

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.utils import timezone


MULTI_PROJECT_ROLE_SLUGS = {"admin", "sub-admin", "project-coordinator"}


def private_upload_path(instance, filename):
    suffix = Path(filename).suffix.lower()
    return f"business/{timezone.now():%Y/%m}/{uuid.uuid4().hex}{suffix}"


class CompanySettings(models.Model):
    name = models.CharField(max_length=160, default="MSV Inc")
    timezone_name = models.CharField(max_length=64, default="Asia/Kolkata")
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return self.name

    @classmethod
    def current(cls):
        record, _ = cls.objects.get_or_create(pk=1)
        return record


class ModulePermission(models.Model):
    MODULES = [
        ("dashboard", "Dashboard"), ("users", "Users and access"),
        ("crm", "CRM"), ("projects", "Projects"),
        ("tasks", "Tasks"), ("inspections", "Inspections"),
        ("documents", "Documents"), ("site_attendance", "Project attendance"),
        ("finance", "Finance"),
        ("reports", "Reports"), ("notifications", "Notifications"),
    ]
    ACTIONS = [
        ("view", "View"), ("create", "Create"), ("edit", "Edit"),
        ("delete", "Delete"), ("approve", "Approve"), ("export", "Export"),
    ]
    module = models.CharField(max_length=24, choices=MODULES)
    action = models.CharField(max_length=12, choices=ACTIONS)

    class Meta:
        ordering = ["module", "action"]
        constraints = [models.UniqueConstraint(fields=["module", "action"], name="unique_module_action_permission")]

    def __str__(self):
        return f"{self.get_module_display()}: {self.get_action_display()}"


class Role(models.Model):
    SCOPES = [("company", "Company"), ("project", "Assigned projects"), ("personal", "Personal and assigned projects")]
    name = models.CharField(max_length=80, unique=True)
    slug = models.SlugField(max_length=80, unique=True)
    scope = models.CharField(max_length=12, choices=SCOPES, default="personal")
    description = models.CharField(max_length=240, blank=True)
    permissions = models.ManyToManyField(ModulePermission, blank=True, related_name="roles")

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name


class UserProfile(models.Model):
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="business_profile")
    role = models.ForeignKey(Role, null=True, blank=True, on_delete=models.SET_NULL, related_name="profiles")
    phone = models.CharField(max_length=40, blank=True)

    def clean(self):
        if not self.user_id or not self.role_id:
            return
        if self.role.slug in MULTI_PROJECT_ROLE_SLUGS:
            return
        if self.pk:
            previous_role_id = type(self).objects.filter(pk=self.pk).values_list("role_id", flat=True).first()
            if previous_role_id != self.role_id and ProjectMembership.objects.filter(
                user_id=self.user_id,
                active=True,
            ).count() > 1:
                raise ValidationError({
                    "role": "This user has multiple active project assignments. Deactivate all but one before assigning a single-project role."
                })

    def __str__(self):
        return f"{self.user.get_full_name() or self.user.username} profile"


class Project(models.Model):
    STATUSES = [("planning", "Planning"), ("active", "Active"), ("on_hold", "On hold"), ("completed", "Completed")]
    code = models.CharField(max_length=32, unique=True)
    name = models.CharField(max_length=160)
    cost = models.DecimalField(
        "Project cost",
        max_digits=15,
        decimal_places=2,
        null=True,
        blank=True,
        validators=[MinValueValidator(0)],
    )
    total_length_km = models.DecimalField(
        "Total length (km)",
        max_digits=10,
        decimal_places=3,
        null=True,
        blank=True,
        validators=[MinValueValidator(0)],
    )
    physical_completion_percent = models.PositiveSmallIntegerField(
        "Physical completion (%)",
        default=0,
        validators=[MinValueValidator(0), MaxValueValidator(100)],
    )
    financial_completion_percent = models.PositiveSmallIntegerField(
        "Financial completion (%)",
        default=0,
        validators=[MinValueValidator(0), MaxValueValidator(100)],
    )
    client_name = models.CharField(max_length=160, blank=True)
    division = models.CharField("Division", max_length=120, blank=True)
    description = models.TextField(blank=True)
    scope_of_work = models.TextField("Project scope", blank=True)
    salient_issues = models.TextField("Salient issues", blank=True)
    layout_diagram = models.FileField(upload_to=private_upload_path, blank=True)
    attendance_enabled = models.BooleanField("Enable attendance module", default=False)
    status = models.CharField(max_length=16, choices=STATUSES, default="planning")
    start_date = models.DateField(null=True, blank=True)
    due_date = models.DateField(null=True, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="created_projects")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-updated_at", "name"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(physical_completion_percent__gte=0, physical_completion_percent__lte=100),
                name="project_physical_completion_0_100",
            ),
            models.CheckConstraint(
                condition=models.Q(financial_completion_percent__gte=0, financial_completion_percent__lte=100),
                name="project_financial_completion_0_100",
            ),
            models.CheckConstraint(
                condition=models.Q(cost__isnull=True) | models.Q(cost__gte=0),
                name="project_cost_nonnegative",
            ),
        ]

    def __str__(self):
        return f"{self.code} - {self.name}"

    @property
    def layout_diagram_preview_type(self):
        return file_preview_type(self.layout_diagram.name) if self.layout_diagram else ""


class ProjectOutstandingIssue(models.Model):
    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="outstanding_issues")
    text = models.TextField("Issue")
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="created_project_outstanding_issues",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-updated_at", "-pk"]

    def __str__(self):
        return f"Outstanding Issue on {self.project}: {self.text[:80]}"


class ProjectOutstandingSummaryItem(models.Model):
    TYPES = [
        ("billing", "Billing"),
        ("measurement", "Measurement"),
        ("deduction", "Deduction"),
        ("manpower_attendance", "Manpower / Attendance"),
        ("logistics", "Logistics"),
        ("other", "Others"),
    ]
    STATUSES = [("open", "Open"), ("closed", "Closed")]

    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="outstanding_summary_items")
    item_type = models.CharField(max_length=32, choices=TYPES)
    description = models.TextField()
    # Keep historical free-text periods so existing entries remain visible after
    # switching the form to explicit dates.
    legacy_period = models.CharField(max_length=120, blank=True)
    period_start = models.DateField(null=True, blank=True)
    period_end = models.DateField(null=True, blank=True)
    amount = models.DecimalField(max_digits=15, decimal_places=2, validators=[MinValueValidator(0)])
    status = models.CharField(max_length=8, choices=STATUSES, default="open")
    remarks = models.TextField(blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="created_outstanding_summary_items",
    )
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="updated_outstanding_summary_items",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["pk"]

    @property
    def period_display(self):
        if self.period_start and self.period_end:
            return f"{self.period_start:%d %b %Y} – {self.period_end:%d %b %Y}"
        if self.period_start:
            return f"From {self.period_start:%d %b %Y}"
        if self.period_end:
            return f"Until {self.period_end:%d %b %Y}"
        return self.legacy_period or "—"

    def __str__(self):
        return f"{self.get_item_type_display()} · {self.project.code} · {self.amount}"


class MonthlyProjectReview(models.Model):
    STATUSES = [
        ("assigned", "Assigned"),
        ("draft", "Draft"),
        ("submitted", "Submitted"),
    ]

    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="monthly_reviews")
    review_month = models.DateField(help_text="Stored as the first day of the month under review.")
    responses = models.JSONField(default=dict, blank=True)
    status = models.CharField(max_length=12, choices=STATUSES, default="draft")
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="created_monthly_project_reviews",
    )
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="updated_monthly_project_reviews",
    )
    assigned_to = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="assigned_monthly_project_reviews",
    )
    submitted_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-review_month", "project__name"]
        constraints = [
            models.UniqueConstraint(fields=["project", "review_month"], name="unique_project_monthly_review"),
        ]

    def __str__(self):
        return f"{self.project.code} monthly review for {self.review_month:%B %Y}"


class ProjectStretch(models.Model):
    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="stretches")
    name = models.CharField(max_length=120)
    length_km = models.DecimalField(
        "Length (km)",
        max_digits=10,
        decimal_places=3,
        null=True,
        blank=True,
        validators=[MinValueValidator(0)],
    )
    scope_of_work = models.TextField("Stretch scope", blank=True)
    physical_completion_percent = models.PositiveSmallIntegerField(
        "Physical completion (%)",
        default=0,
        validators=[MinValueValidator(0), MaxValueValidator(100)],
    )
    financial_completion_percent = models.PositiveSmallIntegerField(
        "Financial completion (%)",
        default=0,
        validators=[MinValueValidator(0), MaxValueValidator(100)],
    )
    salient_issues = models.TextField("Salient issues", blank=True)

    class Meta:
        ordering = ["name", "pk"]
        constraints = [
            models.UniqueConstraint(fields=["project", "name"], name="unique_project_stretch_name"),
            models.CheckConstraint(
                condition=models.Q(physical_completion_percent__gte=0, physical_completion_percent__lte=100),
                name="stretch_physical_completion_0_100",
            ),
            models.CheckConstraint(
                condition=models.Q(financial_completion_percent__gte=0, financial_completion_percent__lte=100),
                name="stretch_financial_completion_0_100",
            ),
        ]

    def __str__(self):
        return f"{self.project.code} - {self.name}"

    @property
    def has_length(self):
        return self.length_km is not None


class ProjectFeature(models.Model):
    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="salient_features")
    item = models.CharField("Item", max_length=240)
    details = models.TextField("Details")

    class Meta:
        ordering = ["pk"]

    def __str__(self):
        return f"{self.project.code}: {self.item}"


class ProjectMembership(models.Model):
    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="memberships")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="project_memberships")
    project_role = models.CharField("Designation", max_length=80)
    active = models.BooleanField(default=True)
    assigned_at = models.DateTimeField(auto_now_add=True)

    def clean(self):
        if self.user_id and not self.project_role.strip():
            raise ValidationError({"project_role": "A designation is required when assigning a user to a project."})
        if not self.user_id or not self.project_id or not self.active:
            return
        profile = UserProfile.objects.select_related("role", "user").filter(user_id=self.user_id).first()
        if profile and profile.user.is_superuser:
            return
        role_slug = profile.role.slug if profile and profile.role_id else ""
        if role_slug in MULTI_PROJECT_ROLE_SLUGS:
            return
        existing = type(self).objects.filter(user_id=self.user_id, active=True)
        if self.pk:
            existing = existing.exclude(pk=self.pk)
        if existing.exists():
            raise ValidationError({
                "user": "This role can be assigned to one active project only. Deactivate the user's other project assignment first."
            })

    class Meta:
        ordering = ["user__last_name", "user__username"]
        constraints = [models.UniqueConstraint(fields=["project", "user"], name="unique_project_member")]

    def __str__(self):
        return f"{self.user} on {self.project}"


class ExternalProjectPerson(models.Model):
    """On-site project personnel who do not have a PMS user account."""

    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="external_personnel")
    name = models.CharField(max_length=160)
    designation = models.CharField(max_length=120)
    organization = models.CharField("Contractor / organization", max_length=160, blank=True)
    mobile_number = models.CharField("Mobile number", max_length=40, blank=True)
    active = models.BooleanField(default=True)
    added_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="added_external_project_personnel",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["name", "pk"]
        verbose_name = "non-PMS project person"
        verbose_name_plural = "non-PMS project personnel"

    def __str__(self):
        return f"{self.name} · {self.designation} ({self.project.code})"


class MobilizationPositionRequirement(models.Model):
    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="mobilization_position_requirements")
    designation = models.CharField(max_length=120)
    number_of_persons = models.PositiveIntegerField(validators=[MinValueValidator(1), MaxValueValidator(10000)])
    requirement_date = models.DateField()
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="created_mobilization_requirements",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["requirement_date", "project__name", "designation", "pk"]
        indexes = [models.Index(fields=["project", "requirement_date"], name="mobil_req_proj_date")]

    def clean(self):
        super().clean()
        if self.designation:
            self.designation = self.designation.strip()

    def __str__(self):
        return f"{self.designation} · {self.number_of_persons} · {self.project.code}"


class ProjectRemark(models.Model):
    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="remarks")
    author = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="project_remarks",
    )
    text = models.TextField(max_length=2000)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-pk"]

    def __str__(self):
        return f"Remark on {self.project}: {self.text[:80]}"


PREVIEW_IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp"}
PREVIEW_VIDEO_EXTENSIONS = {".mp4", ".mov", ".m4v", ".webm", ".avi", ".mkv", ".3gp"}


def file_preview_type(filename):
    extension = Path(filename or "").suffix.lower()
    if extension in PREVIEW_IMAGE_EXTENSIONS:
        return "image"
    if extension == ".pdf":
        return "pdf"
    if extension in PREVIEW_VIDEO_EXTENSIONS:
        return "video"
    return ""


class ProjectAttendance(models.Model):
    EVENTS = [("check_in", "Check in"), ("check_out", "Check out")]
    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="attendance_events")
    employee = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="project_attendance_events")
    event_type = models.CharField(max_length=12, choices=EVENTS)
    event_date = models.DateField(default=timezone.localdate)
    recorded_at = models.DateTimeField(default=timezone.now)
    latitude = models.DecimalField(max_digits=9, decimal_places=6)
    longitude = models.DecimalField(max_digits=9, decimal_places=6)
    accuracy_m = models.DecimalField(max_digits=8, decimal_places=2)
    photo = models.ImageField(upload_to=private_upload_path)

    class Meta:
        ordering = ["-recorded_at"]
        indexes = [models.Index(fields=["project", "-recorded_at"], name="attendance_project_recent")]
        constraints = [models.UniqueConstraint(
            fields=["project", "employee", "event_date", "event_type"],
            name="unique_project_attendance_event_per_day",
        )]

    def clean(self):
        if self.latitude is not None and not -90 <= self.latitude <= 90:
            raise ValidationError({"latitude": "Latitude must be between -90 and 90."})
        if self.longitude is not None and not -180 <= self.longitude <= 180:
            raise ValidationError({"longitude": "Longitude must be between -180 and 180."})
        if self.accuracy_m is not None and self.accuracy_m < 0:
            raise ValidationError({"accuracy_m": "Location accuracy cannot be negative."})

    def __str__(self):
        return f"{self.get_event_type_display()} - {self.employee} - {self.project} - {self.event_date}"


class Task(models.Model):
    STATUSES = [("todo", "Yet to start"), ("in_progress", "In progress"), ("blocked", "Stopped"), ("done", "Completed")]
    PRIORITIES = [("low", "Low"), ("normal", "Normal"), ("high", "High"), ("urgent", "Urgent")]
    COMPLETION_REVIEW_STATUSES = [
        ("not_submitted", "Not submitted"),
        ("pending", "Awaiting approval"),
        ("approved", "Approved"),
        ("returned", "Changes requested"),
    ]
    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="tasks")
    title = models.CharField(max_length=180)
    description = models.TextField(blank=True)
    completion_percent = models.PositiveSmallIntegerField(
        "Completion percentage (%)",
        default=0,
        validators=[MinValueValidator(0), MaxValueValidator(100)],
    )
    attachment = models.FileField(upload_to=private_upload_path, blank=True)
    attachment_original_name = models.CharField(max_length=255, blank=True)
    status = models.CharField(max_length=16, choices=STATUSES, default="todo")
    priority = models.CharField(max_length=12, choices=PRIORITIES, default="normal")
    due_date = models.DateField(null=True, blank=True)
    assigned_to = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="assigned_tasks")
    completion_review_status = models.CharField(
        max_length=16,
        choices=COMPLETION_REVIEW_STATUSES,
        default="not_submitted",
    )
    completion_submitted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="submitted_task_completions",
    )
    completion_submitted_at = models.DateTimeField(null=True, blank=True)
    completion_reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="reviewed_task_completions",
    )
    completion_reviewed_at = models.DateTimeField(null=True, blank=True)
    completion_review_comment = models.TextField(blank=True)
    parent = models.ForeignKey("self", null=True, blank=True, on_delete=models.CASCADE, related_name="subtasks")
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="created_tasks")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["status", "due_date", "-updated_at"]
        constraints = [models.CheckConstraint(
            condition=models.Q(completion_percent__gte=0, completion_percent__lte=100),
            name="task_completion_percent_0_100",
        )]

    def clean(self):
        if self.parent_id and self.pk and self.parent_id == self.pk:
            raise ValidationError({"parent": "A task cannot be its own parent."})
        if self.parent_id and self.project_id and self.parent.project_id != self.project_id:
            raise ValidationError({"parent": "A subtask must belong to the same project as its parent."})
        if self.assigned_to_id and self.project_id and not ProjectMembership.objects.filter(
            project_id=self.project_id, user_id=self.assigned_to_id, active=True
        ).exists():
            raise ValidationError({"assigned_to": "The assignee must be an active member of this project."})

    def __str__(self):
        return self.title

    @property
    def attachment_preview_type(self):
        if not self.attachment:
            return ""
        return file_preview_type(self.attachment_original_name or self.attachment.name)


class TaskAttachment(models.Model):
    task = models.ForeignKey(Task, on_delete=models.CASCADE, related_name="attachments")
    file = models.FileField(upload_to=private_upload_path)
    original_name = models.CharField(max_length=255)
    uploaded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        on_delete=models.SET_NULL,
        related_name="task_attachments",
    )
    uploaded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-uploaded_at", "original_name"]

    @property
    def is_image(self):
        return file_preview_type(self.original_name) == "image"

    @property
    def preview_type(self):
        return file_preview_type(self.original_name)

    def __str__(self):
        return self.original_name


class Document(models.Model):
    REVIEW_STATUSES = [("pending", "Awaiting approval"), ("approved", "Approved"), ("returned", "Changes requested")]
    DOCUMENT_TYPE_GROUPS = [
        ("Progress reports", [
            ("dpr", "DPR - Daily Progress Report"),
            ("wpr", "WPR - Weekly Progress Report"),
            ("mpr", "MPR - Monthly Progress Report"),
            ("qpr", "QPR - Quarterly Progress Report"),
        ]),
        ("Other technical documents", [
            ("design_drawing", "Design & drawing"),
            ("ncr", "NCR"),
            ("inspection", "Inspection"),
            ("qap", "QAP"),
            ("pip_pms", "PIP/PMS"),
        ]),
        ("Mobilization documents", [("cv", "CV / Resume")]),
        ("Payment documents", [("ra_bills", "RA Bills")]),
        ("Other", [("other", "Other")]),
    ]
    DOCUMENT_TYPES = [choice for _, group in DOCUMENT_TYPE_GROUPS for choice in group]
    TECHNICAL_DOCUMENT_TYPES = {"design_drawing", "ncr", "inspection", "qap", "pip_pms", "inspection_qap"}
    COMBINED_LEGACY_TYPE_LABELS = {"inspection_qap": "Inspection QAP"}
    title = models.CharField(max_length=180)
    description = models.TextField(blank=True)
    document_type = models.CharField(max_length=20, choices=DOCUMENT_TYPES, blank=True, default="")
    custom_document_type = models.CharField(max_length=120, blank=True, default="")
    report_start_date = models.DateField(null=True, blank=True)
    report_end_date = models.DateField(null=True, blank=True)
    file = models.FileField(upload_to=private_upload_path)
    original_name = models.CharField(max_length=255)
    project = models.ForeignKey(Project, null=True, blank=True, on_delete=models.PROTECT, related_name="documents")
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="business_documents")
    version = models.PositiveSmallIntegerField(default=1)
    uploaded_at = models.DateTimeField(auto_now_add=True)
    review_status = models.CharField(max_length=12, choices=REVIEW_STATUSES, default="approved")
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="reviewed_business_documents",
    )
    reviewed_at = models.DateTimeField(null=True, blank=True)
    review_comment = models.TextField(blank=True)

    class Meta:
        ordering = ["-uploaded_at"]

    def __str__(self):
        return self.title

    @property
    def preview_type(self):
        return file_preview_type(self.original_name or self.file.name)

    @property
    def document_type_label(self):
        if self.document_type == "other" and self.custom_document_type:
            return self.custom_document_type
        if self.document_type in self.COMBINED_LEGACY_TYPE_LABELS:
            return self.COMBINED_LEGACY_TYPE_LABELS[self.document_type]
        return self.get_document_type_display()

    @property
    def document_folder_label(self):
        if self.document_type == "cv":
            return "CV under approval"
        if self.document_type == "ra_bills":
            return "RA Bills"
        if self.document_type in {"wpr", "mpr", "qpr"}:
            return "WPR/MPR/QPR"
        if self.document_type in self.TECHNICAL_DOCUMENT_TYPES:
            return "Other technical documents"
        return self.document_type_label or "Uncategorized"


class InspectionStage(models.Model):
    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="inspection_stages")
    name = models.CharField(max_length=120)
    position = models.PositiveSmallIntegerField(default=1)

    class Meta:
        ordering = ["position", "name"]
        constraints = [models.UniqueConstraint(fields=["project", "name"], name="unique_project_inspection_stage")]

    def __str__(self):
        return self.name


class InspectionChecklistItem(models.Model):
    stage = models.ForeignKey(InspectionStage, on_delete=models.CASCADE, related_name="checklist_items")
    text = models.CharField(max_length=240)
    required = models.BooleanField(default=True)
    position = models.PositiveSmallIntegerField(default=1)

    class Meta:
        ordering = ["position", "id"]

    def __str__(self):
        return self.text


class Inspection(models.Model):
    STATUSES = [("draft", "Draft"), ("in_progress", "In progress"), ("complete", "Complete")]
    REVIEW_STATUSES = [("pending", "Awaiting approval"), ("approved", "Approved"), ("returned", "Changes requested")]
    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="inspections")
    stage = models.ForeignKey(InspectionStage, null=True, blank=True, on_delete=models.SET_NULL, related_name="inspections")
    title = models.CharField(max_length=180)
    inspected_on = models.DateField(default=timezone.localdate)
    status = models.CharField(max_length=16, choices=STATUSES, default="draft")
    notes = models.TextField(blank=True)
    inspector = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="inspections")
    created_at = models.DateTimeField(auto_now_add=True)
    review_status = models.CharField(max_length=12, choices=REVIEW_STATUSES, default="approved")
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="reviewed_inspections",
    )
    reviewed_at = models.DateTimeField(null=True, blank=True)
    review_comment = models.TextField(blank=True)

    class Meta:
        ordering = ["-inspected_on", "-created_at"]

    def clean(self):
        if self.stage_id and self.project_id and self.stage.project_id != self.project_id:
            raise ValidationError({"stage": "The stage must belong to this project."})

    def __str__(self):
        return self.title


class InspectionAttachment(models.Model):
    inspection = models.ForeignKey(Inspection, on_delete=models.CASCADE, related_name="attachments")
    file = models.FileField(upload_to=private_upload_path)
    original_name = models.CharField(max_length=255)
    uploaded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        on_delete=models.SET_NULL,
        related_name="inspection_attachments",
    )
    uploaded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-uploaded_at", "original_name"]

    @property
    def is_image(self):
        return file_preview_type(self.original_name) == "image"

    @property
    def preview_type(self):
        return file_preview_type(self.original_name)

    def __str__(self):
        return self.original_name


class InspectionResult(models.Model):
    OUTCOMES = [("pass", "Pass"), ("fail", "Fail"), ("na", "Not applicable")]
    inspection = models.ForeignKey(Inspection, on_delete=models.CASCADE, related_name="results")
    checklist_item = models.ForeignKey(InspectionChecklistItem, on_delete=models.PROTECT, related_name="results")
    outcome = models.CharField(max_length=8, choices=OUTCOMES, default="pass")
    note = models.TextField(blank=True)
    photo = models.ImageField(upload_to=private_upload_path, null=True, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["inspection", "checklist_item"], name="unique_inspection_checklist_result")]

    def clean(self):
        if self.checklist_item_id and self.inspection_id and self.checklist_item.stage.project_id != self.inspection.project_id:
            raise ValidationError({"checklist_item": "The checklist item must belong to this inspection's project."})


class Observation(models.Model):
    STATUSES = [("open", "Open"), ("in_progress", "In progress"), ("resolved", "Resolved")]
    inspection = models.ForeignKey(Inspection, on_delete=models.CASCADE, related_name="observations")
    title = models.CharField(max_length=180)
    details = models.TextField(blank=True)
    corrective_action = models.TextField(blank=True)
    status = models.CharField(max_length=16, choices=STATUSES, default="open")
    due_date = models.DateField(null=True, blank=True)
    photo = models.ImageField(upload_to=private_upload_path, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["status", "due_date", "-created_at"]

    def __str__(self):
        return self.title


class Notification(models.Model):
    PRIORITIES = [("normal", "Normal"), ("high", "High priority")]
    recipient = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="business_notifications")
    title = models.CharField(max_length=180)
    message = models.TextField(blank=True)
    url = models.CharField(max_length=500, blank=True)
    priority = models.CharField(max_length=10, choices=PRIORITIES, default="normal")
    created_at = models.DateTimeField(auto_now_add=True)
    read_at = models.DateTimeField(null=True, blank=True)
    emailed_at = models.DateTimeField(null=True, blank=True)
    dismissed_at = models.DateTimeField(null=True, blank=True, db_index=True)

    class Meta:
        ordering = ["-created_at"]


class SupportConversation(models.Model):
    KINDS = [("password_help", "Password change help"), ("direct", "Direct message")]
    STATUSES = [("open", "Open"), ("closed", "Closed")]

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="support_conversations",
    )
    user_identifier = models.CharField(max_length=254)
    kind = models.CharField(max_length=20, choices=KINDS, default="password_help")
    subject = models.CharField(max_length=180)
    access_token_hash = models.CharField(max_length=64, unique=True)
    request_ip = models.GenericIPAddressField(null=True, blank=True, db_index=True)
    status = models.CharField(max_length=8, choices=STATUSES, default="open")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-updated_at", "-pk"]
        verbose_name = "support conversation"
        verbose_name_plural = "support conversations"

    def __str__(self):
        return f"{self.get_kind_display()}: {self.subject} ({self.user_identifier})"


class SupportMessage(models.Model):
    SIDES = [("user", "User"), ("admin", "Admin")]

    conversation = models.ForeignKey(SupportConversation, on_delete=models.CASCADE, related_name="messages")
    sender = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="support_messages",
    )
    sender_side = models.CharField(max_length=8, choices=SIDES)
    body = models.TextField(max_length=4000)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "pk"]


class LoginThrottle(models.Model):
    """Per-client failed-login counter; store only the client address, never credentials."""
    ip_address = models.GenericIPAddressField(unique=True)
    failed_attempts = models.PositiveSmallIntegerField(default=0)
    window_started_at = models.DateTimeField()
    locked_until = models.DateTimeField(null=True, blank=True)

    class Meta:
        verbose_name = "login throttle"
        verbose_name_plural = "login throttles"


class FinancialRecord(models.Model):
    TYPES = [
        ("ra_bill_soc", "RA Bill (SOC)"),
        ("escalation_bill_pvc", "Escalation Bill (PVC)"),
        ("e_invoice", "E-Invoice"),
    ]
    LEGACY_TYPE_LABELS = {
        "estimate": "Legacy estimate",
        "quotation": "Legacy quotation",
        "expense": "Legacy expense",
        "invoice": "Legacy invoice",
        "ra_bills": "Legacy RA Bill",
    }
    STATUSES = [
        ("draft", "Draft"),
        ("submitted", "Awaiting approval"),
        ("approved", "Approved"),
        ("rejected", "Changes requested"),
        ("paid", "Paid"),
    ]

    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="financial_records")
    record_type = models.CharField(max_length=24, choices=TYPES)
    reference = models.CharField(max_length=80, blank=True)
    counterparty = models.CharField(max_length=180, blank=True, help_text="Supplier, client, or payee")
    amount = models.DecimalField(max_digits=15, decimal_places=2, validators=[MinValueValidator(0)])
    period_start_date = models.DateField("Bill period start", null=True, blank=True)
    period_end_date = models.DateField("Bill period end", null=True, blank=True)
    record_date = models.DateField(default=timezone.localdate)
    due_date = models.DateField(null=True, blank=True)
    status = models.CharField(max_length=12, choices=STATUSES, default="draft")
    description = models.TextField(blank=True)
    attachment = models.FileField(upload_to=private_upload_path, blank=True)
    attachment_name = models.CharField(max_length=255, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="created_financial_records",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="reviewed_financial_records",
    )
    reviewed_at = models.DateTimeField(null=True, blank=True)
    review_comment = models.CharField(max_length=1000, blank=True)
    paid_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="paid_financial_records",
    )
    paid_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-record_date", "-created_at"]
        indexes = [
            models.Index(fields=["project", "record_type", "status"], name="finance_project_type_status"),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["project", "record_type", "reference"],
                condition=~models.Q(reference=""),
                name="unique_project_finance_reference",
            ),
        ]

    def __str__(self):
        return f"{self.get_record_type_display()} · {self.reference or self.pk} · {self.project.code}"

    def get_record_type_display(self):
        return dict(self.TYPES).get(
            self.record_type,
            self.LEGACY_TYPE_LABELS.get(self.record_type, self.record_type),
        )

    @property
    def is_legacy_type(self):
        return self.record_type in self.LEGACY_TYPE_LABELS

    @property
    def preview_type(self):
        if not self.attachment:
            return ""
        return file_preview_type(self.attachment_name or self.attachment.name)


class IncomingPayment(models.Model):
    PAYMENT_MODES = [
        ("bank_transfer", "Bank transfer"),
        ("cheque", "Cheque"),
        ("upi", "UPI"),
        ("cash", "Cash"),
        ("other", "Other"),
    ]

    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="incoming_payments")
    payment_date = models.DateField(default=timezone.localdate)
    payer = models.CharField(max_length=180, blank=True, help_text="Client or other paying party")
    amount = models.DecimalField(max_digits=15, decimal_places=2, validators=[MinValueValidator(0.01)])
    payment_mode = models.CharField(max_length=20, choices=PAYMENT_MODES, default="bank_transfer")
    receipt_reference = models.CharField(max_length=80, blank=True, help_text="Receipt, UTR, or cheque number")
    bill_reference = models.CharField(max_length=80, blank=True, help_text="Related RA Bill, Escalation Bill, or E-Invoice reference")
    description = models.TextField(blank=True, help_text="Optional remarks")
    attachment = models.FileField(upload_to=private_upload_path, blank=True)
    attachment_name = models.CharField(max_length=255, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="recorded_incoming_payments",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-payment_date", "-created_at"]
        indexes = [models.Index(fields=["project", "payment_date"], name="incoming_project_date_idx")]

    def __str__(self):
        return f"Incoming payment {self.receipt_reference or self.pk} · {self.project.code}"

    @property
    def preview_type(self):
        if not self.attachment:
            return ""
        return file_preview_type(self.attachment_name or self.attachment.name)


class AuditLog(models.Model):
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="business_audit_events")
    project = models.ForeignKey(Project, null=True, blank=True, on_delete=models.SET_NULL, related_name="audit_events")
    action = models.CharField(max_length=80)
    object_type = models.CharField(max_length=80)
    object_id = models.CharField(max_length=80)
    details = models.CharField(max_length=500, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    ip_address = models.GenericIPAddressField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]

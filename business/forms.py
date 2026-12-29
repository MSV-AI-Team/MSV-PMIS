import calendar
from datetime import date, datetime, timedelta
from pathlib import Path
from copy import deepcopy

from django import forms
from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import UploadedFile
from django.forms import BaseInlineFormSet, formset_factory, inlineformset_factory

from .models import Document, ExternalProjectPerson, FinancialRecord, IncomingPayment, Inspection, InspectionChecklistItem, InspectionStage, MobilizationPositionRequirement, Observation, Project, ProjectFeature, ProjectMembership, ProjectOutstandingIssue, ProjectOutstandingSummaryItem, ProjectRemark, ProjectStretch, Role, Task, UserProfile
from .monthly_review_schema import FIELD_SPECS, SECTIONS as MONTHLY_REVIEW_SECTIONS
from .permissions import task_assignees_for

INPUT_CLASS = "form-control"
ADMIN_ASSIGNABLE_ROLE_SLUGS = (
    "admin", "sub-admin", "project-coordinator", "office-manager", "tl",
    "re", "sector-expert", "site-engineer", "client",
)
MULTI_PROJECT_ADMIN_ROLE_SLUGS = {"admin", "sub-admin", "project-coordinator"}
VIDEO_EXTENSIONS = {".mp4", ".mov", ".m4v", ".webm", ".avi", ".mkv", ".3gp"}
ALLOWED_UPLOAD_EXTENSIONS = {
    ".pdf", ".png", ".jpg", ".jpeg", ".webp", ".docx", ".xlsx", ".csv", ".txt",
    *VIDEO_EXTENSIONS,
}
VIDEO_MAX_SIZE_MB = 500
FILE_MAX_SIZE_MB = 100
VIDEO_MAX_SIZE = VIDEO_MAX_SIZE_MB * 1024 * 1024
FILE_MAX_SIZE = FILE_MAX_SIZE_MB * 1024 * 1024
UPLOAD_HELP_TEXT = (
    "Select one or more PDF, image, video, Office, CSV, or text files. "
    f"Videos ({', '.join(ext[1:].upper() for ext in sorted(VIDEO_EXTENSIONS))}) "
    f"can be up to {VIDEO_MAX_SIZE_MB} MB each; other files up to {FILE_MAX_SIZE_MB} MB."
)


def add_months(date_value, months):
    month_index = date_value.month - 1 + months
    year = date_value.year + month_index // 12
    month = month_index % 12 + 1
    day = min(date_value.day, calendar.monthrange(year, month)[1])
    return date_value.replace(year=year, month=month, day=day)


class StyledModelForm(forms.ModelForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            if isinstance(field.widget, forms.CheckboxInput):
                field.widget.attrs["class"] = "form-check-input"
            else:
                field.widget.attrs["class"] = INPUT_CLASS


class PasswordHelpRequestForm(forms.Form):
    identifier = forms.CharField(
        label="Username or email address",
        max_length=254,
        widget=forms.TextInput(attrs={"autocomplete": "username", "placeholder": "Enter your username or account email"}),
    )
    message = forms.CharField(
        label="Message to Admin",
        max_length=2000,
        widget=forms.Textarea(attrs={"rows": 4, "placeholder": "Explain that you need help changing or resetting your password."}),
        help_text="Do not include your current or a new password in this message.",
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            field.widget.attrs["class"] = INPUT_CLASS


class AdminDirectMessageForm(forms.Form):
    user = forms.ModelChoiceField(
        queryset=get_user_model().objects.filter(is_active=True).order_by("first_name", "last_name", "username"),
        label="Send to user",
        empty_label="Select a user",
    )
    subject = forms.CharField(max_length=180, label="Subject")
    message = forms.CharField(
        max_length=4000,
        label="Message",
        widget=forms.Textarea(attrs={"rows": 5}),
        help_text="Never send a password in a message. Use the approved password reset process.",
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            field.widget.attrs["class"] = INPUT_CLASS


class SupportMessageForm(forms.Form):
    message = forms.CharField(
        max_length=4000,
        label="Message",
        widget=forms.Textarea(attrs={"rows": 4, "placeholder": "Write your reply..."}),
        help_text="Never include a current or new password in a message.",
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["message"].widget.attrs["class"] = INPUT_CLASS

    def clean_message(self):
        return self.cleaned_data["message"].strip()


class AdminUserForm(forms.ModelForm):
    role = forms.ModelChoiceField(
        queryset=Role.objects.filter(slug__in=ADMIN_ASSIGNABLE_ROLE_SLUGS),
        empty_label="Select a role",
        help_text="The role sets the user's system permissions.",
    )
    phone = forms.CharField(
        label="Mobile number",
        max_length=40,
        required=False,
        help_text="Required for every role except Client.",
    )
    password1 = forms.CharField(
        label="Password",
        widget=forms.PasswordInput,
        required=False,
        help_text="Required when creating an account. Leave blank when editing to keep the current password.",
    )
    password2 = forms.CharField(
        label="Confirm password",
        widget=forms.PasswordInput,
        required=False,
    )

    class Meta:
        model = get_user_model()
        fields = ("username", "first_name", "last_name", "email", "is_active")
        labels = {"is_active": "Account is active"}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            if isinstance(field.widget, forms.CheckboxInput):
                field.widget.attrs["class"] = "form-check-input"
            else:
                field.widget.attrs["class"] = INPUT_CLASS
        self.fields["is_active"].help_text = "Inactive users cannot sign in."
        if self.instance.pk:
            profile = UserProfile.objects.select_related("role").filter(user=self.instance).first()
            if profile:
                self.initial["role"] = profile.role_id
                self.initial["phone"] = profile.phone

    def clean_phone(self):
        phone = (self.cleaned_data.get("phone") or "").strip()
        role = self.cleaned_data.get("role")
        if not phone and role and role.slug != "client":
            raise ValidationError("Enter a mobile number. This field is optional only for Client accounts.")
        return phone

    def clean(self):
        cleaned_data = super().clean()
        for field_name in ("username", "first_name", "last_name", "email"):
            if field_name in cleaned_data:
                setattr(self.instance, field_name, cleaned_data[field_name])
        password = cleaned_data.get("password1") or ""
        confirmation = cleaned_data.get("password2") or ""
        if password != confirmation:
            self.add_error("password2", "The passwords do not match.")
        if password:
            try:
                validate_password(password, self.instance)
            except ValidationError as error:
                self.add_error("password1", error)
        elif not self.instance.pk:
            self.add_error("password1", "Enter an initial password for this account.")
        return cleaned_data

    def save(self, commit=True):
        user = super().save(commit=False)
        password = self.cleaned_data.get("password1")
        if password:
            user.set_password(password)
        if commit:
            user.save()
            profile, _created = UserProfile.objects.get_or_create(user=user)
            profile.role = self.cleaned_data["role"]
            profile.phone = self.cleaned_data["phone"]
            profile.save(update_fields=("role", "phone"))
        return user


class AdminProjectMembershipForm(StyledModelForm):
    class Meta:
        model = ProjectMembership
        fields = ("project", "project_role", "active")
        labels = {"project_role": "Designation", "active": "Active assignment"}
        widgets = {"project_role": forms.TextInput(attrs={"placeholder": "e.g. Site Engineer"})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["project"].queryset = Project.objects.order_by("name", "code")


class AdminProjectMembershipFormSet(BaseInlineFormSet):
    def __init__(self, *args, role_slug="", **kwargs):
        self.role_slug = role_slug
        super().__init__(*args, **kwargs)

    def clean(self):
        super().clean()
        if any(self.errors):
            return
        active_projects = []
        for form in self.forms:
            if not hasattr(form, "cleaned_data") or form.cleaned_data.get("DELETE"):
                continue
            project = form.cleaned_data.get("project")
            if project and form.cleaned_data.get("active"):
                active_projects.append(project.pk)
        if len(active_projects) != len(set(active_projects)):
            raise ValidationError("A user can have only one assignment per project.")
        if self.role_slug not in MULTI_PROJECT_ADMIN_ROLE_SLUGS and len(active_projects) > 1:
            raise ValidationError("This role can have one active project only. Admin, Sub Admin, and Project Coordinator can have multiple.")


class ProjectProgressForm(StyledModelForm):
    class Meta:
        model = Project
        fields = ["physical_completion_percent", "financial_completion_percent"]
        widgets = {
            "physical_completion_percent": forms.NumberInput(attrs={"min": 0, "max": 100, "step": 1}),
            "financial_completion_percent": forms.NumberInput(attrs={"min": 0, "max": 100, "step": 1}),
        }


class ProjectOutstandingIssueForm(StyledModelForm):
    class Meta:
        model = ProjectOutstandingIssue
        fields = ["text"]
        labels = {"text": "Issue"}
        widgets = {
            "text": forms.Textarea(attrs={
                "rows": 4,
                "placeholder": "Describe this Outstanding Issue...",
            }),
        }


class ProjectOutstandingSummaryItemForm(StyledModelForm):
    period_start = forms.DateField(
        label="Start date",
        required=True,
        widget=forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}),
    )
    period_end = forms.DateField(
        label="End date",
        required=True,
        widget=forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}),
    )

    class Meta:
        model = ProjectOutstandingSummaryItem
        fields = ["item_type", "description", "period_start", "period_end", "amount", "status", "remarks"]
        labels = {"item_type": "Type"}
        widgets = {
            "description": forms.Textarea(attrs={"rows": 2, "placeholder": "Describe the outstanding item..."}),
            "amount": forms.NumberInput(attrs={"min": 0, "step": "0.01"}),
            "remarks": forms.Textarea(attrs={"rows": 2, "placeholder": "Optional remarks..."}),
        }

    def clean(self):
        cleaned_data = super().clean()
        period_start = cleaned_data.get("period_start")
        period_end = cleaned_data.get("period_end")
        if period_start and period_end and period_end < period_start:
            self.add_error("period_end", "End date must be on or after the start date.")
        return cleaned_data


class MonthlyReviewAssigneeField(forms.ModelChoiceField):
    def label_from_instance(self, user):
        name = user.get_full_name() or user.username
        profile = getattr(user, "business_profile", None)
        role = profile.role.name if profile and profile.role_id else ""
        return f"{name} ({role})" if role else name


class MonthlyReviewAssigneeSelect(forms.Select):
    def __init__(self, *args, project_ids_by_user=None, **kwargs):
        self.project_ids_by_user = project_ids_by_user or {}
        super().__init__(*args, **kwargs)

    def create_option(self, name, value, label, selected, index, subindex=None, attrs=None):
        option = super().create_option(name, value, label, selected, index, subindex, attrs)
        raw_value = getattr(value, "value", value)
        if raw_value not in (None, ""):
            try:
                user_id = int(raw_value)
            except (TypeError, ValueError):
                user_id = None
            if user_id is not None:
                project_ids = self.project_ids_by_user.get(user_id, ())
                option["attrs"]["data-project-ids"] = ",".join(str(project_id) for project_id in project_ids)
        return option


class MonthlyReviewAssignmentForm(forms.Form):
    def __init__(self, *args, projects, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["project"] = forms.ModelChoiceField(
            queryset=projects,
            label="Project",
            empty_label="Select a project",
            widget=forms.Select(attrs={"class": INPUT_CLASS}),
        )
        self.fields["review_month"] = forms.DateField(
            label="Month under review",
            input_formats=["%Y-%m"],
            widget=forms.DateInput(format="%Y-%m", attrs={"type": "month", "class": INPUT_CLASS}),
        )
        users = get_user_model().objects.filter(
            is_active=True,
            business_profile__role__slug__in=["tl", "office-manager"],
            project_memberships__active=True,
            project_memberships__project__in=projects,
        ).select_related("business_profile__role").distinct()
        project_ids_by_user = {}
        memberships = ProjectMembership.objects.filter(
            user__in=users,
            active=True,
        ).values_list("user_id", "project_id")
        for user_id, project_id in memberships:
            project_ids_by_user.setdefault(user_id, []).append(project_id)
        self.fields["assigned_to"] = MonthlyReviewAssigneeField(
            queryset=users,
            label="Assign to TL or Office Manager",
            empty_label="Select a TL or Office Manager",
            widget=MonthlyReviewAssigneeSelect(
                project_ids_by_user=project_ids_by_user,
                attrs={"class": INPUT_CLASS, "data-project-filter": "monthly-review-assignee"},
            ),
        )
        self.fields["assigned_to"].help_text = "Only active TL and Office Manager users assigned to projects you can access are listed."

    def clean(self):
        cleaned_data = super().clean()
        project = cleaned_data.get("project")
        assignee = cleaned_data.get("assigned_to")
        if project and assignee and not ProjectMembership.objects.filter(
            project=project,
            user=assignee,
            active=True,
            user__is_active=True,
            user__business_profile__role__slug__in=["tl", "office-manager"],
        ).exists():
            self.add_error("assigned_to", "Choose a TL or Office Manager assigned to this project.")
        return cleaned_data


class MonthlyProjectReviewForm(forms.Form):
    def __init__(self, *args, projects, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["project"] = forms.ModelChoiceField(
            queryset=projects,
            label="Project",
            empty_label="Select a project",
            widget=forms.Select(attrs={"class": INPUT_CLASS}),
        )
        self.fields["review_month"] = forms.DateField(
            label="Month under review",
            input_formats=["%Y-%m"],
            widget=forms.DateInput(format="%Y-%m", attrs={"type": "month", "class": INPUT_CLASS}),
        )
        selected_project_id = self.data.get("project") if self.is_bound else self.initial.get("project")
        self.selected_project = projects.filter(pk=selected_project_id).first() if selected_project_id else None
        selected_month = self.data.get("review_month") if self.is_bound else self.initial.get("review_month")
        if isinstance(selected_month, date):
            self.review_month_label = selected_month.strftime("%B %Y")
        else:
            try:
                self.review_month_label = datetime.strptime(str(selected_month), "%Y-%m").strftime("%B %Y")
            except (TypeError, ValueError):
                self.review_month_label = ""
        self.response_field_names = []
        for spec in FIELD_SPECS:
            attrs = {"class": INPUT_CLASS}
            if spec["input_kind"] == "textarea":
                self.fields[spec["name"]] = forms.CharField(
                    label=spec["label"], required=False, max_length=5000,
                    widget=forms.Textarea(attrs={**attrs, "rows": 2}),
                )
            elif spec["input_kind"] == "select":
                self.fields[spec["name"]] = forms.ChoiceField(
                    label=spec["label"], required=False,
                    choices=[("", "Select…"), *spec["choices"]],
                    widget=forms.Select(attrs=attrs),
                )
            else:
                self.fields[spec["name"]] = forms.CharField(
                    label=spec["label"], required=False, max_length=1000,
                    widget=forms.TextInput(attrs={**attrs, "placeholder": "Enter value, NA, or Nil"}),
                )
            self.response_field_names.append(spec["name"])

        self.review_sections = deepcopy(MONTHLY_REVIEW_SECTIONS)
        for section in self.review_sections:
            for grid in section["tables"]:
                for row in grid["rows"]:
                    for cell in row["cells"]:
                        if cell["kind"] == "field":
                            cell["bound_field"] = self[cell["name"]]

    def validate_for_submission(self):
        for name in self.response_field_names:
            if not str(self.cleaned_data.get(name, "")).strip():
                self.add_error(name, "Fill this field or enter NA / Nil.")

    def response_data(self):
        return {name: self.cleaned_data.get(name, "") for name in self.response_field_names}


ProjectOutstandingSummaryFormSet = inlineformset_factory(
    Project,
    ProjectOutstandingSummaryItem,
    form=ProjectOutstandingSummaryItemForm,
    extra=1,
    can_delete=True,
)


class ProjectOverviewForm(StyledModelForm):
    class Meta:
        model = Project
        fields = ["division", "total_length_km", "scope_of_work", "salient_issues", "layout_diagram"]
        widgets = {
            "division": forms.TextInput(attrs={"placeholder": "Enter project division"}),
            "total_length_km": forms.NumberInput(attrs={"min": "0", "step": "0.001", "placeholder": "Enter total project length in km"}),
            "scope_of_work": forms.Textarea(attrs={"rows": 5, "placeholder": "Describe the project scope..."}),
            "salient_issues": forms.Textarea(attrs={"rows": 4, "placeholder": "Record key project issues..."}),
            "layout_diagram": forms.FileInput(attrs={"accept": ".png,.jpg,.jpeg,.webp,image/*"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["total_length_km"].help_text = "Enter the project's total length in kilometres. This value is maintained manually."
        self.fields["scope_of_work"].help_text = "Enter each scope item on a separate line; it will be numbered 1-, 2-, 3- on project pages."
        self.fields["salient_issues"].help_text = "Enter each issue on a separate line; it will be numbered 1-, 2-, 3- on project pages."
        self.fields["layout_diagram"].help_text = (
            f"Upload a PNG, JPG, JPEG, or WEBP layout image (up to {FILE_MAX_SIZE_MB} MB)."
        )

    def clean_layout_diagram(self):
        upload = self.cleaned_data.get("layout_diagram")
        if not upload or not isinstance(upload, UploadedFile):
            return upload
        extension = Path(upload.name).suffix.lower()
        if extension not in {".png", ".jpg", ".jpeg", ".webp"}:
            raise ValidationError("Upload a PNG, JPG, JPEG, or WEBP image for the layout diagram.")
        if upload.size > FILE_MAX_SIZE:
            raise ValidationError(f"The layout image must be {FILE_MAX_SIZE_MB} MB or smaller.")
        forms.ImageField().clean(upload)
        return upload


class ProjectStretchForm(StyledModelForm):
    class Meta:
        model = ProjectStretch
        fields = [
            "name", "length_km", "scope_of_work", "physical_completion_percent",
            "financial_completion_percent", "salient_issues",
        ]
        widgets = {
            "length_km": forms.NumberInput(attrs={"min": 0, "step": "0.001", "placeholder": "e.g. 12.500"}),
            "scope_of_work": forms.Textarea(attrs={"rows": 3, "placeholder": "Stretch scope..."}),
            "physical_completion_percent": forms.NumberInput(attrs={"min": 0, "max": 100}),
            "financial_completion_percent": forms.NumberInput(attrs={"min": 0, "max": 100}),
            "salient_issues": forms.Textarea(attrs={"rows": 3, "placeholder": "Issues for this stretch..."}),
        }


ProjectStretchFormSet = inlineformset_factory(
    Project,
    ProjectStretch,
    form=ProjectStretchForm,
    extra=1,
    can_delete=True,
)


class ProjectFeatureForm(StyledModelForm):
    class Meta:
        model = ProjectFeature
        fields = ["item", "details"]
        widgets = {
            "item": forms.TextInput(attrs={"placeholder": "Enter feature item"}),
            "details": forms.Textarea(attrs={"rows": 3, "placeholder": "Enter feature details"}),
        }


ProjectFeatureFormSet = inlineformset_factory(
    Project,
    ProjectFeature,
    form=ProjectFeatureForm,
    extra=1,
    can_delete=True,
)


class ProjectAdminForm(forms.ModelForm):
    class Meta:
        model = Project
        fields = "__all__"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["scope_of_work"].help_text = "Enter each scope item on a separate line; it will be numbered 1-, 2-, 3- on project pages."
        self.fields["salient_issues"].help_text = "Enter each issue on a separate line; it will be numbered 1-, 2-, 3- on project pages."
        self.fields["layout_diagram"].widget.attrs["accept"] = ".png,.jpg,.jpeg,.webp,image/*"
        self.fields["layout_diagram"].help_text = (
            f"Upload a PNG, JPG, JPEG, or WEBP image (up to {FILE_MAX_SIZE_MB} MB). "
            "Assigned project users can preview it from their dashboard."
        )
        self.fields["attendance_enabled"].label = "Enable attendance module"
        self.fields["attendance_enabled"].help_text = (
            "Choose Yes to show attendance for this project. No is selected by default."
        )

    def clean_layout_diagram(self):
        upload = self.cleaned_data.get("layout_diagram")
        if not upload or not isinstance(upload, UploadedFile):
            return upload

        extension = Path(upload.name).suffix.lower()
        if extension not in {".png", ".jpg", ".jpeg", ".webp"}:
            raise ValidationError("Upload a PNG, JPG, JPEG, or WEBP image for the project layout diagram.")
        if upload.size > FILE_MAX_SIZE:
            raise ValidationError(f"The layout diagram must be {FILE_MAX_SIZE_MB} MB or smaller.")
        forms.ImageField().clean(upload)
        return upload


class ProjectRemarkForm(StyledModelForm):
    class Meta:
        model = ProjectRemark
        fields = ["text"]
        labels = {"text": "Remark"}
        widgets = {
            "text": forms.Textarea(attrs={"rows": 4, "placeholder": "Write a remark for this project..."}),
        }


class MultipleFileInput(forms.ClearableFileInput):
    allow_multiple_selected = True


class MultipleFileField(forms.FileField):
    def __init__(self, *args, **kwargs):
        kwargs.setdefault("widget", MultipleFileInput(attrs={
            "accept": ",".join(sorted(ALLOWED_UPLOAD_EXTENSIONS)),
            "multiple": True,
        }))
        super().__init__(*args, **kwargs)

    def clean(self, data, initial=None):
        if not data:
            return []
        uploads = data if isinstance(data, (list, tuple)) else [data]
        clean_one = super(MultipleFileField, self).clean
        return [clean_one(upload, initial) for upload in uploads if upload]


def validate_upload_files(uploads):
    for upload in uploads:
        extension = Path(upload.name).suffix.lower()
        if extension not in ALLOWED_UPLOAD_EXTENSIONS:
            raise ValidationError("Upload PDF, image, video, Office, CSV, or text files.")
        max_size = VIDEO_MAX_SIZE if extension in VIDEO_EXTENSIONS else FILE_MAX_SIZE
        if upload.size > max_size:
            limit = f"{VIDEO_MAX_SIZE_MB} MB" if extension in VIDEO_EXTENSIONS else f"{FILE_MAX_SIZE_MB} MB"
            message = "Each video" if extension in VIDEO_EXTENSIONS else "Each file"
            raise ValidationError(f"{message} must be {limit} or smaller.")
        if extension == ".pdf" or extension in {".docx", ".xlsx"}:
            position = upload.tell()
            try:
                header = upload.read(1024)
            finally:
                upload.seek(position)
            if extension == ".pdf" and b"%PDF-" not in header:
                raise ValidationError(f"{upload.name} does not appear to be a valid PDF.")
            if extension in {".docx", ".xlsx"} and not header.startswith(b"PK\x03\x04"):
                raise ValidationError(f"{upload.name} does not appear to be a valid Office document.")
    return uploads


class TaskForm(StyledModelForm):
    attachments = MultipleFileField(
        required=False,
        label="Related files, photos, or videos (optional)",
        help_text=UPLOAD_HELP_TEXT,
    )

    class Meta:
        model = Task
        fields = ["title", "description", "completion_percent", "status", "priority", "due_date", "assigned_to"]
        widgets = {
            "description": forms.Textarea(attrs={"rows": 3}),
            "completion_percent": forms.NumberInput(attrs={"min": 0, "max": 100, "step": 1, "placeholder": "0"}),
            "due_date": forms.DateInput(attrs={"type": "date"}),
        }

    def __init__(self, *args, project, actor, **kwargs):
        super().__init__(*args, **kwargs)
        eligible_users = task_assignees_for(actor, project)
        if self.instance.assigned_to_id and not eligible_users.filter(pk=self.instance.assigned_to_id).exists():
            self.fields.pop("assigned_to")
        else:
            self.fields["assigned_to"].queryset = eligible_users
            self.fields["assigned_to"].required = False
            self.fields["assigned_to"].help_text = "You can assign this task only to a lower role in this project. Admin accounts cannot be assigned tasks."
    def clean_attachments(self):
        return validate_upload_files(self.cleaned_data.get("attachments", []))


class TaskStatusForm(StyledModelForm):
    attachments = MultipleFileField(
        required=False,
        label="Related files, photos, or videos (optional)",
        help_text=UPLOAD_HELP_TEXT,
    )

    class Meta:
        model = Task
        fields = ["description", "status", "completion_percent", "assigned_to"]
        widgets = {
            "description": forms.Textarea(attrs={"rows": 3}),
            "completion_percent": forms.NumberInput(attrs={"min": 0, "max": 100, "step": 1}),
        }

    def __init__(self, *args, actor, project, **kwargs):
        super().__init__(*args, **kwargs)
        eligible_users = task_assignees_for(actor, project)
        current_assignee_is_eligible = (
            not self.instance.assigned_to_id
            or eligible_users.filter(pk=self.instance.assigned_to_id).exists()
        )
        if eligible_users.exists() and current_assignee_is_eligible:
            self.fields["assigned_to"].queryset = eligible_users
            self.fields["assigned_to"].required = False
            self.fields["assigned_to"].help_text = "You can assign this task only to a lower role in this project. Admin accounts cannot be assigned tasks."
        else:
            self.fields.pop("assigned_to")

    def clean_attachments(self):
        return validate_upload_files(self.cleaned_data.get("attachments", []))


class DocumentForm(StyledModelForm):
    document_type = forms.ChoiceField(
        choices=[("", "Select document type"), *Document.DOCUMENT_TYPE_GROUPS],
        label="Document type",
        help_text="This type will be applied to every file selected below.",
    )
    custom_document_type = forms.CharField(
        required=False,
        max_length=120,
        label="Specify document type",
        help_text="Required when Other is selected.",
        widget=forms.TextInput(attrs={"placeholder": "Enter document type"}),
    )
    report_start_date = forms.DateField(
        required=False,
        label="Report date / period start",
        help_text="Choose the report date for DPR, or the start date for WPR, MPR, or QPR.",
        widget=forms.DateInput(attrs={"type": "date"}),
    )
    report_end_date = forms.DateField(
        required=False,
        label="To date (calculated)",
        help_text="WPR adds 7 days, MPR adds 1 calendar month, and QPR adds 3 calendar months.",
        widget=forms.DateInput(attrs={"type": "date", "readonly": True}),
    )
    files = MultipleFileField(
        label="Files",
        help_text=UPLOAD_HELP_TEXT,
    )

    class Meta:
        model = Document
        fields = [
            "document_type", "custom_document_type", "report_start_date", "report_end_date",
            "title", "description", "project",
        ]
        widgets = {"description": forms.Textarea(attrs={"rows": 3})}

    def __init__(self, *args, projects, allow_cv=False, cv_only=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["project"].queryset = projects
        self.fields["project"].required = False
        self.fields["project"].empty_label = "Personal document"
        if cv_only:
            self.fields["document_type"].choices = [("cv", "CV / Resume")]
            self.fields["document_type"].initial = "cv"
            self.fields["document_type"].widget = forms.HiddenInput()
            self.fields["project"].required = True
            self.fields["project"].empty_label = "Select project"
            for field_name in ("custom_document_type", "report_start_date", "report_end_date"):
                field = self.fields.get(field_name)
                if field is not None:
                    field.required = False
                    field.widget = forms.HiddenInput()
        else:
            document_type_choices = []
            for group_name, choices in Document.DOCUMENT_TYPE_GROUPS:
                available_choices = [
                    choice for choice in choices
                    if choice[0] != "ra_bills" and (allow_cv or choice[0] != "cv")
                ]
                if available_choices:
                    document_type_choices.append((group_name, available_choices))
            self.fields["document_type"].choices = [
                ("", "Select document type"), *document_type_choices,
            ]
        self.fields["document_type"].widget.attrs["data-document-type-select"] = "true"
        if "custom_document_type" in self.fields:
            self.fields["custom_document_type"].widget.attrs["data-custom-document-type-input"] = "true"
        if "report_start_date" in self.fields:
            self.fields["report_start_date"].widget.attrs["data-report-start-date"] = "true"
        if "report_end_date" in self.fields:
            self.fields["report_end_date"].widget.attrs["data-report-end-date"] = "true"

    def clean(self):
        cleaned_data = super().clean()
        document_type = cleaned_data.get("document_type")
        custom_type = (cleaned_data.get("custom_document_type") or "").strip()
        if document_type == "other" and not custom_type:
            self.add_error("custom_document_type", "Enter the document type.")
        elif document_type != "other":
            cleaned_data["custom_document_type"] = ""
        else:
            cleaned_data["custom_document_type"] = custom_type

        start_date = cleaned_data.get("report_start_date")
        if document_type in {"dpr", "wpr", "mpr", "qpr"}:
            if not start_date:
                if "report_start_date" not in self.errors:
                    self.add_error("report_start_date", "Choose a date for this report.")
            else:
                if document_type == "dpr":
                    end_date = start_date
                elif document_type == "wpr":
                    end_date = start_date + timedelta(days=7)
                elif document_type == "mpr":
                    end_date = add_months(start_date, 1)
                else:
                    end_date = add_months(start_date, 3)
                cleaned_data["report_end_date"] = end_date
        else:
            cleaned_data["report_start_date"] = None
            cleaned_data["report_end_date"] = None
        return cleaned_data

    def clean_files(self):
        uploads = self.cleaned_data.get("files", [])
        if not uploads:
            raise ValidationError("Select at least one file to upload.")
        return validate_upload_files(uploads)


class MobilizationCVForm(DocumentForm):
    def __init__(self, *args, projects, **kwargs):
        super().__init__(*args, projects=projects, allow_cv=True, cv_only=True, **kwargs)


class ExternalProjectPersonForm(StyledModelForm):
    class Meta:
        model = ExternalProjectPerson
        fields = ("project", "name", "designation", "organization", "mobile_number")
        labels = {
            "name": "Full name",
            "designation": "Designation / trade",
            "organization": "Contractor / organization",
            "mobile_number": "Mobile number",
        }
        widgets = {
            "name": forms.TextInput(attrs={"autocomplete": "name", "placeholder": "Enter person's name"}),
            "designation": forms.TextInput(attrs={"placeholder": "e.g. Welder, Surveyor, Technician"}),
            "organization": forms.TextInput(attrs={"placeholder": "Optional"}),
            "mobile_number": forms.TextInput(attrs={"type": "tel", "autocomplete": "tel", "placeholder": "Optional"}),
        }

    def __init__(self, *args, projects, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["project"].queryset = projects.order_by("name", "code")
        self.fields["project"].empty_label = "Select project"
        self.fields["organization"].required = False
        self.fields["mobile_number"].required = False

    def clean_name(self):
        return self.cleaned_data["name"].strip()

    def clean_designation(self):
        return self.cleaned_data["designation"].strip()

    def clean_organization(self):
        return self.cleaned_data["organization"].strip()

    def clean_mobile_number(self):
        return self.cleaned_data["mobile_number"].strip()


class MobilizationPositionRequirementForm(StyledModelForm):
    class Meta:
        model = MobilizationPositionRequirement
        fields = ("project", "designation", "number_of_persons", "requirement_date")
        labels = {
            "designation": "Designation",
            "number_of_persons": "Number of persons",
            "requirement_date": "Requirement date",
        }
        widgets = {
            "designation": forms.TextInput(attrs={"placeholder": "e.g. Site Engineer"}),
            "number_of_persons": forms.NumberInput(attrs={"min": 1, "max": 10000, "step": 1}),
            "requirement_date": forms.DateInput(attrs={"type": "date"}),
        }

    def __init__(self, *args, projects, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["project"].queryset = projects.order_by("name", "code")
        self.fields["project"].empty_label = "Select project"
        self.fields["number_of_persons"].min_value = 1
        self.fields["number_of_persons"].max_value = 10000

    def clean_designation(self):
        return self.cleaned_data["designation"].strip()


class PaymentDocumentForm(StyledModelForm):
    title = forms.CharField(
        required=False,
        max_length=180,
        label="RA Bill name",
        help_text="Optional. The uploaded filename will be used if left blank.",
    )
    files = MultipleFileField(
        label="RA Bill files",
        help_text=UPLOAD_HELP_TEXT,
    )

    class Meta:
        model = Document
        fields = ["title", "description", "project"]
        widgets = {"description": forms.Textarea(attrs={"rows": 3})}

    def __init__(self, *args, projects, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["project"].queryset = projects
        self.fields["project"].required = True
        self.fields["project"].empty_label = "Select project"

    def clean_files(self):
        uploads = self.cleaned_data.get("files", [])
        if not uploads:
            raise ValidationError("Select at least one RA Bill file to upload.")
        return validate_upload_files(uploads)


class FinancialRecordForm(StyledModelForm):
    class Meta:
        model = FinancialRecord
        fields = [
            "project", "record_type", "reference", "counterparty", "amount",
            "period_start_date", "period_end_date", "record_date", "due_date",
            "description", "attachment",
        ]
        widgets = {
            "period_start_date": forms.DateInput(attrs={"type": "date"}),
            "period_end_date": forms.DateInput(attrs={"type": "date"}),
            "record_date": forms.DateInput(attrs={"type": "date"}),
            "due_date": forms.DateInput(attrs={"type": "date"}),
            "description": forms.Textarea(attrs={"rows": 3}),
        }

    def __init__(self, *args, projects, allow_ra_bills=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["project"].queryset = projects
        self.fields["attachment"].required = False
        self.fields["period_start_date"].required = True
        self.fields["period_end_date"].required = True
        self.fields["period_start_date"].label = "Period start"
        self.fields["period_end_date"].label = "Period end"
        if not allow_ra_bills:
            self.fields["record_type"].choices = [
                choice for choice in self.fields["record_type"].choices if choice[0] != "ra_bill_soc"
            ]

    def clean(self):
        cleaned_data = super().clean()
        period_start = cleaned_data.get("period_start_date")
        period_end = cleaned_data.get("period_end_date")
        if period_start and period_end and period_end < period_start:
            self.add_error("period_end_date", "The bill period end must be on or after the start date.")
        return cleaned_data

    def clean_attachment(self):
        attachment = self.cleaned_data.get("attachment")
        if attachment:
            validate_upload_files([attachment])
        return attachment


class IncomingPaymentForm(StyledModelForm):
    class Meta:
        model = IncomingPayment
        fields = [
            "project", "payment_date", "payer", "amount", "payment_mode",
            "receipt_reference", "bill_reference", "description", "attachment",
        ]
        widgets = {
            "payment_date": forms.DateInput(attrs={"type": "date"}),
            "description": forms.Textarea(attrs={"rows": 3}),
        }

    def __init__(self, *args, projects, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["project"].queryset = projects
        self.fields["project"].empty_label = "Select project"
        self.fields["attachment"].required = False
        self.fields["attachment"].label = "Receipt or supporting document (optional)"

    def clean_attachment(self):
        attachment = self.cleaned_data.get("attachment")
        if attachment:
            validate_upload_files([attachment])
        return attachment


class InspectionForm(StyledModelForm):
    class Meta:
        model = Inspection
        fields = ["stage", "title", "inspected_on", "status", "notes"]
        widgets = {
            "inspected_on": forms.DateInput(attrs={"type": "date"}),
            "notes": forms.Textarea(attrs={"rows": 3}),
        }

    def __init__(self, *args, project, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["stage"].queryset = project.inspection_stages.all()
        self.fields["stage"].required = False


class InspectionStageForm(StyledModelForm):
    class Meta:
        model = InspectionStage
        fields = ["name", "position"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["position"].initial = self.fields["position"].initial or 1


class InspectionChecklistItemForm(StyledModelForm):
    class Meta:
        model = InspectionChecklistItem
        fields = ["stage", "text", "required", "position"]

    def __init__(self, *args, project, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["stage"].queryset = project.inspection_stages.all()
        self.fields["position"].initial = self.fields["position"].initial or 1


class InspectionAttachmentForm(forms.Form):
    files = MultipleFileField(
        required=False,
        label="Files, photos, or videos",
        help_text=UPLOAD_HELP_TEXT,
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["files"].widget.attrs["class"] = INPUT_CLASS

    def clean_files(self):
        return validate_upload_files(self.cleaned_data.get("files", []))


class ObservationForm(StyledModelForm):
    class Meta:
        model = Observation
        fields = ["title", "details", "corrective_action", "due_date"]
        widgets = {
            "details": forms.Textarea(attrs={"rows": 3}),
            "corrective_action": forms.Textarea(attrs={"rows": 3}),
            "due_date": forms.DateInput(attrs={"type": "date"}),
        }


class InspectionResultForm(forms.Form):
    checklist_item = forms.ModelChoiceField(queryset=InspectionChecklistItem.objects.none(), label="Checklist item")
    outcome = forms.ChoiceField(choices=[("pass", "Pass"), ("fail", "Fail"), ("na", "Not applicable")])
    note = forms.CharField(required=False, widget=forms.Textarea(attrs={"rows": 2}))

    def __init__(self, *args, stage, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["checklist_item"].queryset = stage.checklist_items.all() if stage else InspectionChecklistItem.objects.none()
        for field in self.fields.values():
            field.widget.attrs["class"] = INPUT_CLASS


InspectionResultFormSet = formset_factory(InspectionResultForm, extra=0)


class ProjectAttendanceForm(forms.Form):
    use_required_attribute = False
    latitude = forms.DecimalField(
        min_value=-90, max_value=90, max_digits=9, decimal_places=6,
        widget=forms.HiddenInput,
    )
    longitude = forms.DecimalField(
        min_value=-180, max_value=180, max_digits=9, decimal_places=6,
        widget=forms.HiddenInput,
    )
    accuracy_m = forms.DecimalField(
        min_value=0, max_digits=8, decimal_places=2,
        widget=forms.HiddenInput,
    )
    photo = forms.ImageField(widget=forms.FileInput(attrs={
        "accept": "image/*", "capture": "environment", "class": INPUT_CLASS,
    }))

    def clean_photo(self):
        photo = self.cleaned_data["photo"]
        if photo.size > 10 * 1024 * 1024:
            raise ValidationError("Attendance photos must be 10 MB or smaller.")
        return photo


class MyProfileForm(forms.Form):
    first_name = forms.CharField(max_length=150, required=False, label="First name")
    last_name = forms.CharField(max_length=150, required=False, label="Last name")
    email = forms.EmailField(required=False)
    phone = forms.CharField(max_length=40, required=False, label="Mobile number")

    def __init__(self, *args, user, profile, **kwargs):
        super().__init__(*args, **kwargs)
        self.user = user
        self.profile = profile
        self.client_role = bool(profile.role_id and profile.role.slug == "client")
        self.fields["phone"].required = not self.client_role
        self.fields["phone"].help_text = "Optional for Client; required for all other roles."
        self.initial.update({
            "first_name": user.first_name,
            "last_name": user.last_name,
            "email": user.email,
            "phone": profile.phone,
        })
        for field in self.fields.values():
            field.widget.attrs["class"] = INPUT_CLASS

    def clean_phone(self):
        phone = self.cleaned_data.get("phone", "").strip()
        if not phone and not self.client_role:
            raise ValidationError("Enter a mobile number. This field is optional only for Client accounts.")
        return phone

    def save(self):
        self.user.first_name = self.cleaned_data["first_name"]
        self.user.last_name = self.cleaned_data["last_name"]
        self.user.email = self.cleaned_data["email"]
        self.user.save(update_fields=["first_name", "last_name", "email"])
        self.profile.phone = self.cleaned_data["phone"]
        self.profile.save(update_fields=["phone"])


class ReviewDecisionForm(forms.Form):
    DECISIONS = [("approve", "Approve"), ("return", "Request changes")]
    decision = forms.ChoiceField(choices=DECISIONS)
    comment = forms.CharField(
        required=False,
        max_length=1000,
        label="Review note",
        widget=forms.Textarea(attrs={"rows": 2, "placeholder": "Add a note for the submitter (optional)"}),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            field.widget.attrs["class"] = INPUT_CLASS

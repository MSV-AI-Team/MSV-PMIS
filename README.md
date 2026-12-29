# MSV PMIS

A Django starter app for the business management platform. It includes sign-in, role permissions, project membership isolation, personal profiles, project dashboards, tasks with optional file attachments, private documents, GPS and photo based project attendance, inspection observations and checklists, notifications, and a project summary CSV export. It does not include HR, leave management, general employee attendance, company holidays, or departments.

The app uses Django's built-in user and password system, SQLite for local setup, and PostgreSQL when configured. The interface uses local HTML and CSS.

## Run locally on Windows

From PowerShell in this folder:

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
Copy-Item .env.example .env
```

Edit `.env` and replace `DJANGO_SECRET_KEY` before using accounts beyond a local demo. The example uses SQLite. To use PostgreSQL, set `DB_ENGINE=postgresql` and fill in the database connection values.

Create the local database and an administrator:

```powershell
python manage.py migrate
python manage.py createsuperuser
python manage.py bootstrap_roles --assign-username admin
python manage.py runserver
```

Replace `admin` with the username created by `createsuperuser`. Open `http://127.0.0.1:8000/` to use the app and `/admin/` to configure company data.

## Database upgrades

When upgrading an existing database, migration `0002` removes the old leave, general attendance, company holiday, and department tables, plus HR-only fields from user profiles. Applying it deletes data stored in those tables and fields.

## Initial company setup

1. Sign in to `/admin/` with the Admin app role.
2. Edit company settings, add users under **Users**, and assign each user's profile role.
3. Create projects and assign active project memberships. Admin, Sub Admin, and Project Coordinator can be assigned to multiple projects. Every other role is limited to one active project. If an existing single-project role has multiple active assignments, project access is paused until Admin removes the extra assignments.
4. In **Projects**, enter each project's scope and salient issues, upload its layout diagram, and add one **Project stretches** inline row per stretch with its scope and physical and financial completion percentages.
5. Add inspection stages and checklist items under each project.
6. The assigned role controls which modules and actions are available.

The `bootstrap_roles` command creates these roles: Admin, Sub Admin, Office Manager, TL, Project Coordinator, RE, Sector Expert, Site Engineer, and Client. Existing role assignments are migrated as follows: System Admin to Admin, Management to Office Manager, Project Manager to TL, Engineer / Inspector to RE, and Employee to Site Engineer. Sub Admin and Project Coordinator are added without changing existing user accounts.

Admin has company-wide access and is the only role that can create users, assign roles, or assign projects. Sub Admin has Office Manager-equivalent project permissions across assigned projects but cannot manage users or project assignments. Project Coordinator can view assigned-project data and create tasks for lower roles in the hierarchy; other project data remains view-only. Sub Admin, Office Manager, and TL can add inspection stages and checklist items in their assigned projects. Only Admin and Sub Admin can download project data or open supported files in a separate tab; every other role uses in-app previews. No role, including Admin, can delete documents. Documents also prevent their owner or project from being deleted while the document exists. Client is view-only and has no attendance access. Only Admin and Office Manager can upload CVs under approval. Admin can view audit history for all projects; Office Managers and Sub Admins see events from assigned projects. Every other role has one active project assignment; an account with multiple active assignments is denied project access until Admin corrects it. Existing task, finance, attendance, and upload permissions otherwise follow their configured role permissions.

Task assignment follows the hierarchy: Admin → Sub Admin → Project Coordinator → TL / Office Manager → RE → Sector Expert → Site Engineer. Each role can assign only to lower roles; no role can assign a task to Admin. Project Coordinator can create tasks for TL, Office Manager, RE, Sector Expert, or Site Engineer. RA Bills can only be viewed, uploaded, and downloaded by Admin, Sub Admin, TL, Office Manager, and RE.

## Access and files

Project lists, project URLs, tasks, task attachments, inspections, documents and RA Bills, attendance photos, observation photos, and financial attachments are checked on the server. Only Admin has company-wide access; all other users are limited to active project assignments. Unsupported file types cannot be previewed by roles without download rights. Uploaded files and photos are returned through permission-checked views; the app does not map the media directory to public URLs.

Before production, set `DJANGO_DEBUG=false`, use a long random `DJANGO_SECRET_KEY`, set `DJANGO_ALLOWED_HOSTS` to explicit hostnames, configure `DJANGO_CSRF_TRUSTED_ORIGINS`, configure PostgreSQL, and serve the app through HTTPS. HTTPS redirection, secure session/CSRF cookies, HSTS, MIME sniffing protection, same-origin referrer policy, and frame denial are configured from the production settings. Set `DJANGO_TRUST_PROXY_SSL_HEADER=true` only when a trusted reverse proxy strips and sets `X-Forwarded-Proto`. Enable HSTS subdomain coverage or preload only after confirming every affected hostname is permanently HTTPS. The login form temporarily blocks an IP address after eight failed attempts in 15 minutes. Uploaded files have extension and size limits; PDFs and Office files also receive a basic file-signature check. Do not expose the local SQLite database or media directory through a public web server.

## Error handling and logs

Invalid requests, permission failures, missing pages or files, and unexpected server errors use a plain workspace error page. Unexpected view exceptions are written with tracebacks to the terminal and a rotating `business-app.log` file (5 MB per file, three backups), including when `DJANGO_DEBUG=true`. Local runs store logs in `logs/`.

Write requests that create or update business records run in database transactions so the record changes and audit rows are committed together. Missing private uploads return a not-found response, and simultaneous duplicate project-attendance submissions receive an already-recorded message.

## Reports, approvals, reminders, and mobile use

Project reports can be searched and filtered by status and date range. They show physical and financial completion, task totals, overdue tasks, inspections, and items awaiting review. CSV, Excel, and PDF exports use the same filters and remain limited to projects the signed-in user can access.

Documents uploaded through the workspace, new inspections, and non-admin task completion submissions enter a review queue. Admins, Sub Admins, Office Managers, and TLs can review documents within their project access; Admin uploads are automatically approved. Office Managers, TLs, and REs can review inspections and task completion within their project access. Submitters cannot approve their own submissions, and a returned item includes the reviewer's comment so it can be corrected and resubmitted. Existing records are treated as approved when the review fields are introduced.

In-app reminders are refreshed when a user opens the dashboard or notifications. Active users with attendance check-in permission receive a daily attendance reminder until they check in; checking in removes it. Other reminders flag overdue assigned tasks, notify task reviewers when a task is at least three days overdue, and flag reviews waiting at least two days; the DPR reminder remains. Run `python manage.py send_business_reminders` on a schedule to refresh reminders when nobody is signed in and email unread high-priority reminders. Configure `EMAIL_HOST`, `EMAIL_PORT`, `EMAIL_HOST_USER`, `EMAIL_HOST_PASSWORD`, `EMAIL_USE_TLS`, `DEFAULT_FROM_EMAIL`, and `BUSINESS_APP_URL` in the service environment first. A daily run refreshes the attendance reminder, prior-day attendance DPR reminder, overdue tasks, and reviews; use an hourly repeat if reminders should be checked more often.

Audit history is searchable by project, actor, action, record type, free text, and date. Admins see all audit events; Office Managers and Sub Admins see events tied to their assigned projects. Earlier audit events are associated with projects during migration when their source records still exist. Finance users can record estimates, quotations, expenses, and invoices, submit records for review, approve or return another user's submission, and mark approved expenses or invoices paid. Finance attachments use private, project-checked downloads.

The responsive interface includes a home-screen installable shell and an offline fallback page. The service worker caches static assets only; project data, private files, and changes made offline are not stored or synchronized later.

## Current scope

This is an MVP foundation, not a complete replacement for every module in the specification. CRM, detailed quotation line items, tax calculation, accounting integrations, and offline data entry/sync remain follow-on work. Project attendance records check-in and check-out times with GPS coordinates and a photo; browsers require location permission and a secure context such as HTTPS or localhost. Run the automated workflow and security tests with `python manage.py test business.tests`.

## Backups and restore

Run `python manage.py backup_workspace --destination "D:\MSV Business Backups"` to create a timestamped SQLite/PostgreSQL database backup, a ZIP of private media, and a JSON manifest containing SHA-256 checksums. SQLite backups are integrity-checked before they are finalized. The default output is `backups/`, which is excluded from version control. Keep backups outside the app machine when possible and protect them as confidential project data. Pause uploads and record writes while copying media so the database and file archive describe the same point in time. Compare each file's `Get-FileHash -Algorithm SHA256` result with the corresponding manifest value before restoring.

For SQLite, stop the app, verify the manifest checksums, replace `db.sqlite3` with the matching `business-db-*.sqlite3` file, and extract the matching media ZIP into `MEDIA_ROOT`. For PostgreSQL, restore the matching custom-format dump into a prepared database with `pg_restore --dbname=<database> <business-db-*.dump>`, then extract the media ZIP into `MEDIA_ROOT`. Test restores on a separate database and media directory before using them for recovery.

## Automated checks

Run the tests with `python manage.py test business.tests`. To review production security settings, run `python manage.py check --deploy` with `DJANGO_DEBUG=false` and the production environment variables configured.

import hashlib
import json
import logging
import os
import shutil
import sqlite3
import subprocess
import zipfile
from datetime import datetime, timezone
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import connections


logger = logging.getLogger("business")


class Command(BaseCommand):
    help = "Create a database backup and a ZIP archive of private uploaded files."

    def add_arguments(self, parser):
        parser.add_argument(
            "--destination",
            default=str(settings.BASE_DIR / "backups"),
            help="Directory in which to create the timestamped backup (default: BASE_DIR/backups).",
        )

    @staticmethod
    def _sha256(path):
        digest = hashlib.sha256()
        with path.open("rb") as source:
            for chunk in iter(lambda: source.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest()

    def handle(self, *args, **options):
        destination = Path(options["destination"]).expanduser().resolve()
        media_root = Path(settings.MEDIA_ROOT).resolve()
        if destination == media_root or media_root in destination.parents:
            raise CommandError("Backup destination must not be inside MEDIA_ROOT.")
        destination.mkdir(parents=True, exist_ok=True)

        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        database = connections["default"]
        if database.vendor not in {"sqlite", "postgresql"}:
            raise CommandError(f"Unsupported database vendor: {database.vendor}")
        database_suffix = "sqlite3" if database.vendor == "sqlite" else "dump"
        database_name = f"business-db-{stamp}.{database_suffix}"
        media_name = f"business-media-{stamp}.zip"
        manifest_name = f"business-backup-{stamp}.json"

        staged_paths = [
            destination / f".{database_name}.partial",
            destination / f".{media_name}.partial",
            destination / f".{manifest_name}.partial",
        ]
        final_paths = [destination / database_name, destination / media_name, destination / manifest_name]
        if any(path.exists() for path in final_paths + staged_paths):
            raise CommandError("A backup with this timestamp or an unfinished partial backup already exists.")
        staged_database, staged_media, staged_manifest = staged_paths
        try:
            self._backup_database(database, staged_database)
            file_count = self._backup_media(media_root, staged_media)

            manifest = {
                "created_at_utc": stamp,
                "database_vendor": database.vendor,
                "database_file": database_name,
                "database_sha256": self._sha256(staged_database),
                "media_archive": media_name,
                "media_sha256": self._sha256(staged_media),
                "media_file_count": file_count,
                "restore_notes": "See README.md, section Backups and restore.",
            }
            staged_manifest.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")

            for staged, final_path in zip(staged_paths, final_paths):
                os.replace(staged, final_path)
        finally:
            for staged in staged_paths:
                if staged.exists():
                    staged.unlink()

        self.stdout.write(self.style.SUCCESS(
            f"Backup created in {destination}: database, {file_count} media file(s), and manifest."
        ))
        logger.info("Workspace backup completed to %s (media files=%s).", destination, file_count)

    def _backup_database(self, database, target):
        if database.vendor == "sqlite":
            database.ensure_connection()
            backup_connection = sqlite3.connect(target)
            try:
                database.connection.backup(backup_connection)
            finally:
                backup_connection.close()
            verification = sqlite3.connect(target)
            try:
                result = verification.execute("PRAGMA integrity_check").fetchone()
            finally:
                verification.close()
            if not result or result[0] != "ok":
                raise CommandError("SQLite backup failed its integrity check.")
            return

        executable = shutil.which("pg_dump")
        if not executable:
            raise CommandError("pg_dump was not found. Install PostgreSQL client tools and retry.")
        config = database.settings_dict
        command = [executable, "--format=custom", "--file", str(target)]
        for option, key in (("--host", "HOST"), ("--port", "PORT"), ("--username", "USER"), ("--dbname", "NAME")):
            if config.get(key):
                command.extend([option, str(config[key])])
        environment = os.environ.copy()
        if config.get("PASSWORD"):
            environment["PGPASSWORD"] = str(config["PASSWORD"])
        subprocess.run(command, check=True, env=environment, capture_output=True, text=True)

    @staticmethod
    def _backup_media(media_root, target):
        count = 0
        with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED, allowZip64=True) as archive:
            if media_root.exists():
                for path in media_root.rglob("*"):
                    if path.is_file() and not path.is_symlink():
                        archive.write(path, path.relative_to(media_root).as_posix())
                        count += 1
        return count

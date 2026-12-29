"""Account-scoped backup serialization and non-destructive restore verification.

This module deliberately does not install a route or change source data. Its
restore primitive writes only to a schema-checked, pre-provisioned empty target
and never changes target authentication records. Callers must identify the
account's external state directories and reporting database, and provide a
reader for MySQL datasets.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import re
import sqlite3
import stat
import zipfile
import zlib
from uuid import UUID
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Optional
from urllib.parse import parse_qsl, urlsplit


FORMAT = "cliosight-account-backup"
FORMAT_VERSION = 2
DATABASE_FORMAT_VERSION = 3
ML_DATABASE_FORMAT_VERSION = 4
ML_FULL_FORMAT_VERSION = 5
DATABASE_FORMATS = frozenset((DATABASE_FORMAT_VERSION, ML_DATABASE_FORMAT_VERSION))
ML_FORMATS = frozenset((ML_DATABASE_FORMAT_VERSION, ML_FULL_FORMAT_VERSION))
MAX_ARCHIVE_BYTES = 512 * 1024 * 1024
MAX_MEMBER_BYTES = 256 * 1024 * 1024
MAX_MEMBERS = 10_000
MAX_DATABASE_EXPORT_BYTES = 50 * 1024 * 1024
MAX_DATABASE_EXPORT_DATASETS = 1000
_UNSPECIFIED = object()

_TABLES = {
    "datasets": ({"id", "owner_id", "name", "content"},
                 {"draft", "share_token", "allow_public_sql", "storage_backend",
                  "storage_key", "share_expires_at", "stress_demo_scoreboard"}),
    "report_links": ({"id", "owner_id", "name", "url"}, set()),
    "reports": ({"id", "owner_id", "name", "content"},
                {"source_dataset_id", "share_token", "allow_public_sql", "saved_sql",
                 "share_expires_at", "source_backend", "stress_run_id"}),
    "automation_configs": (
        {"id", "owner_id", "kind", "name", "config_json", "created_at", "updated_at"},
        {"enabled"},
    ),
    "notebooks": ({"id", "owner_id", "name", "content", "updated_at"}, set()),
    "hidden_demo_notebooks": ({"owner_id", "name"}, set()),
    "workflow_triggers": (
        {"id", "owner_id", "workflow_config_id", "name", "kind", "definition_json",
         "event_type", "email_address", "enabled", "next_run_at", "webhook_token",
         "webhook_secret", "created_at", "updated_at"}, set(),
    ),
    "automation_events": (
        {"id", "owner_id", "event_type", "source", "payload_json", "dedupe_key",
         "runs_queued", "created_at"}, {"archive_id", "archived_at", "archive_expires_at"},
    ),
    "automation_runs": (
        {"id", "owner_id", "workflow_config_id", "workflow_name", "trigger_id",
         "started_by", "event_id", "status", "definition_json", "inputs_json",
         "outputs_json", "steps_json", "error", "dedupe_key", "claimed_by",
         "queued_at", "started_at", "finished_at"}, {"control_action"},
    ),
    "row_summary_requests": (
        {"id", "owner_id", "source_json", "options_json", "table_json", "summaries_json",
         "status", "rows_total", "rows_done", "error", "model", "saved_json",
         "claimed_by", "created_at", "started_at", "finished_at"}, set(),
    ),
}
_REQUIRED_TABLES = frozenset(_TABLES)
_ML_TABLES = {
    "ml_models": ({"id", "owner_id", "kind", "model_json", "created_at"}, set()),
    "ml_jobs": ({"id", "owner_id", "operation", "payload_json", "status", "result_json",
                 "error", "claimed_by", "created_at", "started_at", "finished_at"}, set()),
}
_WORKFLOW_TABLES = {
    "runs": {
        "id", "request_key", "fingerprint", "status", "definition_json", "inputs_json",
        "outputs_json", "error", "created_at", "finished_at",
    },
    "steps": {
        "run_id", "code", "status", "attempts", "output_json", "error", "started_at",
        "finished_at",
    },
}
_OMIT_FIELDS = frozenset({
    "owner_id", "password_hash", "share_token", "webhook_token", "webhook_secret",
    "storage_key", "claimed_by",
})
_DATASET_KEY = re.compile(r"^[0-9a-f]{32}$")
_SAFE_RUN_ID = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
_SAFE_COMPONENT = re.compile(r"^[A-Za-z0-9_.-]{1,255}$")
_REPORTING_SCHEMA = (
    "CREATE TABLE a2a_reporting_tasks ("
    "task_id TEXT PRIMARY KEY, "
    "owner_id INTEGER NOT NULL CHECK (owner_id > 0), "
    "run_id TEXT NOT NULL, "
    "payload_json TEXT NOT NULL, "
    "artifact_text TEXT NOT NULL, "
    "created_at TEXT NOT NULL, "
    "UNIQUE (owner_id, run_id))"
)
_DATABASE_BACKUP_COVERAGE = {
    "application_account_rows": "included",
    "sqlite_dataset_tables": "included",
    "mysql_dataset_rows": "included_as_csv",
    "app_managed_notebooks": "included",
    "app_managed_automation": "included",
    "notebook_working_files": "not_included",
    "workflow_runner_state": "not_included",
    "a2a_reporting_history": "not_included",
    "mysql_schema_and_credentials": "not_included",
    "unregistered_mysql_schemas": "not_included",
    "prior_backup_artifacts": "not_included",
}


class BackupError(ValueError):
    """The account data cannot be backed up completely and safely."""


class BackupVerificationError(BackupError):
    """The archive is malformed, incomplete, or fails integrity checks."""


def build_account_database_backup(
    database_path: str | Path,
    owner_id: int,
    *,
    mysql_dataset_reader: Optional[Callable[[str], str]] = None,
    created_at: Optional[str] = None,
) -> bytes:
    """Build a restorable backup of one account's supported database state.

    This scope includes the account's application-database rows and the live
    SQLite/MySQL dataset contents. It explicitly marks separate notebook
    working files, WorkflowRunner state, and A2A reporting history as not
    included; it never represents those stores as absent.
    """
    if isinstance(owner_id, bool) or not isinstance(owner_id, int) or owner_id < 1:
        raise BackupError("owner_id must be a positive integer.")
    db_path = Path(database_path)
    if db_path.is_symlink() or not db_path.is_file():
        raise BackupError("The application database must be an existing regular file.")

    entries: dict[str, bytes] = {}
    connection = _open_readonly(db_path)
    try:
        connection.execute("BEGIN")
        _check_integrity(connection)
        document, backend_counts = _collect_account(
            connection, owner_id, entries, mysql_dataset_reader
        )
    except sqlite3.Error as exc:
        raise BackupError("Could not read the application database consistently.") from exc
    finally:
        connection.close()

    document.update(
        a2a_reporting=None,
        workflow_state=None,
        notebook_work_files=None,
    )
    _check_archive_limits(entries)
    timestamp = _backup_timestamp(created_at)
    entries["account.json"] = json.dumps(
        document, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")
    _check_archive_limits(entries)
    version = ML_DATABASE_FORMAT_VERSION if "ml_models" in document else DATABASE_FORMAT_VERSION
    manifest = _account_backup_manifest(
        entries, timestamp, backend_counts, version,
        scope="registered_account_database_data", coverage=_DATABASE_BACKUP_COVERAGE,
    )
    return _zip_account_backup(entries, manifest)


def build_database_export(database_path, owner_id, backend, *, mysql_dataset_reader=None):
    """Export one account's live dataset tables as a bounded CSV ZIP."""
    if type(owner_id) is not int or owner_id < 1:
        raise BackupError("owner_id must be a positive integer.")
    if backend not in ("sqlite", "mysql"):
        raise BackupError("Unsupported database type.")
    path = Path(database_path)
    if path.is_symlink() or not path.is_file():
        raise BackupError("The application database must be an existing regular file.")

    connection = _open_readonly(path)
    try:
        connection.execute("BEGIN")
        datasets = connection.execute(
            "SELECT id, name FROM datasets WHERE owner_id=? AND storage_backend=? ORDER BY id",
            (owner_id, backend),
        ).fetchall()
        if not datasets:
            raise BackupError("No datasets exist for this database type.")
        if len(datasets) > MAX_DATABASE_EXPORT_DATASETS:
            raise BackupError("Too many datasets for a single database export.")

        output = io.BytesIO()
        manifest = {"format": "cliosight-database-csv-export", "version": 1,
                    "database": backend, "datasets": []}
        total_size = 0
        with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for item in datasets:
                dataset_id = item["id"]
                if type(dataset_id) is not int or dataset_id < 1 or not isinstance(item["name"], str):
                    raise BackupError("Invalid dataset metadata.")
                if backend == "sqlite":
                    content = _csv_from_sqlite(connection, f"dataset_{dataset_id}")
                else:
                    key = _get_mysql_key(connection, dataset_id, owner_id)
                    if connection.execute(
                        "SELECT 1 FROM datasets WHERE storage_backend='mysql' "
                        "AND storage_key=? AND id != ? LIMIT 1", (key, dataset_id)
                    ).fetchone():
                        raise BackupError("A MySQL dataset storage key is shared.")
                    if mysql_dataset_reader is None:
                        raise BackupError("A MySQL dataset reader is required.")
                    content = mysql_dataset_reader(key)
                raw = _encode_csv(content, "dataset")
                total_size += len(raw)
                if total_size > MAX_DATABASE_EXPORT_BYTES:
                    raise BackupError("Database export exceeds the 50 MiB data limit.")
                filename = f"datasets/{dataset_id}.csv"
                archive.writestr(filename, raw)
                manifest["datasets"].append({"name": item["name"], "file": filename})
            archive.writestr("manifest.json", json.dumps(
                manifest, ensure_ascii=False, sort_keys=True, indent=2
            ).encode("utf-8"))
        if output.tell() > MAX_DATABASE_EXPORT_BYTES:
            raise BackupError("Database export exceeds the 50 MiB archive limit.")
        return output.getvalue()
    except sqlite3.Error as exc:
        raise BackupError("Could not read the database export consistently.") from exc
    finally:
        connection.close()


def build_account_backup(
    database_path: str | Path,
    owner_id: int,
    *,
    mysql_dataset_reader: Optional[Callable[[str], str]] = None,
    notebook_work_dir=_UNSPECIFIED,
    workflow_state_dir=_UNSPECIFIED,
    a2a_reporting_database_path=_UNSPECIFIED,
    created_at: Optional[str] = None,
) -> bytes:
    """Build an account-only ZIP archive of the declared stores.

    ``notebook_work_dir`` and ``workflow_state_dir`` must be explicitly supplied:
    use ``None`` only after confirming that the account has no such external
    state. ``mysql_dataset_reader`` receives only a validated storage key; its
    caller is responsible for connecting to that dataset's private MySQL schema.
    ``a2a_reporting_database_path`` must explicitly identify the separately
    configured reporting database, or be None after confirming its absence.
    These stores do not share a coordinated point-in-time snapshot.
    """
    if isinstance(owner_id, bool) or not isinstance(owner_id, int) or owner_id < 1:
        raise BackupError("owner_id must be a positive integer.")
    if notebook_work_dir is _UNSPECIFIED or workflow_state_dir is _UNSPECIFIED:
        raise BackupError(
            "Explicitly identify the account's notebook work and workflow state directories "
            "(pass None only when confirmed absent)."
        )
    if a2a_reporting_database_path is _UNSPECIFIED:
        raise BackupError(
            "Explicitly identify the A2A reporting database "
            "(pass None only when confirmed absent)."
        )

    db_path = Path(database_path)
    if db_path.is_symlink() or not db_path.is_file():
        raise BackupError("The application database must be an existing regular file.")

    entries: dict[str, bytes] = {}
    connection = _open_readonly(db_path)
    try:
        connection.execute("BEGIN")
        _check_integrity(connection)
        document, backend_counts = _collect_account(
            connection, owner_id, entries, mysql_dataset_reader
        )
    except sqlite3.Error as exc:
        raise BackupError("Could not read the application database consistently.") from exc
    finally:
        connection.close()

    document["a2a_reporting"] = read_a2a_reporting(
        a2a_reporting_database_path, db_path, owner_id
    )
    document["workflow_state"] = _collect_workflow_state(workflow_state_dir, entries)
    document["notebook_work_files"] = _collect_directory(
        notebook_work_dir, entries, "notebook_work"
    )
    _check_archive_limits(entries)

    timestamp = _backup_timestamp(created_at)
    account_json = json.dumps(
        document, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")
    entries["account.json"] = account_json
    _check_archive_limits(entries)
    version = ML_FULL_FORMAT_VERSION if "ml_models" in document else FORMAT_VERSION
    manifest = _account_backup_manifest(
        entries, timestamp, backend_counts, version,
        a2a_reporting=_reporting_summary(document["a2a_reporting"]),
    )
    return _zip_account_backup(entries, manifest)


def _backup_timestamp(created_at: Optional[str]) -> str:
    try:
        timestamp = (
            datetime.now(timezone.utc).replace(microsecond=0).isoformat()
            if created_at is None else created_at
        )
        parsed = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            raise ValueError
    except (AttributeError, TypeError, ValueError) as exc:
        raise BackupError("created_at must be an ISO-8601 timestamp with a timezone.") from exc
    return timestamp


def _account_backup_manifest(entries, created_at, backend_counts, version, **extra):
    return {
        "format": FORMAT,
        "format_version": version,
        "created_at": created_at,
        "complete": True,
        "dataset_backends": backend_counts,
        "omitted_fields": sorted(_OMIT_FIELDS),
        "restore_defaults": {
            "public_sharing": "disabled",
            "automation": "disabled",
            "mysql_storage_keys": "regenerate",
            "webhook_credentials": "regenerate",
        },
        "entries": {
            name: {"size_bytes": len(content), "sha256": hashlib.sha256(content).hexdigest()}
            for name, content in sorted(entries.items())
        },
        **extra,
    }


def _zip_account_backup(entries, manifest) -> bytes:
    manifest_bytes = json.dumps(
        manifest, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")
    output = io.BytesIO()
    try:
        with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("manifest.json", manifest_bytes)
            for name, content in entries.items():
                archive.writestr(name, content)
    except (OSError, zipfile.BadZipFile) as exc:
        raise BackupError("Could not encode the backup archive.") from exc
    result = output.getvalue()
    if len(result) > MAX_ARCHIVE_BYTES:
        raise BackupError("Backup archive exceeds the 512 MiB limit.")
    return result


def verify_account_backup(payload: bytes) -> dict:
    """Verify archive structure, hashes, account references, and data assets.

    This is a read-only restore preflight. It never writes to a database or
    filesystem and does not claim that a live restore has been performed.
    """
    if not isinstance(payload, bytes) or len(payload) > MAX_ARCHIVE_BYTES:
        raise BackupVerificationError("Backup must be bytes no larger than 512 MiB.")
    try:
        archive = zipfile.ZipFile(io.BytesIO(payload), "r")
    except (OSError, zipfile.BadZipFile) as exc:
        raise BackupVerificationError("Backup is not a valid ZIP archive.") from exc

    with archive:
        infos = archive.infolist()
        if len(infos) > MAX_MEMBERS or len({item.filename for item in infos}) != len(infos):
            raise BackupVerificationError("Archive has too many or duplicate entries.")
        files = {}
        uncompressed_total = 0
        for info in infos:
            _validate_archive_name(info.filename)
            if info.is_dir() or info.flag_bits & 0x1:
                raise BackupVerificationError("Directories and encrypted entries are unsupported.")
            mode = (info.external_attr >> 16) & 0xFFFF
            if stat.S_ISLNK(mode):
                raise BackupVerificationError("Symbolic links are not allowed in a backup.")
            if info.file_size > MAX_MEMBER_BYTES:
                raise BackupVerificationError("An archive entry exceeds the 256 MiB limit.")
            uncompressed_total += info.file_size
            if uncompressed_total > MAX_ARCHIVE_BYTES:
                raise BackupVerificationError("Uncompressed archive exceeds the 512 MiB limit.")
            try:
                files[info.filename] = archive.read(info)
            except (zipfile.BadZipFile, zlib.error, EOFError, RuntimeError) as exc:
                raise BackupVerificationError("ZIP entry could not be read safely.") from exc
        if "manifest.json" not in files:
            raise BackupVerificationError("Backup manifest is missing.")
        try:
            manifest = json.loads(files["manifest.json"].decode("utf-8"))
        except (UnicodeDecodeError, ValueError, RecursionError) as exc:
            raise BackupVerificationError("Backup manifest is invalid JSON.") from exc
        if (not isinstance(manifest, dict) or manifest.get("format") != FORMAT
                or type(manifest.get("format_version")) is not int
                or manifest.get("format_version") not in
                   (1, FORMAT_VERSION, DATABASE_FORMAT_VERSION, ML_DATABASE_FORMAT_VERSION, ML_FULL_FORMAT_VERSION)
                or manifest.get("complete") is not True):
            raise BackupVerificationError("Unsupported or incomplete account backup.")
        _validate_timestamp(manifest.get("created_at"))
        _validate_manifest_entries(manifest, files)
        try:
            if archive.testzip() is not None:
                raise BackupVerificationError("ZIP checksum validation failed.")
        except (zipfile.BadZipFile, zlib.error, EOFError, RuntimeError) as exc:
            raise BackupVerificationError("ZIP checksum validation failed.") from exc

    try:
        document = json.loads(files["account.json"].decode("utf-8"))
    except (KeyError, UnicodeDecodeError, ValueError, RecursionError) as exc:
        raise BackupVerificationError("Account records are missing or invalid.") from exc
    _validate_document(document, files, manifest)
    return {
        "valid": True,
        "complete": True,
        "format_version": manifest["format_version"],
        "scope": manifest.get("scope", "account"),
        "coverage": manifest.get("coverage"),
        "created_at": manifest["created_at"],
        "datasets": len(document["datasets"]),
        "reports": len(document["reports"]),
        "notebooks": len(document["notebooks"]),
        "workflow_triggers": len(document["workflow_triggers"]),
        "automation_events": len(document["automation_events"]),
        "automation_runs": len(document["automation_runs"]),
        "row_summary_requests": len(document["row_summary_requests"]),
        "ml_models": len(document.get("ml_models", [])),
        "ml_jobs": len(document.get("ml_jobs", [])),
        "workflow_artifacts": (
            0 if manifest["format_version"] in DATABASE_FORMATS
            else len(document["workflow_state"]["artifacts"])
        ),
        "notebook_work_files": (
            0 if manifest["format_version"] in DATABASE_FORMATS
            else len(document["notebook_work_files"])
        ),
        "a2a_reporting": (
            _reporting_summary(document["a2a_reporting"])
            if manifest["format_version"] in (FORMAT_VERSION, ML_FULL_FORMAT_VERSION) else None
        ),
        "restore_supported": (
            manifest["format_version"] in DATABASE_FORMATS
            or (
                not document["workflow_state"]["present"]
                and not document["workflow_state"]["artifacts"]
                and not document["notebook_work_files"]
                and not (
                    manifest["format_version"] in (FORMAT_VERSION, ML_FULL_FORMAT_VERSION)
                    and document["a2a_reporting"]["present"]
                )
            )
        ),
        "restore_performed": False,
    }


def restore_account_backup_to_empty_target(
    payload: bytes,
    target_database_path: str | Path,
    target_owner_id: int,
) -> dict:
    """Restore supported app-database state to one pre-provisioned empty account.

    The target database must already be initialized with the supported Cliosight
    schema and contain exactly one account row. That row's authentication data is
    never read or changed. External notebook working copies and WorkflowRunner
    state and present reporting databases are rejected because a multi-store
    atomic restore is not implemented.
    MySQL dataset CSVs are recreated as SQLite datasets in the target.
    """
    report = verify_account_backup(payload)
    if report["workflow_artifacts"] or report["notebook_work_files"]:
        raise BackupError(
            "Restore with external workflow artifacts or notebook working files is unsupported."
        )
    with zipfile.ZipFile(io.BytesIO(payload), "r") as archive:
        document = json.loads(archive.read("account.json").decode("utf-8"))
        files = {name: archive.read(name) for name in archive.namelist()
                 if name != "manifest.json"}
    if report["format_version"] not in DATABASE_FORMATS:
        if document["workflow_state"]["present"]:
            raise BackupError("Restore of separate WorkflowRunner state is unsupported.")
        if document.get("a2a_reporting", {}).get("present"):
            raise BackupError("Restore of separate A2A reporting history is unsupported.")
    mysql_count = sum(item["storage_backend"] == "mysql" for item in document["datasets"])

    if isinstance(target_owner_id, bool) or not isinstance(target_owner_id, int) or target_owner_id < 1:
        raise BackupError("target_owner_id must be a positive integer.")
    target = Path(target_database_path)
    if target.is_symlink() or not target.is_file():
        raise BackupError("Restore target must be an existing regular SQLite database.")

    connection = sqlite3.connect(target)
    connection.row_factory = sqlite3.Row
    try:
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("BEGIN IMMEDIATE")
        _check_integrity(connection)
        _check_empty_target(connection, target_owner_id)
        now = datetime.now(timezone.utc).replace(microsecond=0).isoformat()

        dataset_values = {}
        for item in document["datasets"]:
            record = dict(item)
            stored = files[record.pop("stored_content_file")]
            live = files[record.pop("live_content_file")]
            draft_name = record.pop("draft_file", None)
            record["content"] = stored.decode("utf-8")
            record["draft"] = files[draft_name].decode("utf-8") if draft_name else None
            record["storage_backend"] = "sqlite"
            record["storage_key"] = None
            record["share_token"] = None
            record["allow_public_sql"] = 0
            record["share_expires_at"] = None
            dataset_values[record["id"]] = (parse_dataset_csv(live), record)

        for table in (
            "datasets", "report_links", "reports", "automation_configs", "notebooks",
            "hidden_demo_notebooks", "workflow_triggers", "automation_events",
            "automation_runs", "row_summary_requests", "ml_models", "ml_jobs",
        ):
            for source_row in document.get(table, []):
                row = dict(source_row)
                if table == "datasets":
                    row = dataset_values[row["id"]][1]
                elif table == "notebooks":
                    row["content"] = files[row.pop("content_file")]
                elif (table == "reports" and row.get("source_dataset_id") is not None
                      and "source_backend" in _table_columns(connection, table)):
                    row["source_backend"] = "sqlite"
                if "owner_id" in _table_columns(connection, table):
                    row["owner_id"] = target_owner_id
                if table in {"datasets", "reports"}:
                    row["share_token"] = None
                    row["allow_public_sql"] = 0
                    row["share_expires_at"] = None
                if table == "automation_configs":
                    row["enabled"] = 0
                if table == "workflow_triggers":
                    row.update(enabled=0, next_run_at=None, webhook_token=None, webhook_secret=None)
                if table == "automation_runs":
                    row.update(claimed_by=None, control_action=None)
                    _cancel_active_row(row, now)
                if table == "row_summary_requests":
                    row["claimed_by"] = None
                    _cancel_active_row(row, now)
                if table == "ml_jobs":
                    row["claimed_by"] = None
                    if row["status"] in {"queued", "running"}:
                        row.update(status="failed", payload_json="{}", result_json=None,
                                   finished_at=now,
                                   error="Interrupted by restore; submit a new job if needed.")
                _insert_supported_row(connection, table, row)
                if table == "datasets":
                    _create_dataset_table(connection, row["id"], dataset_values[row["id"]][0])

        _check_integrity(connection)
        if connection.execute("PRAGMA foreign_key_check").fetchone() is not None:
            raise BackupError("Restored target failed its foreign-key integrity check.")
        connection.commit()
    except Exception as exc:
        connection.rollback()
        if isinstance(exc, sqlite3.Error):
            raise BackupError("Restore failed; target transaction was rolled back.") from exc
        raise
    finally:
        connection.close()

    return {
        "valid": True,
        "complete": True,
        "restore_performed": True,
        "target_owner_id": target_owner_id,
        "datasets": report["datasets"],
        "reports": report["reports"],
        "notebooks": report["notebooks"],
        "workflow_triggers": report["workflow_triggers"],
        "automation_events": report["automation_events"],
        "automation_runs": report["automation_runs"],
        "row_summary_requests": report["row_summary_requests"],
        "ml_models": report["ml_models"],
        "ml_jobs": report["ml_jobs"],
        "mysql_datasets_recreated_as_sqlite": mysql_count,
        "active_automation_work_cancelled": True,
        "external_state_restored": False,
        "coverage": report["coverage"],
    }


def _open_readonly(path: Path) -> sqlite3.Connection:
    uri = path.resolve().as_uri() + "?mode=ro"
    connection = sqlite3.connect(uri, uri=True)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA query_only = ON")
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


def _check_empty_target(connection: sqlite3.Connection, owner_id: int) -> None:
    _check_supported_schema_objects(connection)
    table_names = {
        row[0] for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        )
    }
    unknown = table_names - set(_TABLES) - set(_ML_TABLES) - {"users"}
    if unknown:
        raise BackupError("Restore target has unsupported tables and is not empty.")
    missing = _REQUIRED_TABLES - table_names
    if missing:
        raise BackupError("Restore target is not initialized with the supported Cliosight schema.")
    user_columns = _table_columns(connection, "users")
    if not {"id", "username", "password_hash"} <= user_columns:
        raise BackupError("Restore target users table has an unsupported schema.")
    users = connection.execute("SELECT id FROM users").fetchall()
    if len(users) != 1 or users[0]["id"] != owner_id:
        raise BackupError(
            "Restore target must contain exactly the pre-provisioned target account and no others."
        )
    present_ml = table_names & set(_ML_TABLES)
    if present_ml and present_ml != set(_ML_TABLES):
        raise BackupError("Restore target has an incomplete ML schema.")
    for table, (required, optional) in {**_TABLES, **{k: _ML_TABLES[k] for k in present_ml}}.items():
        columns = _table_columns(connection, table)
        if not required <= columns or columns - required - optional:
            raise BackupError(f"Restore target has an unsupported schema for {table!r}.")
        if connection.execute(f"SELECT 1 FROM {_quote_identifier(table)} LIMIT 1").fetchone():
            raise BackupError("Restore target contains account data and is not empty.")
    dataset_tables = [
        row[0] for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        ) if re.fullmatch(r"dataset_[1-9][0-9]*", row[0])
    ]
    if dataset_tables:
        raise BackupError("Restore target contains SQLite dataset tables and is not empty.")


def _insert_supported_row(connection: sqlite3.Connection, table: str, values: dict) -> None:
    columns = _table_columns(connection, table)
    if not set(values) <= columns:
        raise BackupError(f"Restore row for {table!r} contains unsupported fields.")
    required, _ = {**_TABLES, **_ML_TABLES}[table]
    required = required - {"owner_id"}
    if not required <= set(values):
        raise BackupError(f"Restore row for {table!r} is missing required fields.")
    names = sorted(values)
    placeholders = ", ".join("?" for _ in names)
    quoted = ", ".join(_quote_identifier(name) for name in names)
    connection.execute(
        f"INSERT INTO {_quote_identifier(table)} ({quoted}) VALUES ({placeholders})",
        [values[name] for name in names],
    )


def _cancel_active_row(row: dict, now: str) -> None:
    if row.get("status") in {"queued", "running"}:
        row["status"] = "cancelled"
        row["finished_at"] = now
        row["error"] = "Cancelled during restore; review and requeue manually if needed."


def parse_dataset_csv(content: bytes) -> tuple[list[str], list[list[str]]]:
    """Validate a dataset CSV and return its headers and rows."""
    try:
        rows = list(csv.reader(io.StringIO(content.decode("utf-8"), newline=""), strict=True))
    except (UnicodeDecodeError, csv.Error) as exc:
        raise BackupError("Dataset CSV failed parsing.") from exc
    if (not rows or not rows[0] or len(rows[0]) > 200
            or any(not name.strip() or "\x00" in name for name in rows[0])
            or len({name.casefold() for name in rows[0]}) != len(rows[0])
            or any(len(row) != len(rows[0]) for row in rows[1:])):
        raise BackupError("Dataset CSV has headers or rows unsupported by Cliosight.")
    return rows[0], rows[1:]


def _create_dataset_table(
    connection: sqlite3.Connection,
    dataset_id: int,
    table_data: tuple[list[str], list[list[str]]],
) -> None:
    headers, rows = table_data
    table = f"dataset_{dataset_id}"
    if not re.fullmatch(r"dataset_[1-9][0-9]*", table):
        raise BackupError("Dataset ID is invalid for a SQLite table.")
    columns = ", ".join(f"{_quote_identifier(name)} TEXT" for name in headers)
    connection.execute(f"CREATE TABLE {_quote_identifier(table)} ({columns})")
    if rows:
        placeholders = ", ".join("?" for _ in headers)
        connection.executemany(
            f"INSERT INTO {_quote_identifier(table)} VALUES ({placeholders})", rows
        )


def _check_integrity(connection: sqlite3.Connection) -> None:
    result = connection.execute("PRAGMA quick_check").fetchone()
    if not result or result[0] != "ok":
        raise BackupError("Application SQLite integrity check failed.")
    if connection.execute("PRAGMA foreign_key_check").fetchone() is not None:
        raise BackupError("Application SQLite foreign-key integrity check failed.")


def _reporting_summary(state: dict) -> dict:
    return {"present": state["present"], "task_count": len(state["tasks"])}


def _validate_reporting_state(state: object) -> None:
    from a2a_reporting import MAX_TASKS_PER_OWNER, validate_metrics

    if (not isinstance(state, dict) or set(state) != {"present", "tasks"}
            or type(state["present"]) is not bool
            or not isinstance(state["tasks"], list)
            or len(state["tasks"]) > MAX_TASKS_PER_OWNER
            or (not state["present"] and state["tasks"])):
        raise BackupVerificationError("Invalid A2A reporting state.")
    task_ids, run_ids = set(), set()
    for task in state["tasks"]:
        if (not isinstance(task, dict)
                or set(task) != {
                    "task_id", "run_id", "payload_json", "artifact_text", "created_at"
                }
                or not all(isinstance(value, str) for value in task.values())):
            raise BackupVerificationError("Invalid A2A reporting task fields.")
        try:
            if str(UUID(task["task_id"])) != task["task_id"]:
                raise ValueError
            payload = json.loads(task["payload_json"])
            validate_metrics(payload)
            if task["payload_json"] != json.dumps(
                payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
                allow_nan=False,
            ):
                raise ValueError
        except (ValueError, TypeError, RecursionError) as exc:
            raise BackupVerificationError("Invalid A2A reporting task payload or ID.") from exc
        _validate_timestamp(task["created_at"])
        if (task["run_id"] != payload["run_id"]
                or task["task_id"] in task_ids or task["run_id"] in run_ids
                or not task["artifact_text"]):
            raise BackupVerificationError("Invalid or duplicate A2A reporting task.")
        task_ids.add(task["task_id"])
        run_ids.add(task["run_id"])


def read_a2a_reporting(database_path, app_path: Path, owner_id: int) -> dict:
    """Read and validate one account's reporting history from a separate database."""
    state = {"present": database_path is not None, "tasks": []}
    if database_path is None:
        return state
    path = Path(database_path)
    if (any(part.is_symlink() for part in (path, *path.parents))
            or not path.is_file() or path.samefile(app_path)):
        raise BackupError("A2A reporting database must be a separate existing regular file.")
    connection = None
    try:
        connection = _open_readonly(path)
        connection.execute("BEGIN")
        # The first read pins the WAL/rollback snapshot for schema and rows alike.
        objects = connection.execute(
            "SELECT type, name, sql FROM sqlite_master ORDER BY type, name"
        ).fetchall()
        tables = [row for row in objects if row["type"] == "table"]
        if (len(tables) != 1 or tables[0]["name"] != "a2a_reporting_tasks"
                or re.sub(r"\s+", "", tables[0]["sql"]).lower()
                != re.sub(r"\s+", "", _REPORTING_SCHEMA).lower()
                or any(row["type"] != "table" and not (
                    row["type"] == "index" and row["sql"] is None
                ) for row in objects)):
            raise BackupError("Unsupported A2A reporting database schema.")
        _check_integrity(connection)
        if connection.execute(
            "SELECT 1 FROM a2a_reporting_tasks "
            "WHERE typeof(owner_id) != 'integer' OR owner_id <= 0 LIMIT 1"
        ).fetchone():
            raise BackupError("Invalid A2A reporting owner identity.")
        state["tasks"] = [
            dict(row) for row in connection.execute(
                "SELECT task_id, run_id, payload_json, artifact_text, created_at "
                "FROM a2a_reporting_tasks WHERE owner_id = ? ORDER BY task_id",
                (owner_id,),
            )
        ]
        _validate_reporting_state(state)
    except sqlite3.Error as exc:
        raise BackupError("Could not read the A2A reporting database consistently.") from exc
    finally:
        if connection is not None:
            connection.close()
    return state


def _check_supported_schema_objects(connection: sqlite3.Connection) -> None:
    unsupported = connection.execute(
        "SELECT type, name FROM sqlite_master "
        "WHERE type IN ('view', 'trigger') AND name NOT LIKE 'sqlite_%' ORDER BY type, name"
    ).fetchall()
    if unsupported:
        names = ", ".join(f"{row['type']} {row['name']}" for row in unsupported)
        raise BackupError(f"Unsupported SQLite schema objects: {names}.")


def _table_columns(connection: sqlite3.Connection, table: str) -> set[str]:
    return {row["name"] for row in connection.execute(f'PRAGMA table_info("{table}")')}


def _collect_account(connection, owner_id: int, entries: dict, mysql_reader):
    _check_supported_schema_objects(connection)
    table_names = {
        row[0] for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        )
    }
    unknown_tables = {
        table for table in table_names - set(_TABLES) - set(_ML_TABLES) - {"users"}
        if not re.fullmatch(r"dataset_[1-9][0-9]*", table)
    }
    if unknown_tables:
        raise BackupError(
            "Unsupported SQLite table(s): " + ", ".join(sorted(unknown_tables))
        )
    missing = _REQUIRED_TABLES - table_names
    if missing:
        raise BackupError("Application database is missing supported account tables: "
                          + ", ".join(sorted(missing)))
    user_columns = _table_columns(connection, "users")
    if not {"id", "username", "password_hash"} <= user_columns:
        raise BackupError("Unsupported users table schema.")
    account = connection.execute("SELECT id FROM users WHERE id = ?", (owner_id,)).fetchone()
    if account is None:
        raise BackupError("The requested account does not exist.")

    present_ml = table_names & set(_ML_TABLES)
    if present_ml and present_ml != set(_ML_TABLES):
        raise BackupError("Application database has an incomplete ML schema.")
    rows_by_table = {}
    for table, (required, optional) in {**_TABLES, **{k: _ML_TABLES[k] for k in present_ml}}.items():
        columns = _table_columns(connection, table)
        if not required <= columns or columns - required - optional:
            raise BackupError(f"Unsupported schema for account table {table!r}.")
        selected = sorted(columns)
        query = f'SELECT {", ".join(_quote_identifier(item) for item in selected)} FROM {_quote_identifier(table)}'
        if "owner_id" in columns:
            records = connection.execute(query + " WHERE owner_id = ? ORDER BY rowid", (owner_id,))
        else:
            records = connection.execute(query + " WHERE owner_id = ? ORDER BY name", (owner_id,))
        rows_by_table[table] = [
            {key: value for key, value in dict(row).items() if key not in _OMIT_FIELDS}
            for row in records.fetchall()
        ]

    datasets = rows_by_table["datasets"]
    dataset_ids = {row["id"] for row in datasets}
    backend_counts = {"sqlite": 0, "mysql": 0}
    for item in datasets:
        backend = item.get("storage_backend", "sqlite")
        if backend not in backend_counts:
            raise BackupError(f"Unsupported dataset backend {backend!r}.")
        backend_counts[backend] += 1
        item["storage_backend"] = backend
        item["stored_content_file"] = f"datasets/{item['id']}.stored.csv"
        entries[item["stored_content_file"]] = _encode_csv(item["content"], "stored dataset")
        item.pop("content", None)
        item["live_content_file"] = f"datasets/{item['id']}.csv"
        if backend == "sqlite":
            table = f"dataset_{item['id']}"
            if not re.fullmatch(r"dataset_[1-9][0-9]*", table):
                raise BackupError("Invalid SQLite dataset table name.")
            if not connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
            ).fetchone():
                raise BackupError(f"SQLite dataset table {table!r} is missing.")
            live = _csv_from_sqlite(connection, table, require_text=True)
        else:
            key = _get_mysql_key(connection, item["id"], owner_id)
            if mysql_reader is None:
                raise BackupError("MySQL-backed datasets exist, but no MySQL dataset reader was provided.")
            try:
                live = mysql_reader(key)
            except Exception as exc:
                raise BackupError(f"Could not read MySQL dataset {item['id']}.") from exc
            if not isinstance(live, str):
                raise BackupError(f"MySQL dataset reader returned invalid content for {item['id']}.")
        entries[item["live_content_file"]] = _encode_csv(live, "live dataset")
        if "draft" in item and item["draft"] is not None:
            item["draft_file"] = f"datasets/{item['id']}.draft.csv"
            entries[item["draft_file"]] = _encode_csv(item.pop("draft"), "dataset draft")
        else:
            item.pop("draft", None)
        item.pop("storage_key", None)

    for report in rows_by_table["reports"]:
        if report.get("source_dataset_id") not in dataset_ids:
            report["source_dataset_id"] = None
        report["allow_public_sql"] = 0
        report["share_expires_at"] = None
    for dataset in datasets:
        dataset["allow_public_sql"] = 0
        dataset["share_expires_at"] = None
    for config in rows_by_table["automation_configs"]:
        config["enabled"] = 0
    for trigger in rows_by_table["workflow_triggers"]:
        trigger["enabled"] = 0
        trigger["next_run_at"] = None
    for run in rows_by_table["automation_runs"]:
        if "control_action" in run:
            run["control_action"] = None
    for link in rows_by_table["report_links"]:
        _reject_sensitive_url(link["url"])
    config_ids = {row["id"] for row in rows_by_table["automation_configs"]}
    trigger_ids = {row["id"] for row in rows_by_table["workflow_triggers"]}
    event_ids = {row["id"] for row in rows_by_table["automation_events"]}
    for trigger in rows_by_table["workflow_triggers"]:
        if trigger["workflow_config_id"] not in config_ids:
            raise BackupError("A workflow trigger references a config outside this account.")
    for run in rows_by_table["automation_runs"]:
        for column, valid_ids in (
            ("workflow_config_id", config_ids),
            ("trigger_id", trigger_ids),
            ("event_id", event_ids),
        ):
            reference = run.get(column)
            if reference is not None and reference not in valid_ids:
                raise BackupError(f"An automation run references another account's {column}.")
    for notebook in rows_by_table["notebooks"]:
        path = f"notebooks/{notebook['id']}.ipynb"
        content = notebook.pop("content")
        if not isinstance(content, bytes):
            raise BackupError("Notebook content is not stored as a binary value.")
        entries[path] = content
        notebook["content_file"] = path

    document = {table: rows for table, rows in rows_by_table.items()}
    return document, backend_counts


def _get_mysql_key(connection, dataset_id: int, owner_id: int) -> str:
    row = connection.execute(
        "SELECT storage_key FROM datasets WHERE id=? AND owner_id=?", (dataset_id, owner_id)
    ).fetchone()
    key = row["storage_key"] if row is not None else None
    if not isinstance(key, str) or not _DATASET_KEY.fullmatch(key):
        raise BackupError(f"MySQL dataset {dataset_id} has an invalid storage key.")
    return key


def _csv_from_sqlite(connection: sqlite3.Connection, table: str, *, require_text=False) -> str:
    columns = [row["name"] for row in connection.execute(
        f"PRAGMA table_info({_quote_identifier(table)})"
    )]
    if not columns:
        raise BackupError(f"SQLite dataset {table!r} has no columns.")
    cursor = connection.execute(f"SELECT * FROM {_quote_identifier(table)}")
    output = io.StringIO(newline="")
    writer = csv.writer(output, lineterminator="\n")
    writer.writerow(columns)
    for row in cursor:
        if require_text and any(not isinstance(value, str) for value in row):
            raise BackupError(
                f"SQLite dataset {table!r} contains NULL or non-text values that cannot be restored from CSV."
            )
        writer.writerow(row)
    return output.getvalue()


def _encode_csv(content: str, label: str) -> bytes:
    if not isinstance(content, str):
        raise BackupError(f"{label} is not text.")
    try:
        raw = content.encode("utf-8")
        rows = list(csv.reader(io.StringIO(content, newline=""), strict=True))
    except (UnicodeEncodeError, csv.Error) as exc:
        raise BackupError(f"{label} is not valid UTF-8 CSV.") from exc
    if not rows or not rows[0] or any(len(row) != len(rows[0]) for row in rows):
        raise BackupError(f"{label} has an invalid CSV shape.")
    return raw


def _collect_workflow_state(directory, entries: dict) -> dict:
    if directory is None:
        return {"present": False, "runs": [], "steps": [], "artifacts": []}
    root = Path(directory)
    if root.is_symlink() or not root.is_dir():
        raise BackupError("The account workflow state directory must be a directory or None.")
    database = root / "runs.sqlite3"
    if database.is_symlink() or not database.is_file():
        raise BackupError("Workflow state directory is missing its regular runs.sqlite3 database.")
    connection = _open_readonly(database)
    try:
        _check_integrity(connection)
        _check_supported_schema_objects(connection)
        tables = {
            row[0] for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            )
        }
        if tables != set(_WORKFLOW_TABLES):
            raise BackupError("Unsupported workflow-state database tables.")
        records = {}
        for table, expected in _WORKFLOW_TABLES.items():
            columns = _table_columns(connection, table)
            if columns != expected:
                raise BackupError(f"Unsupported workflow-state schema for {table!r}.")
            records[table] = [
                dict(row) for row in connection.execute(
                    f'SELECT * FROM "{table}" ORDER BY rowid'
                ).fetchall()
            ]
    except sqlite3.Error as exc:
        raise BackupError("Could not read workflow state consistently.") from exc
    finally:
        connection.close()

    run_ids = {row["id"] for row in records["runs"]}
    if any(not isinstance(run_id, str) or not _SAFE_RUN_ID.fullmatch(run_id) for run_id in run_ids):
        raise BackupError("Workflow state contains an invalid run ID.")
    if any(row["run_id"] not in run_ids for row in records["steps"]):
        raise BackupError("Workflow step references an unknown run.")
    referenced = set()
    for run in records["runs"]:
        referenced.update(_artifact_references(run.get("outputs_json"), run["id"]))
    for step in records["steps"]:
        referenced.update(_artifact_references(step.get("output_json"), step["run_id"]))

    artifacts = []
    observed = set()
    reference_metadata = {}
    for child in root.iterdir():
        if child.name == "runs.sqlite3":
            continue
        if child.is_symlink() or not child.is_dir() or child.name not in run_ids:
            raise BackupError("Workflow state contains unsupported files outside known run folders.")
        for file_path in child.rglob("*"):
            if file_path.is_symlink():
                raise BackupError("Workflow artifacts may not contain symbolic links.")
            relative = file_path.relative_to(root)
            if file_path.is_dir():
                continue
            if not file_path.is_file():
                raise BackupError("Workflow artifacts must be regular files.")
            if file_path.parent != child:
                raise BackupError("Nested workflow artifact paths are unsupported.")
            filename = file_path.name
            if not _SAFE_COMPONENT.fullmatch(filename):
                raise BackupError("Workflow artifact has an unsupported file name.")
            content = file_path.read_bytes()
            archive_name = f"workflow_artifacts/{relative.as_posix()}"
            entries[archive_name] = content
            digest = hashlib.sha256(content).hexdigest()
            artifacts.append({"path": relative.as_posix(), "archive_file": archive_name,
                              "size_bytes": len(content), "sha256": digest})
            observed.add((relative.parts[0], filename))
            reference_metadata[(relative.parts[0], filename)] = (len(content), digest)
    reference_keys = {(run_id, filename) for run_id, filename, _, _ in referenced}
    if reference_keys - observed:
        raise BackupError("Workflow state references missing workflow artifacts.")
    if observed - reference_keys:
        raise BackupError("Workflow state contains an unreferenced artifact.")
    for run_id, filename, size_bytes, digest in referenced:
        if reference_metadata[(run_id, filename)] != (size_bytes, digest):
            raise BackupError("Workflow artifact content does not match its saved reference.")
    return {
        "present": True,
        "runs": records["runs"],
        "steps": records["steps"],
        "artifacts": artifacts,
    }


def _artifact_references(raw_json, run_id: str) -> set[tuple[str, str, int, str]]:
    if raw_json is None:
        return set()
    try:
        value = json.loads(raw_json)
    except (TypeError, ValueError, RecursionError) as exc:
        raise BackupError("Workflow state contains invalid JSON.") from exc
    found = set()

    def visit(item):
        if isinstance(item, dict):
            if {"file", "sha256"} <= set(item):
                filename = item.get("file")
                digest = item.get("sha256")
                if (not isinstance(filename, str) or not _SAFE_COMPONENT.fullmatch(filename)
                        or not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest)
                        or type(item.get("size_bytes")) is not int
                        or item["size_bytes"] < 0):
                    raise BackupError("Workflow state contains an invalid artifact reference.")
                found.add((run_id, filename, item["size_bytes"], digest))
            for child in item.values():
                visit(child)
        elif isinstance(item, list):
            for child in item:
                visit(child)

    visit(value)
    return found


def _collect_directory(directory, entries: dict, prefix: str) -> list[dict]:
    if directory is None:
        return []
    root = Path(directory)
    if root.is_symlink() or not root.is_dir():
        raise BackupError(f"{prefix} must be a directory or None.")
    result = []
    for path in sorted(root.rglob("*")):
        if path.is_symlink():
            raise BackupError(f"{prefix} may not contain symbolic links.")
        if path.is_dir():
            continue
        if not path.is_file():
            raise BackupError(f"{prefix} may contain only regular files.")
        relative = path.relative_to(root)
        if any(part in ("", ".", "..") or not _SAFE_COMPONENT.fullmatch(part)
               for part in relative.parts):
            raise BackupError(f"{prefix} contains an unsupported file path.")
        archive_name = f"{prefix}/{relative.as_posix()}"
        content = path.read_bytes()
        entries[archive_name] = content
        result.append({"path": relative.as_posix(), "archive_file": archive_name,
                       "size_bytes": len(content), "sha256": hashlib.sha256(content).hexdigest()})
    return result


def _quote_identifier(identifier: str) -> str:
    return '"' + identifier.replace('"', '""') + '"'


def _check_archive_limits(entries: dict) -> None:
    if len(entries) + 1 > MAX_MEMBERS:
        raise BackupError("Backup contains too many entries.")
    if any(len(content) > MAX_MEMBER_BYTES for content in entries.values()):
        raise BackupError("A backup entry exceeds the 256 MiB limit.")
    if sum(map(len, entries.values())) > MAX_ARCHIVE_BYTES:
        raise BackupError("Backup content exceeds the 512 MiB limit.")


def _validate_archive_name(name: str) -> None:
    if (not isinstance(name, str) or not name or name.startswith(("/", "\\"))
            or "\\" in name or "\x00" in name
            or any(part in ("", ".", "..") for part in name.split("/"))):
        raise BackupVerificationError("Archive contains an unsafe entry name.")


def _validate_manifest_entries(manifest: dict, files: dict[str, bytes]) -> None:
    entries = manifest.get("entries")
    if not isinstance(entries, dict) or set(files) != set(entries) | {"manifest.json"}:
        raise BackupVerificationError("Archive contents do not match the manifest.")
    if "account.json" not in entries:
        raise BackupVerificationError("Account records are not listed in the manifest.")
    if manifest.get("omitted_fields") != sorted(_OMIT_FIELDS):
        raise BackupVerificationError("Backup secret-exclusion policy is missing or unsupported.")
    if manifest.get("restore_defaults") != {
        "public_sharing": "disabled",
        "automation": "disabled",
        "mysql_storage_keys": "regenerate",
        "webhook_credentials": "regenerate",
    }:
        raise BackupVerificationError("Backup restore safety defaults are missing.")
    if manifest.get("format_version") in DATABASE_FORMATS and (
        manifest.get("scope") != "registered_account_database_data"
        or manifest.get("coverage") != _DATABASE_BACKUP_COVERAGE
    ):
        raise BackupVerificationError("Database backup scope or coverage is invalid.")
    for name, metadata in entries.items():
        _validate_archive_name(name)
        if (not isinstance(metadata, dict) or set(metadata) != {"size_bytes", "sha256"}
                or type(metadata["size_bytes"]) is not int
                or metadata["size_bytes"] != len(files[name])
                or not isinstance(metadata["sha256"], str)
                or hashlib.sha256(files[name]).hexdigest() != metadata["sha256"]):
            raise BackupVerificationError(f"Archive entry failed verification: {name}.")


def _validate_document(document: object, files: dict[str, bytes], manifest: dict) -> None:
    if not isinstance(document, dict):
        raise BackupVerificationError("Account records must be a JSON object.")
    tables = set(_TABLES) | (set(_ML_TABLES) if manifest["format_version"] in ML_FORMATS else set())
    expected_tables = tables | {"workflow_state", "notebook_work_files"}
    if manifest["format_version"] >= 2:
        expected_tables.add("a2a_reporting")
    if set(document) != expected_tables:
        raise BackupVerificationError("Backup has missing or unsupported account data sections.")
    if manifest["format_version"] in (FORMAT_VERSION, ML_FULL_FORMAT_VERSION):
        _validate_reporting_state(document["a2a_reporting"])
        summary = manifest.get("a2a_reporting")
        if (not isinstance(summary, dict) or set(summary) != {"present", "task_count"}
                or type(summary["present"]) is not bool
                or type(summary["task_count"]) is not int
                or summary != _reporting_summary(document["a2a_reporting"])):
            raise BackupVerificationError("A2A reporting manifest does not match records.")
    elif manifest["format_version"] in DATABASE_FORMATS:
        if any(document[key] is not None for key in
               ("a2a_reporting", "workflow_state", "notebook_work_files")):
            raise BackupVerificationError("Database backup contains unsupported external state.")
    for table in tables:
        if not isinstance(document[table], list):
            raise BackupVerificationError(f"Backup section {table!r} is invalid.")
        for row in document[table]:
            if not isinstance(row, dict) or "owner_id" in row or set(row) & _OMIT_FIELDS:
                raise BackupVerificationError(f"Backup section {table!r} contains unsafe data.")
    if manifest["format_version"] in ML_FORMATS:
        _validate_ml_records(document)

    datasets = document["datasets"]
    dataset_ids = _unique_ids(datasets, "datasets")
    for table in (
        "report_links", "reports", "notebooks", "automation_runs", "row_summary_requests",
    ):
        _unique_ids(document[table], table)
    configs = _unique_ids(document["automation_configs"], "automation_configs")
    triggers = _unique_ids(document["workflow_triggers"], "workflow_triggers")
    events = _unique_ids(document["automation_events"], "automation_events")
    archive_times = {}
    for event in document["automation_events"]:
        archive_id = event.get("archive_id")
        archived_at = event.get("archived_at")
        expires_at = event.get("archive_expires_at")
        if archive_id is None and archived_at is None and expires_at is None:
            continue
        if not isinstance(archive_id, str) or not re.fullmatch(r"[0-9a-f]{32}", archive_id):
            raise BackupVerificationError("Event archive metadata is invalid.")
        for value in (archived_at, expires_at):
            _validate_timestamp(value)
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if parsed.utcoffset() != timezone.utc.utcoffset(parsed) or parsed.isoformat() != value:
                raise BackupVerificationError("Event archive timestamps must use canonical UTC.")
        if expires_at <= archived_at:
            raise BackupVerificationError("Event archive expiry must follow its creation.")
        times = (archived_at, expires_at)
        if archive_id in archive_times and archive_times[archive_id] != times:
            raise BackupVerificationError("Event archive timestamps are inconsistent.")
        archive_times[archive_id] = times
    for item in datasets:
        for field in ("stored_content_file", "live_content_file"):
            name = item.get(field)
            expected_name = (
                f"datasets/{item['id']}.stored.csv" if field == "stored_content_file"
                else f"datasets/{item['id']}.csv"
            )
            if not isinstance(name, str) or name != expected_name or name not in files:
                raise BackupVerificationError("Dataset content file is missing.")
            _validate_csv(files[name])
        draft = item.get("draft_file")
        if draft is not None:
            if draft != f"datasets/{item['id']}.draft.csv" or draft not in files:
                raise BackupVerificationError("Dataset draft file is missing.")
            _validate_csv(files[draft])
        if item.get("storage_backend") not in ("sqlite", "mysql"):
            raise BackupVerificationError("Dataset backend is unsupported.")
        if item.get("stress_demo_scoreboard", 0) not in (0, 1):
            raise BackupVerificationError("Demo scoreboard marker is invalid.")
        if item.get("stress_demo_scoreboard", 0) and item["storage_backend"] != "sqlite":
            raise BackupVerificationError("Demo scoreboard dataset must use SQLite.")
        if item.get("allow_public_sql") not in (0, False, None):
            raise BackupVerificationError("Public SQL access must be disabled in a restore backup.")
    for report in document["reports"]:
        if report.get("allow_public_sql") not in (0, False, None):
            raise BackupVerificationError("Public SQL access must be disabled in a restore backup.")
        source_id = report.get("source_dataset_id")
        if source_id is not None and source_id not in dataset_ids:
            raise BackupVerificationError("Report references a dataset outside the backup.")
    for link in document["report_links"]:
        try:
            _reject_sensitive_url(link.get("url"))
        except BackupError as exc:
            raise BackupVerificationError("A saved report URL contains a possible credential.") from exc
    for notebook in document["notebooks"]:
        name = notebook.get("content_file")
        if name != f"notebooks/{notebook['id']}.ipynb" or name not in files:
            raise BackupVerificationError("Notebook content file is missing.")
        try:
            parsed = json.loads(files[name].decode("utf-8"))
        except (UnicodeDecodeError, ValueError, RecursionError) as exc:
            raise BackupVerificationError("Notebook content is not valid UTF-8 JSON.") from exc
        if (not isinstance(parsed, dict) or parsed.get("nbformat") != 4
                or not isinstance(parsed.get("cells"), list)):
            raise BackupVerificationError("Notebook content is not a Jupyter v4 document.")
    for trigger in document["workflow_triggers"]:
        if trigger.get("enabled") not in (0, False):
            raise BackupVerificationError("Workflow triggers must be disabled in a restore backup.")
        if trigger.get("workflow_config_id") not in configs:
            raise BackupVerificationError("Workflow trigger references a missing config.")
    for config in document["automation_configs"]:
        if config.get("enabled") not in (0, False):
            raise BackupVerificationError("Automation configs must be disabled in a restore backup.")
    for run in document["automation_runs"]:
        for field, values in (
            ("workflow_config_id", configs), ("trigger_id", triggers), ("event_id", events)
        ):
            reference = run.get(field)
            if reference is not None and reference not in values:
                raise BackupVerificationError(f"Workflow run references a missing {field}.")
    workflow_state = document["workflow_state"]
    if manifest["format_version"] in DATABASE_FORMATS:
        dataset_files = {
            item.get(field) for item in datasets
            for field in ("stored_content_file", "live_content_file", "draft_file")
        }
        notebook_files = {item.get("content_file") for item in document["notebooks"]}
        for name in files:
            if name in {"manifest.json", "account.json"}:
                continue
            if name.startswith("datasets/"):
                if name not in dataset_files:
                    raise BackupVerificationError("Backup contains an unreferenced dataset file.")
            elif name.startswith("notebooks/"):
                if name not in notebook_files:
                    raise BackupVerificationError("Backup contains an unreferenced notebook file.")
            else:
                raise BackupVerificationError("Database backup contains external or unsupported files.")
        counts = {
            backend: sum(item["storage_backend"] == backend for item in datasets)
            for backend in ("sqlite", "mysql")
        }
        if manifest.get("dataset_backends") != counts:
            raise BackupVerificationError("Dataset backend counts do not match the account records.")
        return
    if (not isinstance(workflow_state, dict)
            or set(workflow_state) != {"present", "runs", "steps", "artifacts"}
            or type(workflow_state["present"]) is not bool):
        raise BackupVerificationError("Workflow state section is invalid.")
    if not all(isinstance(workflow_state[key], list) for key in ("runs", "steps", "artifacts")):
        raise BackupVerificationError("Workflow state lists are invalid.")
    if not workflow_state["present"] and any(
        workflow_state[key] for key in ("runs", "steps", "artifacts")
    ):
        raise BackupVerificationError("Workflow state is marked absent but contains records.")
    _validate_file_records(workflow_state["artifacts"], files, "workflow_artifacts/")
    _validate_file_records(document["notebook_work_files"], files, "notebook_work/")
    _validate_workflow_artifact_references(workflow_state)
    for name in files:
        if name in {"manifest.json", "account.json"}:
            continue
        if not name.startswith(("datasets/", "notebooks/", "workflow_artifacts/", "notebook_work/")):
            raise BackupVerificationError("Backup contains an unsupported archive entry.")
        if name != "manifest.json" and name != "account.json" and name.startswith("datasets/"):
            if name not in {
                item.get(field) for item in datasets
                for field in ("stored_content_file", "live_content_file", "draft_file")
            }:
                raise BackupVerificationError("Backup contains an unreferenced dataset file.")
        if name.startswith("notebooks/") and name not in {
            item.get("content_file") for item in document["notebooks"]
        }:
            raise BackupVerificationError("Backup contains an unreferenced notebook file.")
    counts = {
        backend: sum(item["storage_backend"] == backend for item in datasets)
        for backend in ("sqlite", "mysql")
    }
    if manifest.get("dataset_backends") != counts:
        raise BackupVerificationError("Dataset backend counts do not match the account records.")


def _validate_ml_records(document):
    def reject_constant(value):
        raise ValueError(f"Invalid JSON constant: {value}")

    for table, (required, _) in _ML_TABLES.items():
        rows = document[table]
        _unique_ids(rows, table)
        expected = required - _OMIT_FIELDS
        for row in rows:
            if set(row) != expected:
                raise BackupVerificationError(f"Backup section {table!r} has unsupported fields.")
            if not isinstance(row["created_at"], str):
                raise BackupVerificationError(f"Backup section {table!r} has an invalid timestamp.")
            fields = ("model_json",) if table == "ml_models" else ("payload_json", "result_json")
            for field in fields:
                value = row[field]
                if field == "result_json" and value is None:
                    continue
                if not isinstance(value, str) or len(value.encode("utf-8")) > 2 * 1024 * 1024:
                    raise BackupVerificationError(f"Backup section {table!r} has invalid JSON data.")
                try:
                    decoded = json.loads(value, parse_constant=reject_constant)
                except (ValueError, RecursionError) as exc:
                    raise BackupVerificationError(f"Backup section {table!r} has invalid JSON data.") from exc
                if not isinstance(decoded, dict):
                    raise BackupVerificationError(f"Backup section {table!r} has invalid JSON data.")
                if table == "ml_models" and decoded.get("kind") != row["kind"]:
                    raise BackupVerificationError("ML model kind does not match its stored data.")
                if table == "ml_models":
                    from cliosight_app.data.ml_storage import validate_model
                    try:
                        validate_model(decoded)
                    except (TypeError, ValueError, OverflowError) as exc:
                        raise BackupVerificationError("Backup contains an invalid ML model.") from exc
            if table == "ml_models" and row["kind"] not in ("classifier", "regressor"):
                raise BackupVerificationError("Backup contains an unsupported ML model kind.")
            if table == "ml_jobs" and (
                row["operation"] not in ("train_classifier", "train_regressor", "predict", "evaluate", "cluster")
                or row["status"] not in ("queued", "running", "succeeded", "failed")
            ):
                raise BackupVerificationError("Backup contains an unsupported ML job.")


def _unique_ids(rows: list, label: str) -> set:
    ids = set()
    for row in rows:
        identity = row.get("id")
        if isinstance(identity, bool) or not isinstance(identity, int) or identity < 1 or identity in ids:
            raise BackupVerificationError(f"{label} contains an invalid or duplicate ID.")
        ids.add(identity)
    return ids


def _validate_csv(content: bytes) -> None:
    try:
        text = content.decode("utf-8")
        rows = list(csv.reader(io.StringIO(text, newline=""), strict=True))
    except (UnicodeDecodeError, csv.Error) as exc:
        raise BackupVerificationError("Dataset content is not valid UTF-8 CSV.") from exc
    if not rows or not rows[0] or any(len(row) != len(rows[0]) for row in rows):
        raise BackupVerificationError("Dataset content has an invalid CSV shape.")


def _validate_file_records(records: list, files: dict[str, bytes], prefix: str) -> None:
    if not isinstance(records, list):
        raise BackupVerificationError("Backup file manifest is invalid.")
    seen = set()
    for record in records:
        if not isinstance(record, dict) or set(record) != {
            "path", "archive_file", "size_bytes", "sha256"
        }:
            raise BackupVerificationError("Backup file manifest record is invalid.")
        name = record["archive_file"]
        relative = record["path"]
        if (not isinstance(name, str) or not name.startswith(prefix)
                or name not in files or not isinstance(relative, str)
                or name != prefix + relative
                or any(part in ("", ".", "..") for part in relative.split("/"))
                or any(not _SAFE_COMPONENT.fullmatch(part) for part in relative.split("/"))
                or type(record["size_bytes"]) is not int
                or record["size_bytes"] != len(files[name])
                or record["sha256"] != hashlib.sha256(files[name]).hexdigest()
                or name in seen):
            raise BackupVerificationError("Backup file manifest failed verification.")
        seen.add(name)
    actual = {name for name in files if name.startswith(prefix)}
    if actual != seen:
        raise BackupVerificationError("Backup has unreferenced external state files.")


def _validate_workflow_artifact_references(workflow_state: dict) -> None:
    references = set()
    runs = {run.get("id") for run in workflow_state["runs"] if isinstance(run, dict)}
    if (len(runs) != len(workflow_state["runs"])
            or any(not isinstance(run_id, str) or not _SAFE_RUN_ID.fullmatch(run_id)
                   for run_id in runs)):
        raise BackupVerificationError("Workflow state contains invalid run IDs.")
    for run in workflow_state["runs"]:
        if not isinstance(run, dict) or run.get("id") not in runs:
            raise BackupVerificationError("Workflow state contains an invalid run record.")
        references.update(_artifact_references(run.get("outputs_json"), run["id"]))
    for step in workflow_state["steps"]:
        if not isinstance(step, dict) or step.get("run_id") not in runs:
            raise BackupVerificationError("Workflow state contains an invalid step record.")
        references.update(_artifact_references(step.get("output_json"), step["run_id"]))
    artifacts = {}
    for item in workflow_state["artifacts"]:
        run_id, filename = item["path"].split("/", 1)
        artifacts[(run_id, filename)] = (item["size_bytes"], item["sha256"])
    if {(run_id, name) for run_id, name, _, _ in references} != set(artifacts):
        raise BackupVerificationError("Workflow artifact references do not match saved files.")
    for run_id, name, size_bytes, digest in references:
        if artifacts[(run_id, name)] != (size_bytes, digest):
            raise BackupVerificationError("Workflow artifact reference checksum is invalid.")


def _validate_timestamp(value: object) -> None:
    if not isinstance(value, str):
        raise BackupVerificationError("Backup timestamp is invalid.")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise BackupVerificationError("Backup timestamp is invalid.") from exc
    if parsed.tzinfo is None:
        raise BackupVerificationError("Backup timestamp must include a timezone.")


def _reject_sensitive_url(value: object) -> None:
    if not isinstance(value, str):
        raise BackupError("A saved report URL is not text.")
    try:
        parts = urlsplit(value)
        query_names = {
            key.casefold()
            for key, _ in parse_qsl(parts.query + "&" + parts.fragment, keep_blank_values=True)
        }
    except ValueError as exc:
        raise BackupError("A saved report URL cannot be safely inspected.") from exc
    sensitive_names = {
        "auth", "authorization", "access_token", "token", "key", "api_key",
        "password", "secret", "signature", "client_secret", "code", "credential",
    }
    if (parts.username is not None or parts.password is not None
            or query_names & sensitive_names
            or any(name.endswith(("_token", "_key", "_secret", "_password", "_signature"))
                   for name in query_names)
            or re.search(r"/public/[A-Za-z0-9_-]{16,}(?:/|$)", parts.path, re.IGNORECASE)):
        raise BackupError(
            "A saved report URL may contain an authentication or sharing token; "
            "remove it before backing up."
        )

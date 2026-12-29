"""Read-only checks of the application SQLite database and owned records."""

import sqlite3
from pathlib import Path

from cliosight_app.accounts import account_backup
from cliosight_app.notebooks import notebook_storage


DEFAULT_CHECKS = (
    "sqlite_integrity", "foreign_keys", "dataset_tables", "notebook_format", "ownership",
)
CHECKS = DEFAULT_CHECKS + ("reporting_history", "mysql_datasets")


def validate_checks(checks):
    if (not isinstance(checks, list) or not checks
            or any(not isinstance(item, str) or item not in CHECKS for item in checks)
            or len(set(checks)) != len(checks)):
        raise ValueError("Choose one or more distinct supported integrity checks.")
    return [item for item in CHECKS if item in checks]


def check_account(database_path, owner_id, checks=None, *, reporting_database_path=None,
                  mysql_dataset_reader=None):
    """Return bounded findings without exposing another account's records."""
    if type(owner_id) is not int or owner_id < 1:
        raise ValueError("A valid account ID is required.")
    selected = validate_checks(list(DEFAULT_CHECKS) if checks is None else checks)
    path = Path(database_path)
    if path.is_symlink() or not path.is_file():
        raise ValueError("The application database is not an existing regular file.")

    connection = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    try:
        connection.execute("PRAGMA query_only = ON")
        connection.execute("BEGIN")
        if connection.execute("SELECT 1 FROM users WHERE id = ?", (owner_id,)).fetchone() is None:
            raise ValueError("The account no longer exists.")

        issues = []
        if "sqlite_integrity" in selected:
            integrity = connection.execute("PRAGMA integrity_check(1)").fetchone()
            if integrity is None or integrity[0] != "ok":
                issues.append("The application SQLite database failed its integrity check.")
        if ("foreign_keys" in selected
                and connection.execute("PRAGMA foreign_key_check").fetchone() is not None):
            issues.append("The application SQLite database has a foreign-key violation.")

        dataset_count = mysql_count = mysql_checked = None
        if "dataset_tables" in selected or "mysql_datasets" in selected:
            datasets = connection.execute(
                "SELECT id, storage_backend, storage_key FROM datasets WHERE owner_id = ?", (owner_id,)
            ).fetchall()
        if "dataset_tables" in selected:
            dataset_count = len(datasets)
            missing_tables = mysql_count = unknown_backends = 0
            for dataset in datasets:
                if dataset["storage_backend"] == "sqlite":
                    table = "dataset_%d" % dataset["id"]
                    if connection.execute(
                        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)
                    ).fetchone() is None:
                        missing_tables += 1
                elif dataset["storage_backend"] == "mysql":
                    mysql_count += 1
                else:
                    unknown_backends += 1
            if missing_tables:
                issues.append("%d owned SQLite dataset table(s) are missing." % missing_tables)
            if unknown_backends:
                issues.append("%d owned dataset(s) have an unsupported storage backend." % unknown_backends)

        if "mysql_datasets" in selected:
            if mysql_dataset_reader is None:
                raise ValueError("A MySQL dataset reader is required.")
            mysql_checked = 0
            shared_keys = 0
            for dataset in datasets:
                if dataset["storage_backend"] == "mysql":
                    if connection.execute(
                        "SELECT 1 FROM datasets WHERE storage_backend = 'mysql' "
                        "AND storage_key = ? AND id != ? LIMIT 1",
                        (dataset["storage_key"], dataset["id"]),
                    ).fetchone() is not None:
                        shared_keys += 1
                        continue
                    content = mysql_dataset_reader(dataset["storage_key"])
                    if not isinstance(content, str):
                        raise ValueError("MySQL dataset content is not text.")
                    account_backup.parse_dataset_csv(content.encode("utf-8"))
                    mysql_checked += 1
            if shared_keys:
                issues.append("%d owned MySQL dataset(s) have shared storage keys and were not read." % shared_keys)
            if mysql_count is not None:
                mysql_count -= mysql_checked

        notebook_count = None
        if "notebook_format" in selected:
            invalid_notebooks = 0
            notebook_rows = connection.execute(
                "SELECT content FROM notebooks WHERE owner_id = ?", (owner_id,)
            ).fetchall()
            notebook_count = len(notebook_rows)
            for notebook in notebook_rows:
                content = notebook["content"]
                if not isinstance(content, bytes):
                    invalid_notebooks += 1
                    continue
                try:
                    notebook_storage.clean_notebook(content)
                except ValueError:
                    invalid_notebooks += 1
            if invalid_notebooks:
                issues.append("%d owned notebook(s) have invalid stored content." % invalid_notebooks)

        cross_owner_queries = (
            "SELECT COUNT(*) FROM reports r JOIN datasets d ON d.id = r.source_dataset_id "
            "WHERE r.owner_id = ? AND d.owner_id != r.owner_id",
            "SELECT COUNT(*) FROM workflow_triggers t JOIN automation_configs c "
            "ON c.id = t.workflow_config_id WHERE t.owner_id = ? AND c.owner_id != t.owner_id",
            "SELECT COUNT(*) FROM automation_runs r JOIN automation_configs c "
            "ON c.id = r.workflow_config_id WHERE r.owner_id = ? AND c.owner_id != r.owner_id",
            "SELECT COUNT(*) FROM automation_runs r JOIN workflow_triggers t "
            "ON t.id = r.trigger_id WHERE r.owner_id = ? AND t.owner_id != r.owner_id",
            "SELECT COUNT(*) FROM automation_runs r JOIN automation_events e "
            "ON e.id = r.event_id WHERE r.owner_id = ? AND e.owner_id != r.owner_id",
        )
        if "ownership" in selected:
            cross_owner = sum(connection.execute(query, (owner_id,)).fetchone()[0]
                              for query in cross_owner_queries)
            if cross_owner:
                issues.append("%d owned record reference(s) point to another account." % cross_owner)

        reporting_count = None
        if "reporting_history" in selected:
            if reporting_database_path is None:
                raise ValueError("Reporting history is not configured for this account.")
            reporting = account_backup.read_a2a_reporting(reporting_database_path, path, owner_id)
            reporting_count = len(reporting["tasks"])

        return {
            "issues": issues,
            "checks_performed": selected,
            "datasets_checked": dataset_count,
            "notebooks_checked": notebook_count,
            "mysql_datasets_unchecked": mysql_count,
            "mysql_datasets_checked": mysql_checked,
            "reporting_tasks_checked": reporting_count,
        }
    finally:
        connection.close()

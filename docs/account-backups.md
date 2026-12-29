# Account database backups and restore limits

The authenticated backup API and `backup_account_database` workflow job create
private, verified, account-scoped logical database archives. This is separate
from the per-database CSV export. An archive includes supported application
database rows, current SQLite dataset-table contents, current MySQL dataset
rows, app-managed notebooks, automation rows, and ML model and job records
when the ML schema is present. Verification and
restore use the versioned account archive format; restore is limited to a
separately initialized empty Cliosight SQLite target.

The job/API does **not** make a complete instance backup. Archive coverage
explicitly marks Jupyter working-copy files, standalone WorkflowRunner state,
the separate A2A reporting database, MySQL schema/credential state as
`not_included`; unregistered MySQL schemas and older backup artifacts are
likewise not included, and none of these stores is claimed to be absent.

Registered MySQL dataset values are archived as validated logical rows and
restore as SQLite datasets with fresh storage identity. This does not recreate
a MySQL schema or credentials.
The application database, MySQL datasets and archive filesystem are captured
separately, without a distributed point-in-time snapshot.

SQLite dataset values must be text: backup fails rather than converting NULL or
binary values into lossy CSV. MySQL datasets use the application's CSV reader;
CSV cannot distinguish NULL from an empty string if the MySQL schema has been
modified to permit NULL. Dataset schema details and indexes are not preserved.

Artifacts are stored under the configured local instance's private
`account-backups/<owner-id>/` directory with restrictive permissions. API
access is session- and owner-scoped. The sidecar metadata is authenticated with
the app session-signing key and the archive is re-verified before listing,
verification or download. No deletion/retention API exists; when the 2 GiB
per-account cap is reached, new backups fail without deleting old ones.

Backup creation and listing require POSIX file locking. If a process stops
while publishing an archive, an incomplete pair is reported as an error;
existing artifacts are not silently removed.

## Coverage and explicit inputs

The builder reads one account's rows from the application SQLite database:
datasets and drafts, reports and saved links, notebooks, workflow configs,
triggers, events and queued-run history, plus row-summary request state. It
copies live SQLite dataset tables and requires a caller-supplied reader for any
MySQL-backed dataset. It also requires callers to explicitly supply the account's
notebook working-copy directory, workflow-runner state directory, and separately
configured A2A reporting database path. Pass `None` only after confirming the
corresponding external store is absent; an omitted reporting argument fails.

The notebook working-copy directory contains files edited outside the app
database. The workflow-runner directory contains its separate `runs.sqlite3`
and per-run artifacts. Callers must map these directories and the reporting
database's numeric owner identity to the same account as `owner_id`; the module
cannot infer that deployment-level mapping. Unknown SQLite tables, changed
supported schemas, missing data tables, unreadable MySQL datasets, missing
workflow artifacts, symbolic links, malformed CSV, and oversized archives fail
explicitly rather than producing a claimed-complete partial backup.

Example full-declared-store adapter use (the caller must already have resolved
the account and configured private local MySQL storage):

```python
archive_bytes = account_backup.build_account_backup(
    app.config["DATABASE"],
    owner_id,
    mysql_dataset_reader=lambda key: mysql_storage.read(
        app.config["MYSQL_INSTANCE"], key
    ),
    notebook_work_dir=account_notebook_work_dir,  # or None when confirmed absent
    workflow_state_dir=account_workflow_state_dir,  # or None when confirmed absent
    a2a_reporting_database_path=configured_reporting_db,  # or None when confirmed absent
)
preflight = account_backup.verify_account_backup(archive_bytes)
```

This example is not the API implementation. The API uses the narrower
database scope above and does not infer that an unconfigured external store is
absent. Do not select account paths or IDs from untrusted request parameters.

The exporter fails closed on every unrecognized SQLite table rather than
assuming it is global or disposable. Reporting export supports only the
separate Cliosight `a2a_reporting_tasks` database with the receiver's exact known
table definition (ignoring whitespace/case), including its owner check and
uniqueness constraints. Extra tables, columns, indexes, views, and triggers are
rejected. Reporting tables inside the application DB remain unsupported.

The reporting reader opens an existing, non-symlink database in SQLite read-only
and query-only mode, rejects the application database as its reporting source,
and reads schema, integrity checks, and rows in one read transaction. Invalid
owner identities fail closed; only rows matching the requested account are
exported. Task UUIDs, timezone-bearing timestamps, canonical schema-v1 metric
payloads, matching run IDs, uniqueness, and the receiver's per-owner task limit
are validated. Stored report text is retained as historical account content,
not recomputed or independently authenticated. No receiver configuration,
submission token, or source database path is included.

The full declared-store builder remains available to trusted adapters and
requires explicit notebook/workflow state paths and reporting-database
presence. Full-account archives use format version 2, or version 5 when the ML
schema is present, and include explicit
reporting presence and tasks in checksummed `account.json`, with a matching
presence/count manifest summary. Verification checks both integrity and
reporting semantics. Database-scoped API artifacts use version 3, or version 4
when the ML schema is present, and carry an
explicit coverage map; external stores are marked `not_included`, rather than
represented as absent. Legacy version-1 archives remain verifiable but return `a2a_reporting: None` to
indicate unknown reporting coverage, not confirmed absence. `complete: true`
means all declared stores for the archive's explicit scope passed checks, not a
coordinated point-in-time backup or proof of historical completeness beyond
retained rows.

## Restore and secret handling

`verify_account_backup()` checks the ZIP structure, member paths, sizes,
checksums, table references, CSV shape, notebook JSON, and workflow artifact
references. It returns `restore_performed: false`.

`restore_account_backup_to_empty_target()` is limited to a separately
initialized, empty Cliosight SQLite database with exactly one pre-provisioned
target account and no existing account data or dataset tables. It inserts only
account data inside one SQLite transaction, preserves the target account's
username and password hash, and rolls back on failure. SQLite and MySQL dataset
CSVs are recreated as SQLite tables; MySQL schemas and MySQL credentials are
not recreated. Public sharing and automation remain disabled, and queued or
running app-managed automation and row-summary work is cancelled rather than resumed. Queued or running ML
jobs are marked failed and must be submitted again; saved models are restored
to the target account. For v1/v2/v5 full-account archives, restore fails before writing if
separate WorkflowRunner state or notebook working-copy files are present.

Archives declaring a present reporting database are also rejected before
opening a restore target, even when that database contained no records for the
owner. Reporting history is export and verification only; no reporting restore,
ID remapping, or coordinated rollback is implemented. V3/v4 database-scoped
archives explicitly omit those stores and only restore the included database
scope.

This constrained restore was exercised only against a disposable target built
with the actual `app.init_db()` schema. No live restore has been run. Never use
this primitive as a production restore path: no restore endpoint, target identity
verification, independent restore validation, or operational rollback procedure
exists. No destructive retention operation has been implemented or run.

The archive omits account IDs, password hashes, dataset/report sharing tokens,
webhook tokens and secrets, MySQL storage keys, and worker claim identifiers.
It rejects saved report URLs with common token/credential query parameters or
public-link tokens. Restore defaults in the archive disable public SQL access
and automation, and require fresh MySQL keys and webhook credentials. These
omissions mean that sharing and webhook credentials must be re-created after any
future restore.

The archive is not encrypted or authenticated. SHA-256 hashes detect accidental
corruption; they do not prove who created an archive or protect it against
deliberate modification. Treat the archive as sensitive account data and store
it in a private, access-controlled location. No session signing key, MySQL
credentials file, or other instance-level secret is read or copied.

The application SQLite data and separate reporting SQLite data each use their
own consistent read transaction, but those two transactions, MySQL, and external
filesystem state do not share a distributed snapshot. A concurrent write across
those systems can therefore produce
different capture times. Quiescing writes is required for a coordinated
point-in-time backup; no such coordination is implemented here.

## API and workflow

`POST /api/account-backups` creates an artifact; `GET /api/account-backups`
lists only the signed-in account's artifacts; `GET /api/account-backups/{id}`
returns its verification; `POST /api/account-backups/{id}/verify` rechecks it;
and `GET /api/account-backups/{id}/download` returns the verified ZIP. All
write routes require CSRF. IDs from other accounts return 404. The Python SDK
provides `create_account_backup()`, `account_backups()`,
`read_account_backup(id)`, `verify_account_backup(id)`, and
`download_account_backup(id)`.

The workflow job takes no inputs and returns a backup metadata object plus the
verification result. Automatic retries are disabled because a timed-out create
could otherwise produce duplicate artifacts. Scheduling is opt-in; no schedule
is created by default.

The lower-level `build_account_backup()` still supports callers that can
explicitly map all external stores. The API intentionally uses the narrower
database scope instead of passing `None` for unmapped stores. No production
restore route, MySQL-native restore, MySQL schema/credential export, coordinated
snapshot, external Jupyter/WorkflowRunner/A2A restore, or destructive retention
is implemented. Treat archives as sensitive; their internal SHA-256 checks
detect corruption but do not authenticate a ZIP when it has been copied outside
the app-managed artifact store.

# Cliosight workflows and summaries

[Back to the guide index](CLIOSIGHT_GUIDE.md).

### Running workflows: run now, schedules, events, webhooks and email

The [automation design and status](docs/automation-design.md) distinguishes
working building blocks from planned SQL, notebook execution and verified cleanup.

A saved workflow config can be started from the **Automation** page or from
Python. Runs are executed by a background worker, so start it beside the web app
(in a second terminal):

```sh
python automation_worker.py
```

```text
Run now (page or Python) ──┐
Schedule (cron / interval / once) ─┤
Event ─────────────────────┤──> run queue ──> worker ──> run history
  ├ report or dataset created/updated      (one run of a workflow at a
  ├ custom.<name> published by your code    time; later runs wait)
  ├ signed webhook from another system
  └ email received by the local mail server
```

A **workflow trigger** says when a saved workflow starts and which inputs it
gets. It is stored separately from the workflow JSON. Three kinds exist:

| Kind | Starts the workflow | Example file entry |
| --- | --- | --- |
| `schedule` | At cron times in a timezone, every N seconds, or once at a date and time | `cron`, `interval`, `one_time` |
| `event` | When a matching event is published | `event`, `email` |
| `webhook` | When another system sends a signed HTTP request | `webhook` |

[examples/workflow_triggers.json](examples/workflow_triggers.json) has one
definition of each form; the [API guide](docs/api-guide.md#current-prototype-running-workflows)
explains every field. From Python:

```python
import json

workflow = client.create_automation_config(
    "workflow", "Email report", json.load(open("examples/email_report_workflow.json")))
client.schedule_workflow("Weekday report", workflow["id"], {"report": 12},
                         cron="0 9 * * 1-5", timezone="Asia/Kolkata")
run = client.run_workflow(workflow["id"], {"report": 12})
print(client.wait_for_automation_run(run["id"])["status"])
```

How it behaves:

- **Queue.** If a workflow is still running, its next run waits. Different
  workflows run at the same time only when more than one worker is started.
- **Events are recorded with the data change.** A report or dataset change and
  its event are saved in the same database transaction, so neither is lost
  without the other. An event with an ID that was already seen is ignored.
- **No loops.** Changes made by a workflow are listed as events with source
  `workflow`, but they start nothing. One workflow cannot yet start another.
- **Schedules.** Cron uses five numeric fields. If the worker was stopped,
  missed times are not replayed: the schedule runs once and continues.
- **Run controls.** Pause or stop takes effect before the next step, not
  mid-operation. A final step that finishes successfully completes the run.
  Resume reuses completed steps and verified local artifacts. Pausing one run
  does not pause others. Stop does not undo writes or emails.
- **Disable workflow.** Blocks new starts and holds queued work, without
  interrupting an active run. Enabling skips missed schedule occurrences and
  leaves individually paused triggers and runs paused.
- **Failures.** A failed run is not repeated automatically, because some steps
  may already have written data or sent email. Use **Retry** after checking.
  A run whose worker process died is marked failed on the next worker pass.
- **Event archives.** Under Recent events, archive all recent events and choose
  1-3650 days of retention for that archive. View, download as JSON, or delete
  an archive early after confirmation.
  Expired archives are hidden immediately and deleted when the worker next
  cleans up (normally hourly). Keep the worker running for deletion. Downloads
  and account backups are separate copies and do not expire automatically.
  Archived events still support deduplication and agent records until deleted;
  deletion also removes event links from associated workflow runs.
- **Limits.** 50 triggers and 200 waiting runs per account; event data up to
  64 KB; unarchived events are kept for 30 days while the worker is running.

#### Email through a mail server on the same VM

The framework talks only to a mail server on the same machine, so the app never
stores a mail password or contacts an outside provider.

| Direction | How it works | Setting |
| --- | --- | --- |
| Sending | The `send_email` job operation sends a table (CSV attachment) through SMTP on localhost | `CLIOSIGHT_SMTP_HOST` (default `127.0.0.1`), `CLIOSIGHT_SMTP_PORT` (default `25`), `CLIOSIGHT_MAIL_FROM` (default `cliosight@localhost`) |
| Receiving | The mail server delivers into a Maildir folder; the worker turns each new message into an `email.received` event | `CLIOSIGHT_MAILDIR` (unset = off) |
| Allowed recipients | Only listed domains can be emailed; `*` allows any | `CLIOSIGHT_MAIL_ALLOWED_DOMAINS` (default `localhost`) |

On a Debian or Ubuntu VM, [deploy/install_mail_server.sh](deploy/install_mail_server.sh)
installs Postfix for this: it listens on 127.0.0.1 only, delivers into the
service user's `~/Maildir`, enables `+` address tags
(`cliosight+reports@localhost`), and does not relay mail to outside addresses.
Run the worker as that same user so it can read the mailbox. **This script has
only been syntax-checked; it has not yet been run on a VM.** The automated tests
exercise the email code against a stand-in SMTP server and a temporary Maildir,
not against Postfix.

An email trigger names the receiving address in `filter.to`; each address can
belong to only one account. The address is matched against the recipient the
mail server recorded, not the `To:` line. A sender address can be forged, so
`filter.from` is a convenience, not a security check: anyone who can deliver
mail to that address can start the workflow. Event data includes the sender,
subject, first 4,000 characters of text and attachment names, never attachment
contents.

### AI summaries of reports, datasets and DataFrames

The local Ollama model can write one summary of a whole table, or one summary
for each row. This is separate from automation: call it from Python or the API,
or use the `summarize_table` and `summarize_rows` workflow steps to run it on a
schedule or event. Ollama must be running, and the worker must be running for
row summaries.

```python
result = client.summarize_report(
    12, instructions="Two sentences for a finance manager. Mention the total open balance.")
print(result["summary"])

notes = client.summarize_report_rows(
    12, instructions="One sentence per invoice. Start with the open balance.",
    summary_column="collector_note", limit=20,
    save_as={"kind": "report", "name": "Open invoices with notes"})

emailed = client.email_report_summary(
    12, ["manager@localhost"],
    instructions="Two sentences for a finance manager. Mention the total open balance.")
print(emailed["email"])
```

The same calls exist for a dataset ID (`summarize_dataset`,
`summarize_dataset_rows`) and for a DataFrame built in your own code
(`summarize_table`, `summarize_table_rows`). `instructions` describes in plain
words how to summarize.

- A whole-table summary is written from statistics. Name `columns` to let the
  model also read the first 50 rows of those columns.
- Row summaries make one model call per row (about 10 seconds a row with the
  default model on the development Mac), are limited to 100 rows per request,
  and are queued for the worker. The source report or dataset is never changed.
- Summaries are marked `review_required` and are not fact-checked. Text inside
  a cell can sometimes steer a small model, so review before relying on them.
- Whole-table summaries use the email body, with subjects formatted as
  `Summary: <report name>`. Row-summary emails show a preview in the body and
  attach the complete table as `cliosight-row-summaries.csv`.

The [API guide](docs/api-guide.md#current-prototype-ai-summaries) lists every
field, limit and caution; [examples/summarize_report_workflow.json](examples/summarize_report_workflow.json)
shows the workflow summary steps, and
[examples/email_summary_workflow.json](examples/email_summary_workflow.json)
shows a summary sent through the local mail server.

Artifacts are limited to 100,000 rows, 200 columns and 5 MiB CSV; the server's
existing 5 MB dataset limit still applies. The native ML splitter caps work at
2,000,000 cells. The classifier requires nonblank labels and enough rows for
each partition; numeric values must be finite and training features need at
least one observed value.

AI output is schema-validated but **not fact-checked**; review it against saved
aggregates. The sample's random split and toy invoice labels are not evidence of
real performance. Real deployment would need chronological validation, leakage
review, probability calibration, monitoring, domain review and data governance.
No registered database trigger, distributed worker, hard timeout, cloud
inference, neural training or tensor export is implemented.

## Not included yet

PostgreSQL and MariaDB connectors, the real Cliosight API, SQL trigger dispatch,
distributed workers, forcibly interrupting an active step, hard process
deadlines, workflows that start other workflows, and cloud integrations are
future work. The prototype does not save SQL query history or execute arbitrary
scripts. The queue and worker use the app's SQLite database on one machine; they
are a demonstration, not a production job service.

## Local MySQL

The original development Mac uses MySQL Community Server 8.4.11 under
`instance/mysql-server/`, with its data and generated credentials under
`instance/`. It listens only on a private Unix socket, not TCP. Keep the
instance directory private: its credentials allow local MySQL administration.
The app and MySQL are local prototypes, not hardened production services.

MySQL must be running to view or modify MySQL datasets. After restarting the
computer, start it from the project directory in a terminal:

```sh
instance/mysql-server/bin/mysqld --no-defaults \
  --basedir="$PWD/instance/mysql-server" \
  --datadir="$PWD/instance/mysql-data" \
  --socket="$PWD/instance/mysql.sock" \
  --pid-file="$PWD/instance/mysql.pid" \
  --log-error="$PWD/instance/mysql.log" --skip-networking
```

Keep that terminal open, then start the app in another terminal. Do not rerun
`setup_mysql.py` on an existing instance. The Python client accepts
`database_id="mysql"` in `create_report` and `upload_csv`; its default remains
`sqlite`.

## Tests

```sh
python -m unittest discover -s tests -v
```

Automation tests need `requirements-automation.txt` and are skipped if those
optional dependencies are absent; notebook dependencies are not needed for them.
To run just these tests, including a real installed-model
call through a temporary HTTP app/database, start Ollama and run:

```sh
CLIOSIGHT_TEST_OLLAMA=1 python -m unittest discover -s tests -p test_automation.py -v
```

Without that flag the live-model test is skipped; other AI tests mock transport.
The integration test uses synthetic sample data and never modifies your account.

To include the tests that create temporary datasets in the local MySQL server:

```sh
CLIOSIGHT_TEST_MYSQL_INSTANCE="$PWD/instance" python -m unittest discover -s tests -v
```

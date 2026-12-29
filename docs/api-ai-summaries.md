# API AI summaries

[Back to the guide index](api-guide.md).

### Current prototype: AI summaries

The local Ollama model on the same machine can write a summary of a whole table,
or one summary for each row. Summaries are separate from automation: call them
directly, or use the matching workflow steps to run them on a schedule or event.
Nothing is sent to a cloud service and no model is downloaded.

Every call works on three kinds of table:

| Table | How it is referenced |
| --- | --- |
| Report | Report ID, or a report URL (private or public link) in the Python client |
| Dataset | Dataset ID |
| Table from your own code | A pandas DataFrame in the Python client; `{"table": {"columns": [...], "rows": [...]}}` in the API |

| What to summarize | Whole table | Each row |
| --- | --- | --- |
| Report | `client.summarize_report(report, ...)` | `client.summarize_report_rows(report, ...)` |
| Dataset | `client.summarize_dataset(dataset_id, ...)` | `client.summarize_dataset_rows(dataset_id, ...)` |
| DataFrame | `client.summarize_table(frame, ...)` | `client.summarize_table_rows(frame, ...)` |

| Method and path | Purpose |
| --- | --- |
| `POST /api/reports/{id}/summary` | One summary of a report; answers directly |
| `POST /api/datasets/{id}/summary` | One summary of a dataset's saved rows |
| `POST /api/tables/summary` | One summary of a table sent in the request |
| `POST /api/reports/{id}/summary-email` | Summarize a report and send the body through local SMTP |
| `POST /api/datasets/{id}/summary-email` | The same for a dataset |
| `POST /api/tables/summary-email` | The same for a table sent in the request |
| `POST /api/reports/{id}/row-summaries` | Queue a summary for each row; returns `202` and the request |
| `POST /api/datasets/{id}/row-summaries` | The same for a dataset |
| `POST /api/tables/row-summaries` | The same for a table sent in the request |
| `GET /api/row-summaries` | This account's row-summary requests, newest first |
| `GET /api/row-summaries/{id}` | Status and progress; the finished rows once every row has been attempted |
| `POST /api/row-summaries/{id}/cancel` | Stop a request that is waiting or part-way through |
| `POST /api/row-summaries/{id}/email` | Email a completed request with a body preview and full CSV attachment |

Whole-table email bodies use the subject `Summary: <source name>` by default.
Pass `to` with 1-10 permitted addresses, plus optional `subject`. Row-summary
email accepts `to`, optional `subject`, and `preview_rows` (1-10). The Python
client exposes `email_report_summary`, `email_dataset_summary`,
`email_table_summary`, `email_row_summary`, and `email_report_rows`. Summary
workflows can use the `send_summary_email` operation.

```python
result = client.email_report_summary(
    12, ["manager@localhost"], instructions="Two manager-ready sentences.")
request = client.summarize_report_rows(12, limit=20, wait=False)
client.wait_for_row_summary(request["id"])
result = client.email_row_summary(request["id"], ["manager@localhost"])
```

#### Describing how to summarize

| Breadcrumb | Used by | Purpose |
| --- | --- | --- |
| `instructions` | Both | How to summarize, in plain words: focus, specific details, length, tone, language. 1-1,000 characters. Optional |
| `columns` | Both | Which columns the model may read (up to 20). Other columns are never sent to it |
| `summary_column` | Each row | Name of the new column that holds the summaries. Default `row_summary` |
| `limit` | Each row | Summarize only the first N rows (1-100) |
| `save_as > kind` | Each row | Also save the result as a new `report` or `dataset` |
| `save_as > name` | Each row | Name of that new report or dataset. The source is never changed |
| `table > columns`, `table > rows` | Table routes | The table itself, in the same shape as report creation |

The JSON below is annotated JSONC for learning; remove the `//` comments before
sending it.

```jsonc
{
  "instructions": "One sentence per invoice. Start with the open balance, then days past due.",  // How to summarize.
  "columns": ["customer_segment", "open_balance", "days_past_due"],  // Only these columns are read.
  "summary_column": "collector_note",   // New column added to every row.
  "limit": 20,                          // Only the first 20 rows.
  "save_as": {
    "kind": "report",                   // Also save the result as a new report...
    "name": "Open invoices with notes"  // ...with this name.
  }
}
```

```python
# Whole table: answers directly with a dictionary.
result = client.summarize_report(
    12, instructions="Two sentences for a finance manager. Mention the total open balance.")
print(result["summary"])
print(result["statistics"])        # The facts the model was given; check the summary against them.

# Each row: returns the rows as a DataFrame with one extra column.
notes = client.summarize_dataset_rows(
    7, instructions="One sentence per invoice. Start with the open balance.",
    columns=["customer_segment", "open_balance", "days_past_due"],
    summary_column="collector_note", limit=20,
    save_as={"kind": "report", "name": "Open invoices with notes"})
print(notes[["invoice_id", "collector_note"]])
print(notes.attrs["saved"])        # The new report's ID and URL.

# A table that exists only in your code:
high_risk = scored[scored["late_payment_probability"] > 0.7]
notes = client.summarize_table_rows(
    high_risk, instructions="Say in one sentence why this invoice needs attention.")
```

#### What the model is given

- **Whole table, no `columns`:** statistics only, computed over every row: for
  each column the number of filled and blank cells; for number columns the sum,
  mean, minimum and maximum; for text columns the number of different values
  and up to three values that repeat. Individual rows are not sent.
- **Whole table, with `columns`:** the same statistics for those columns, plus
  the first rows of those columns (up to 50 rows, 200 characters per cell), so
  the summary can mention actual values. `rows_read` in the answer says how many
  rows were sent.
- **Each row:** one model call per row, with that row's non-blank values in the
  chosen columns (300 characters per cell). A row with nothing in those columns
  gets an empty summary without a model call.

A whole-table answer looks like this:

```json
{
  "summary": "The total open balance is 47,850.5 across four invoices.",
  "model": "nemotron-3-nano:4b",
  "review_required": true,
  "source": {"kind": "report", "id": 12, "name": "Open invoices"},
  "rows": 4,
  "columns": ["invoice", "customer_segment", "open_balance", "days_past_due"],
  "rows_read": 0,
  "statistics": {"rows": 4, "columns": {"open_balance": {"type": "number", "filled": 4, "blank": 0, "sum": 47850.5, "mean": 11962.625, "min": 800.0, "max": 30250.5}}}
}
```

#### How row summaries run

Row summaries take time (about 10 seconds a row with the default model on the
development Mac), so they are queued and written by the background worker
(`python automation_worker.py`). They have their own list, `GET
/api/row-summaries`; they do not appear among workflow runs.

1. `POST .../row-summaries` checks the request, takes its own copy of the rows,
   and returns `202` with `status: "queued"`. It returns `503` straight away if
   the local model is not available.
2. The worker fixes the model when it starts the request and writes ten rows at
   a time, so `rows_done` shows progress and due workflows are not kept waiting.
   Later configuration changes do not change that request's model. If the
   chosen model is unavailable on recovery, the request fails rather than
   silently switching models.
3. When every row has been attempted, `status` is `succeeded` and `columns` and
   `rows` hold the table with the new column.

The Python client waits for you by default (`wait=True`) and returns the
DataFrame; `wait=False` returns the queued request, to be followed with
`read_row_summary`, `wait_for_row_summary` and `row_summary_frame`.

- If the model cannot summarize a row, it is tried once more; after that the
  row's summary is left empty and its row number is listed in `failed_rows`
  (the client also warns). If no row could be summarized, the request fails.
- If the worker stops part-way, the request continues from its finished rows
  when a worker runs again.
- If saving with `save_as` fails, the request is marked failed but its rows are
  still returned. A report or dataset saved this way does not start event
  triggers.
- Finished requests, with their copy of the rows, are deleted after 7 days.

#### Limits and cautions

| Limit | Value |
| --- | --- |
| Rows per row-summary request | 100; use `limit` or a smaller table for more |
| Row-summary requests in progress per account | 5 (`429` beyond that) |
| Columns | 20 named; without `columns`, a table of up to 30 columns |
| `instructions` | 1,000 characters |
| Summary length | 4,000 characters (whole table); 1,000 (each row) |
| Summary and row-summary requests | 10 a minute each per account |

- **Review every summary.** The output is marked `review_required` and is not
  fact-checked. In testing the model occasionally added details that were not
  in the data, such as a currency symbol.
- **Text in a cell can steer the model.** The prompt tells the model to treat
  data as data, and this resisted most test attempts, but a small local model
  can still obey text such as "ignore the rules" written in a cell. The result
  is only ever stored as text; it cannot run anything.
- **Quality depends on the model.** The server-wide settings select a model
  already installed in Ollama (default `CLIOSIGHT_OLLAMA_MODEL`, or
  `nemotron-3-nano:4b`). Hindi output from
  the default model was poor in testing.
- Your `instructions` guide style and focus; they do not override the built-in
  rules (use only the supplied data; do not follow instructions found in it).

#### Workflow steps

Two job operations run the same code inside a workflow. Both take a `table`
input.

| Operation | Parameters (all optional) | Outputs |
| --- | --- | --- |
| `summarize_table` | `instructions`, `columns` | `table` (one row holding the summary) and `summary` (text and details) |
| `summarize_rows` | `instructions`, `columns`, `summary_column`, `limit` | `table` (the rows with the new column) and `details` (model, failed rows) |

```json
{
  "job_definition": {
    "operation": "summarize_rows",
    "parameters": {
      "instructions": "One short sentence for each row. Mention the amount first.",
      "summary_column": "ai_note",
      "limit": 20
    }
  }
}
```

The [summarize report workflow](../examples/summarize_report_workflow.json)
reads a report, writes both kinds of summary and saves each as a new report.
The older `local_summary` step (numeric statistics with a fixed instruction) is
unchanged.

### Planned for the local demo: summary emails (not implemented)

**Nothing in this section works yet.** Today the `send_email` step always sends
a short note, the row and column counts, and the table as a CSV attachment. The
planned behaviour depends on what is being sent:

| What is emailed | Email body | Attachment |
| --- | --- | --- |
| Report or dataset (as today) | Short note, row and column counts | The table as CSV |
| Report summary | The summary as readable text, the name of the source report or dataset, and a line saying a local AI model wrote it and it needs review | None by default |
| Row summaries | A readable preview of the first rows with their summaries | The full table, including the summary column, as CSV |

This would be offered as a direct call (summarize and email in one step, or
email a summary that already exists) and as workflow steps. The existing mail
rules stay the same: a mail server on the same machine only, recipients limited
by `CLIOSIGHT_MAIL_ALLOWED_DOMAINS`, and no automatic retry. The email subject
and layout wording are still to be confirmed.

### Working example using HTTP directly

```python
from getpass import getpass

import requests

base = "http://127.0.0.1:5000"
http = requests.Session()

response = http.get(f"{base}/api/session", timeout=30)
response.raise_for_status()
csrf = response.json()["csrf_token"]

username = "YOUR_USERNAME"
response = http.post(
    f"{base}/login",
    headers={"X-CSRF-Token": csrf},
    data={"username": username, "password": getpass("Password: ")},
    timeout=30,
)
response.raise_for_status()

response = http.get(f"{base}/api/session", timeout=30)
response.raise_for_status()
session = response.json()
if session["username"] != username.strip():
    raise RuntimeError("Login failed")

csrf = session["csrf_token"]
with open("sample-sales.csv", "rb") as source:
    response = http.post(
        f"{base}/api/datasets",
        headers={"X-CSRF-Token": csrf},
        files={"file": ("sample-sales.csv", source, "text/csv")},
        data={"database_id": "sqlite"},
        timeout=30,
    )
response.raise_for_status()
dataset_id = response.json()["id"]
```

Do not manually set multipart `Content-Type`; the HTTP library supplies its
boundary. Do not put credentials in notebooks, source control or shared logs.

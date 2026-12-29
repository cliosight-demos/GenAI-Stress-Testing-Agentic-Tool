# API notebooks and endpoint index

[Back to the guide index](api-guide.md).

### Private notebooks

Use an authenticated session and `X-CSRF-Token` for writes. POST and PUT take
one multipart `file` (.ipynb, UTF-8 Jupyter v4 with Python metadata). Both
return `id`, `name` and `size_bytes`. The stored copy excludes execution counts,
outputs and extra metadata; attachments are rejected. Source is displayed as
text and is never executed by Cliosight.

Defaults: 5 MiB per file, 250 cells, 50 KiB per cell and 500 KiB of Python
source (UTF-8). The 10-notebook limit counts blank notebooks created in the
dashboard and uploads, but not the provided demos, with a secondary 250 MiB
cap on stored copies. Administrators may lower these limits before starting the
app using `CLIOSIGHT_LIMIT_NOTEBOOKS` (1–10),
`CLIOSIGHT_LIMIT_NOTEBOOK_FILE_KB` (1–5120 KiB), and
`CLIOSIGHT_LIMIT_NOTEBOOK_STORAGE_MB` (1–250 MiB). Settings apply per account.

The default file and count limits constrain stored files to 50 MiB.
Invalid input returns 400, oversize uploads 413 and quota conflicts 409.
Local demos and JupyterLab working copies are separate from this API; the
separate Lab server can change its files without these limits being enforced.

`POST /api/notebooks/{id}/verify` requires the same authenticated session and
CSRF token. It checks every code cell independently with the Python compiler
used by the Cliosight process, without executing the resulting code objects.
`valid` is true only when each cell compiles and no policy findings are
reported. The checker uses the following import-root allowlist:

```text
__future__, automation, automation_jobs, builtins, collections, csv, datetime,
decimal, fractions, functools, getpass, io, itertools, json, math, matplotlib,
numpy, operator, os, pandas, pathlib, PIL, plotly, random, re, requests, scipy,
seaborn, shutil, sklearn, statistics, statsmodels, string, sympy, tempfile,
textwrap, time, typing, uuid, warnings, openpyxl, IPython, cliosight_client,
data_preparation, finance_collections_demo, finance_demo_data
```

Explicit imports of `GenAIStressClient`, `build_scoreboard`, `load_items`,
`load_run`, `run`, `save_run`, and `compare_runs` from `cliosight.sdk` are also accepted.
The read-only client reads archived GenAI runs; `build_scoreboard` aggregates
saved records without inference. The execution functions can
call configured models, write local files, invoke the code sandbox, and send
reports; static approval does not mean they have no side effects.

Both local web interfaces expose `/python-sdk` documentation and a download of
`genai_scoreboard.ipynb`. That notebook previews synthetic scores by default,
then optionally reads real GenAI archives and persists a new Cliosight report
using both Python clients. It does not activate a schedule.

Wildcard imports are flagged. The static policy also flags direct calls to
dynamic code APIs (`eval`, `exec`, `compile`, `__import__`), process launch and
management (`os.system`/`popen`/`exec*`/`spawn*`/`fork*`, subprocess, socket,
ctypes and multiprocessing), IPython shell/magic methods, selected destructive
file APIs, direct `requests` network methods, pickle/marshal loaders,
`pandas.read_pickle`, `pandas.read_csv`/`read_excel`/`read_feather`/`read_html`/
`read_json`/`read_parquet` when the first argument is a literal HTTP(S) URL, and
`numpy.load` unless `allow_pickle=False` is explicit. These checks cover visible
syntax and common aliases, not every indirect or dynamically constructed call.

They do not resolve whether an approved module is installed.

The checker does not understand Jupyter/IPython magics, variable/import
resolution, data types, cross-cell execution order or runtime behavior.
Violations make `valid` false, but this only blocks the static verification
result: it does not prevent opening/running the notebook in JupyterLab. A
passing check is not a safety assessment or execution isolation. IDs are
owner-scoped; missing and other users' notebooks return 404.

The response includes the notebook `id` and `name`, `valid`, `checked_cells`,
`syntax_errors` (`cell`, `line`, `column`, `message`), `policy_violations`
(`cell`, `line`, `rule`, `message`), `scope`,
`policy: "cliosight-python-static-v1"`, and `execution_performed: false`.

```python
item = client.upload_notebook("analysis.ipynb")
print(client.list_notebooks())
source = client.read_notebook(item["id"])
verification = client.verify_notebook(item["id"])
content = client.download_notebook(item["id"])  # bytes
client.replace_notebook(item["id"], "revised.ipynb")
client.delete_notebook(item["id"])  # permanent; local Lab copies remain
```

## 3. Current prototype: endpoint index

All private resources are owner-only. Missing and other users' resource IDs
both return `404`.

| Method | Path | Successful result |
| --- | --- | --- |
| GET | `/api/session` | `200` session information; anonymous allowed |
| GET | `/api/notebooks` | `200` notebook metadata list under `notebooks` |
| POST | `/api/notebooks` | `201` stored notebook metadata |
| GET | `/api/notebooks/{id}` | `200` source-only notebook JSON |
| PUT | `/api/notebooks/{id}` | `200` replacement metadata |
| POST | `/api/notebooks/{id}/verify` | `200` static Python syntax and imports/API policy result; no code execution |
| GET | `/api/notebooks/{id}/download` | `200` source-only notebook attachment |
| DELETE | `/api/notebooks/{id}` | `204` deleted |
| GET | `/api/datasets` | `200 {"datasets": [...]}` |
| POST | `/api/datasets` | `201 {"id": 1}`; multipart CSV upload |
| GET | `/api/datasets/{dataset_id}` | `200` metadata, columns and all saved rows |
| PUT | `/api/datasets/{dataset_id}` | `200 {"id": 1, "mode": "replace"}` |
| POST | `/api/datasets/{dataset_id}/prepare` | `201` new dataset link and quality summary |
| POST | `/api/datasets/{dataset_id}/ml-prepare` | `201` three dataset links and learned parameters |
| POST | `/api/ml/jobs` | `202` queued machine-learning job |
| GET | `/api/ml/jobs/{job_id}` | `200` owned job status and result |
| GET | `/api/ml/models` | `200` owned model metadata |
| DELETE | `/api/ml/models/{model_id}` | `204` deleted model |
| GET | `/api/reports` | `200 {"reports": [...]}` |
| POST | `/api/reports` | `201` report ID, new source dataset ID and private URL |
| GET | `/api/reports/{report_id}` | `200` snapshot metadata, columns and all rows |
| POST | `/api/reports/{report_id}/rows` | `200 {"id": 1, "rows_added": 2}` |
| DELETE | `/api/reports/{report_id}` | `204`, no response body |
| GET | `/api/public/reports/{token}` | `200` complete shared snapshot; no login |

Lists are ordered by descending ID. There is no pagination, filtering,
workspace concept, API version prefix or stable rate-limit contract.

### Dataset and report representation

An owned dataset read returns:

```json
{
  "id": 1,
  "name": "sales.csv",
  "database_id": "sqlite",
  "columns": ["region", "amount"],
  "rows": [["West", "120.50"], ["East", ""]]
}
```

An owned or public report read returns `id`, `name`, `columns` and `rows`; it
does not include `database_id`, the source ID or saved SQL. List reports to get
`source_dataset_id`, `saved_sql` and the private browser `url`.

Write bodies use positional rows:

```json
{
  "columns": ["region", "amount"],
  "rows": [["West", 120.5], ["East", null]],
  "mode": "append"
}
```

`mode` applies only to dataset PUT and defaults to `replace`. Both replacement
and append require the exact existing column names **in the same order**.
Appending to a report changes only its snapshot, not its source dataset.

### Data types and limits

- Storage is CSV/text. JSON writes accept strings, finite numbers, booleans and
  null, but original scalar types are not preserved. Null becomes an empty field;
  JSON reads return strings. An empty string and a former null are indistinguishable.
- The Python client stringifies non-missing scalar DataFrame values before
  sending them and maps missing values to null. Convert returned columns yourself
  when numeric types are needed.
- CSV files must have a `.csv` filename, UTF-8 encoding (optional BOM), a header,
  and consistent row widths.
- At most 200 columns; headers must be nonblank, NUL-free and unique ignoring case.
- MySQL names additionally have a 64-character column-name limit and reserve
  `__cliosight_row_id`. `database_id` is `sqlite` or `mysql`, not a cloud connection.
- The **entire incoming request** is limited to 5 MiB (5,242,880 bytes), including
  multipart/JSON overhead. JSON-derived CSV and preparation/report output each
  have a separate 5 MiB serialized-CSV check.
- JSON row bodies permit at most 100,000 rows. Append checks the combined result.
  Preparation and ML source data are capped at 100,000 rows, and SQL report
  results at 100,000 rows.
- CSV upload does **not** explicitly enforce that row cap. A CSV fitting the
  request limit may contain more rows, and later preparation can reject it.
- Browser previews show 100 rows; API reads return all saved rows. SQL editor
  results show at most 500 rows; creating/rebuilding snapshots rejects more than
  100,000 result rows instead of saving a truncated report.
- JSON endpoints require `Content-Type: application/json` and a JSON object,
  except multipart upload. Unknown fields are rejected for preparation requests
  and their options, but ignored by dataset PUT and report create/append.

### Snapshot and working-copy semantics

Dataset API reads and downloads use saved data. Web-editor SQL edits create a
working copy until saved or discarded. Dataset PUT returns `409` while a working
copy exists; preparation returns `400` for the same condition.

`POST /api/reports` accepts rows, not a dataset reference or SQL query. It creates
a new source dataset and a report snapshot with saved SQL `SELECT * FROM data`.
Filtering a DataFrame locally does not record that pandas expression as SQL.

Changing or deleting a source dataset does not rewrite an existing snapshot.
Deleting a report leaves its source dataset intact. Re-running report SQL in
the web app replaces its snapshot from its source and can remove rows that were
previously appended directly to the snapshot.

The workspace's **Add a report** browser action copies a public report from the
same server into a private snapshot and a separate SQLite source dataset owned by
the current user. It copies all saved rows, not just the preview, and does not
inherit the original SQL, source reference or public-sharing settings. Its SQL
starts as `SELECT * FROM data`. The copy survives changes, revocation and
deletion of the original.

The link must be public at import time; external URLs,
private report paths and query/fragment URLs are rejected without fetching them.

Ordinary 100,000-row and 5 MiB serialized-CSV limits apply.

Dataset PUT replacement and report append are not version-conditional. There
are no idempotency keys; retrying an upload, creation, preparation or append can
create duplicates. Do not automatically retry mutations after an uncertain timeout.

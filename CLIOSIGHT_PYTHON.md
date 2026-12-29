# Cliosight Python and notebooks

[Back to the guide index](CLIOSIGHT_GUIDE.md).

## CLI and Python client

Start the web app and create an account first. Then:

```sh
python cli.py login YOUR_USERNAME
python cli.py upload path/to/data.csv
python cli.py upload path/to/data.csv --database mysql
python cli.py list
python cli.py read 1
```

The CLI stores its login cookie in `~/.cliosight-demo/cookies.txt` with
owner-only permissions. Delete this file to sign out of the CLI. `--url` and
`--cookies` can be specified before the command.

### Jupyter notebook

#### Create and manage notebooks

Under **Reports**, the **Python notebooks** list shows the three local demos
and your private notebooks. **Add a Python notebook** takes a name, adds
`.ipynb` if needed and creates one empty Python code cell. Locally, it opens
a working copy in a new JupyterLab tab. **Upload a notebook** stores a
source-only copy of an existing file. Both share the 10-notebook limit;
the provided demos do not count. Use **Manage** to inspect, replace or delete a notebook. See the
[upload limits and SDK](docs/api-guide.md#private-notebooks).

The administrator can lower the account notebook count, stored size and upload
size limits with the environment settings documented there. They do not enforce
limits on the separately running JupyterLab server or its working copies.

**Download** on each notebook row saves the demo original or the stored upload.
For unsynced edits to an uploaded notebook, download its working copy from JupyterLab.
**Delete** on an uploaded notebook asks for confirmation and removes only the
stored upload. Local JupyterLab copies remain. On a demo, **Delete** hides it
from your account's list without changing the original
file or anyone else's list.

#### Verify before execution

On a private notebook's **Manage** page, **Verify Python code** checks each code
cell with the current Cliosight Python compiler and static imports/API policy,
without executing it. It reports syntax and compile-time scope errors, rejects
imports outside the configured allowlist, and flags selected risky calls such
as dynamic evaluation, process launch, IPython shell methods, network requests
and destructive file operations.

It cannot reliably identify all unsafe or
indirect behavior. A passing result is not a safety assessment or execution
isolation. Review code and only run trusted notebooks.

#### Managed kernels and isolation limits

**Open in JupyterLab** targets a verified managed server on
`http://localhost:8889` and may require a separate Jupyter sign-in. Its Python
kernel applies the same best-effort static policy before execution, including
across cells in the same kernel. The policy is not a sandbox and cannot prevent
all unsafe or indirect behavior.

Terminals and arbitrary external kernels are
disabled. An administrator may explicitly set `CLIOSIGHT_GENAI_PYTHON` to an
absolute Python executable path before starting the managed server to expose
one additional checked kernel, **Cliosight GenAI (checked)**; restart a running
managed server safely to load the setting. The normal checked kernel is
unchanged, and both kernels use the same policy.

An independent JupyterLab server, including any existing server on port 8888,
is outside these checks; it is not stopped or modified.

#### Sign-in and working copies

Sign in to JupyterLab in the same browser first. The primary account can use
**Change JupyterLab password** to set one server-wide password after verifying
their Cliosight account password. Saving restarts only the managed process
and signs out its Lab sessions. An independently running Lab may retain its
previous in-memory password until restarted. There are no separate per-notebook
passwords. This password does not add sharing, file encryption or code isolation.

Demo links open the original files. Opening an upload creates a local working
copy under `notebook-work/` and reopens it without overwriting edits. Use
Replace to save edits back to Cliosight. Working copies are outside account
quotas and remain after replacement or deletion; remove them in Lab when done.

This integration is for a single trusted local user only. Lab can access
project files and is not an isolated runtime. Never run untrusted notebooks.
Local links are disabled in hosted mode.

#### Install and check the demo

Install the optional notebook tools in the project virtual environment and
start managed JupyterLab from the project directory:

```sh
python -m pip install -r requirements-jupyter.txt
.venv/bin/python -m managed_jupyter --root "$PWD" --port 8889
```

Open `notebooks/cliosight_methods_demo.ipynb` and select the managed Python kernel.
It demonstrates the client's dataset/report and native data-preparation workflows
(upload, quality checks, cleaning, ML splits, augmentation, reports, dataset
writes and MySQL) and verifies the results with assertions. The notebook uses
the local `cliosight_client.py` module; it is not a separately published
package. It prompts for your username and a hidden password. Each run adds new
datasets and reports to your account; there is no dataset-delete API yet, so
remove extras in the web app.

The three demo notebooks also include individually selectable SDK examples.
Set `EXAMPLE` to the desired method and run its cell. Some require the worker,
an installed model, a local SMTP server, or an account with the appropriate
permissions. Email and destructive examples require confirmation.

#### Read and write reports from Python

In Python or Jupyter, a user can read a report link, process its data, and
create a new report without saving a CSV file locally:

```python
from getpass import getpass

import pandas as pd
from cliosight_client import CliosightClient

client = CliosightClient()
client.login("username", getpass("Password: "))

# Use a private report link from your account or a public report link.
df = client.read_report("http://127.0.0.1:5000/reports/1")
df["total"] = pd.to_numeric(df["total"], errors="raise")
processed = df[df["total"] > 100]

created = client.create_report("Processed sales", processed, database_id="mysql")
print(created["url"])  # Open this private report link in the web app.
```

The new report also creates a source dataset; `created["dataset_id"]` identifies
it. Other client operations:

```python
client.reports()                              # List your reports.
client.session_info()                         # Current username and CSRF token; do not log the token.
client.read_dataset(created["dataset_id"])    # Read a source dataset.
client.write_dataset(created["dataset_id"], processed, mode="replace")
client.write_dataset(created["dataset_id"], processed, mode="append")
client.append_report(created["url"], processed)
client.delete_report(created["url"])
```

`write_dataset` replaces data by default; `mode="append"` adds rows instead.
Both require the same columns in the same order. Writes fail if a dataset has
unsaved web-editor changes. `append_report` explicitly adds rows to the report
snapshot; it does not change its source dataset. Deleting a report leaves its
source dataset intact. Creating or updating a dataset does not automatically
change existing report snapshots.

The client uses a local session and handles CSRF tokens for write requests.
Values are stored as text, and missing values become empty CSV fields; convert
columns with pandas when numeric types are needed. Columns must be named
strings. Data and reports are limited to 100,000 rows and 5 MB. No production
authentication, network deployment, or real Cliosight API integration is
provided. The local API's JSON format is provisional and is not the existing
Cliosight API format.

The prototype API provides `GET /api/datasets`, `GET` and `PUT
/api/datasets/<id>`, `GET` and `POST /api/reports`, `GET` and `DELETE
/api/reports/<id>`, `POST /api/reports/<id>/rows`, and `GET
/api/public/reports/<token>`. JSON data uses `columns` and `rows` arrays;
writes require a session and the `X-CSRF-Token` returned by `GET /api/session`.
Public report reads require a valid public link, but no login.

### Background machine learning

With `requirements-automation.txt` installed and `python automation_worker.py`
running for the same instance, the Python client can train logistic classifiers
and ridge regressors, predict, evaluate, and run k-means clustering. Work is
queued and account-scoped:

```python
job = client.train_classifier(train_id, "outcome", ["amount", "region"])
model_id = client.wait_for_ml_job(job["id"])["result"]["model_id"]
job = client.evaluate_model(model_id, test_id, "outcome")
print(client.wait_for_ml_job(job["id"])["result"])
```

Use separate training and test datasets. See the [API guide](docs/api-guide.md#machine-learning-jobs)
for all methods, preprocessing, limits, results, model deletion, and backups.

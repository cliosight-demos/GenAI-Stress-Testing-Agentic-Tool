# API data preparation and machine learning

[Back to the guide index](api-guide.md).

## 4. Current prototype: preparation

### Basic preparation

```json
{
  "name": "Cleaned sales",
  "options": {
    "trim": true,
    "fill_missing": "unknown",
    "deduplicate": true,
    "duplicate_rows": 0,
    "seed": 42
  }
}
```

Send to `POST /api/datasets/{dataset_id}/prepare`.

Operations run in order: trim cells, fill blank/whitespace-only cells,
remove exact duplicate rows, then randomly duplicate existing rows.

Defaults: no trim, no fill, no deduplication, zero extra rows, seed `0`.
`fill_missing: null` disables filling; other values must be nonblank strings.
`duplicate_rows` must be a nonnegative integer and output must fit the limits.
Duplicating from an empty dataset fails. This is resampling, not new synthetic data.

The new dataset uses the source database; the source is unchanged:

```json
{
  "id": 2,
  "url": "http://127.0.0.1:5000/datasets/2",
  "summary": {
    "before": {
      "rows": 3,
      "duplicate_rows": 1,
      "missing_by_column": {"region": 0, "amount": 1}
    },
    "after": {
      "rows": 2,
      "duplicate_rows": 0,
      "missing_by_column": {"region": 0, "amount": 0}
    }
  }
}
```

### ML preparation

Send `name` and `options` to
`POST /api/datasets/{dataset_id}/ml-prepare`.

| Option | Default | Meaning |
| --- | --- | --- |
| `train_percent` | `70` | Positive integer percentage |
| `validation_percent` | `15` | Positive integer; sum with training must be below 100 |
| `seed` | `0` | Integer shuffle/resampling seed |
| `numeric_columns` | `[]` | Distinct existing numeric feature names |
| `categorical_columns` | `[]` | Distinct existing feature names to one-hot encode |
| `imputation` | `"none"` | `none`, `mean` or `median` |
| `scaling` | `"none"` | `none`, `standard` or `minmax` |
| `target_column` | `null` | Existing target name, required for balancing |
| `balance` | `false` | Oversample training classes to the largest training class |

Names are trimmed; basic preparation names allow 200 characters, ML names 180.
The new ML datasets are named `<name> - train`, `<name> - validation`,
and `<name> - test`.

Training and validation sizes are rounded down; test receives the remaining
rows. Every partition must contain at least one row. The split is random,
not stratified, group-aware or time-aware.

Rules:

- Numeric, categorical and target columns cannot overlap.
- Numeric columns require at least one of imputation/scaling. Conversely,
  imputation/scaling requires numeric columns.
- Numeric values must parse to finite floats. A numeric column with no present
  training values fails; missing values without imputation fail in any split.
- Mean/median and scaling parameters are fitted on training data only.
  Standard scaling uses training population deviation; min-max uses training
  minimum and range. Zero-variation scaling fails.
- Training categories are sorted. Output names are `<column>__0`, `__1`, etc.,
  followed by `<column>__unknown`. A category absent from training activates the
  unknown indicator. Blank strings are categories unless handled beforehand.
- Encoding cannot exceed 200 columns or cause case-insensitive name collisions.
- Balancing requires nonblank target labels, at least two source classes, and
  every source class must appear in training. Only training is oversampled.
- Input and transformed outputs are bounded by 2,000,000 cells. Each output
  dataset must also fit the ordinary row, column and serialized-size limits.

The response contains:

```json
{
  "datasets": {
    "train": {"id": 3, "url": "http://127.0.0.1:5000/datasets/3"},
    "validation": {"id": 4, "url": "http://127.0.0.1:5000/datasets/4"},
    "test": {"id": 5, "url": "http://127.0.0.1:5000/datasets/5"}
  },
  "summary": {
    "rows": {"train": 7, "validation": 1, "test": 2},
    "numeric_parameters": {},
    "categories": {}
  }
}
```

`numeric_parameters` maps each selected column to `impute_value`, `offset` and
`scale`; `categories` maps each encoded column to its ordered training categories.
These are informational parameters, not a persisted/reloadable preprocessing
model. No tensors, framework datasets or trained models are returned.

### Machine-learning jobs

The local server queues jobs in its SQLite database; start `python
automation_worker.py` using the same instance and install
`requirements-automation.txt` in the worker environment. The client methods
`train_classifier(dataset_id, target_column, feature_columns)`,
`train_regressor(dataset_id, target_column, feature_columns)`,
`predict(model_id, dataset_id)`, `evaluate_model(model_id, dataset_id,
target_column)` and `cluster(dataset_id, feature_columns, n_clusters)`
return a queued job, not the result. `read_ml_job(id)` reads it;
`wait_for_ml_job(id, timeout=300, poll_seconds=2)` returns a succeeded job or
raises `RuntimeError` on failure and `TimeoutError` if still pending.
`ml_models()` lists saved models and `delete_ml_model(id)` deletes one.

```python
job = client.train_classifier(train_id, "outcome", ["amount", "region"])
model_id = client.wait_for_ml_job(job["id"])["result"]["model_id"]
job = client.evaluate_model(model_id, test_id, "outcome")
print(client.wait_for_ml_job(job["id"])["result"])
job = client.predict(model_id, test_id)
predictions = client.wait_for_ml_job(job["id"])["result"]["predictions"]
```

Train a logistic-regression classifier (2–20 labels) or ridge regressor
(finite numeric targets); clustering uses k-means with 2–10 clusters and
returns `labels` in input row order and `inertia`. Training returns
`model_id`, `kind`, `features` and `target`; prediction returns
`predictions` in input row order. Classifier evaluation returns `rows`,
`accuracy` and macro `f1_macro`; regressor evaluation returns `rows`, `mae`,
`mse`, and `r2` when at least two rows are supplied. Evaluate on separate
held-out data to avoid misleading training-set scores. This is a prototype,
not a guarantee of model quality.

Features whose nonblank training values all parse as finite numbers are
median-imputed and standardized using training statistics. Other features are
one-hot encoded, including blank values as a category; unseen categories
encode as all zeros. Blank targets are rejected. Feature names must exist and
be distinct, with the target outside the features.

Limits per job are 5,000
rows, 20 features, 50 categories per feature, 100 encoded dimensions, 1,000
characters per selected cell, and 2 MiB for serialized selected data and job
payload. Training and clustering require at least two rows; prediction and
evaluation require at least one. Encoded results are also limited to 2 MiB.

Accounts may have at most five active jobs and 50 saved models. Jobs snapshot
saved dataset values at submission; deleting a model before a queued prediction
or evaluation runs causes that job to fail. Completed jobs are pruned after
seven days by the worker. Models persist until deleted. The worker requeues
jobs it detects were interrupted on the same host; restored active jobs
instead fail and must be resubmitted. Backups include models and job records;
see [account backups](account-backups.md).

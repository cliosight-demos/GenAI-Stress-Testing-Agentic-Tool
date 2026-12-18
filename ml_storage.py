"""Account-scoped ML jobs and safe JSON representations of fitted models."""

import json
import math
import warnings
from datetime import datetime, timedelta, timezone

import numpy as np


MAX_ROWS = 5000
MAX_FEATURES = 20
MAX_DIMENSIONS = 100
MAX_CATEGORIES = 50
MAX_TABLE_BYTES = 2 * 1024 * 1024
MAX_ACTIVE = 5
MAX_MODELS = 50

SCHEMA = """
    CREATE TABLE IF NOT EXISTS ml_models (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        owner_id INTEGER NOT NULL REFERENCES users(id),
        kind TEXT NOT NULL CHECK (kind IN ('classifier', 'regressor')),
        model_json TEXT NOT NULL,
        created_at TEXT NOT NULL
    );
    CREATE INDEX IF NOT EXISTS ml_models_owner ON ml_models(owner_id, id);
    CREATE TABLE IF NOT EXISTS ml_jobs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        owner_id INTEGER NOT NULL REFERENCES users(id),
        operation TEXT NOT NULL CHECK (operation IN
            ('train_classifier', 'train_regressor', 'predict', 'evaluate', 'cluster')),
        payload_json TEXT NOT NULL,
        status TEXT NOT NULL CHECK (status IN ('queued', 'running', 'succeeded', 'failed')),
        result_json TEXT,
        error TEXT,
        claimed_by TEXT,
        created_at TEXT NOT NULL,
        started_at TEXT,
        finished_at TEXT
    );
    CREATE INDEX IF NOT EXISTS ml_jobs_queue ON ml_jobs(status, id);
    CREATE INDEX IF NOT EXISTS ml_jobs_owner ON ml_jobs(owner_id, id);
"""


class QueueFull(RuntimeError):
    pass


def now():
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def validate_table(columns, rows, features, target=None, min_rows=1):
    if not isinstance(features, list) or not 1 <= len(features) <= MAX_FEATURES:
        raise ValueError(f"Choose 1-{MAX_FEATURES} feature columns.")
    if (not all(isinstance(name, str) and name and len(name) <= 200 for name in features)
            or len(set(features)) != len(features)):
        raise ValueError("Feature column names must be distinct, nonempty strings of at most 200 characters.")
    if target is not None and (not isinstance(target, str) or not target or target in features):
        raise ValueError("The target must be a nonempty column outside the features.")
    selected = features + ([target] if target is not None else [])
    if len(set(columns)) != len(columns) or any(name not in columns for name in selected):
        raise ValueError("Selected columns must exist and dataset column names must be unique.")
    if not min_rows <= len(rows) <= MAX_ROWS:
        raise ValueError(f"The dataset must contain {min_rows}-{MAX_ROWS} rows.")
    indices = [columns.index(name) for name in selected]
    data = [[row[index] for index in indices] for row in rows]
    if any(not isinstance(value, str) or len(value) > 1000 for row in data for value in row):
        raise ValueError("Selected values must be text of at most 1,000 characters.")
    encoded = json.dumps(data, ensure_ascii=False, allow_nan=False)
    if len(encoded.encode("utf-8")) > MAX_TABLE_BYTES:
        raise ValueError("Selected data exceeds the 2 MiB limit.")
    return data


def prepare_features(rows, names):
    spec = []
    for index, name in enumerate(names):
        values = [row[index].strip() for row in rows]
        present = [value for value in values if value]
        if not present:
            raise ValueError(f"Feature {name!r} contains no values.")
        try:
            numbers = [float(value) for value in present]
        except ValueError:
            levels = sorted(set(values))
            if len(levels) > MAX_CATEGORIES:
                raise ValueError(f"Feature {name!r} exceeds {MAX_CATEGORIES} categories.")
            spec.append({"name": name, "kind": "categorical", "levels": levels})
        else:
            if not all(math.isfinite(value) for value in numbers):
                raise ValueError(f"Feature {name!r} contains non-finite numbers.")
            with np.errstate(over="ignore", invalid="ignore"):
                median = float(np.median(numbers))
                filled = np.array([float(value) if value else median for value in values])
                mean, scale = float(filled.mean()), float(filled.std())
            if not all(math.isfinite(value) for value in (median, mean, scale)):
                raise ValueError(f"Feature {name!r} is outside the supported numeric range.")
            spec.append({"name": name, "kind": "numeric", "median": median,
                         "mean": mean, "scale": scale or 1.0})
    dimensions = sum(1 if item["kind"] == "numeric" else len(item["levels"]) for item in spec)
    if dimensions > MAX_DIMENSIONS:
        raise ValueError(f"Encoded features exceed {MAX_DIMENSIONS} dimensions.")
    return spec, transform(rows, spec)


def transform(rows, spec):
    columns = []
    for index, item in enumerate(spec):
        values = [row[index].strip() for row in rows]
        if item["kind"] == "numeric":
            try:
                values = np.array([float(value) if value else item["median"] for value in values])
            except ValueError as exc:
                raise ValueError(f"Feature {item['name']!r} must contain numbers.") from exc
            if not np.isfinite(values).all():
                raise ValueError(f"Feature {item['name']!r} contains non-finite numbers.")
            with np.errstate(over="ignore", invalid="ignore"):
                scaled = (values - item["mean"]) / item["scale"]
            if not np.isfinite(scaled).all():
                raise ValueError(f"Feature {item['name']!r} is outside the supported numeric range.")
            columns.append(scaled[:, None])
        else:
            levels = {value: position for position, value in enumerate(item["levels"])}
            encoded = np.zeros((len(rows), len(levels)), dtype=float)
            for position, value in enumerate(values):
                if value in levels:
                    encoded[position, levels[value]] = 1.0
            columns.append(encoded)
    return np.concatenate(columns, axis=1)


def fit(kind, rows, features, target=None, n_clusters=None):
    from sklearn.cluster import KMeans
    from sklearn.exceptions import ConvergenceWarning
    from sklearn.linear_model import LogisticRegression, Ridge
    from threadpoolctl import threadpool_limits

    spec, x = prepare_features(rows, features)
    try:
        with threadpool_limits(limits=1), warnings.catch_warnings():
            warnings.simplefilter("error", ConvergenceWarning)
            if kind == "cluster":
                if np.unique(x, axis=0).shape[0] < n_clusters:
                    raise ValueError("The dataset has fewer distinct rows than clusters.")
                estimator = KMeans(n_clusters=n_clusters, random_state=42, n_init=5, max_iter=100)
                labels = estimator.fit_predict(x)
                return {"labels": labels.tolist(), "inertia": float(estimator.inertia_)}
            raw_target = [row[len(features)].strip() for row in rows]
            if not all(raw_target):
                raise ValueError("Target values must not be blank.")
            if kind == "classifier":
                if any(len(value) > 200 for value in raw_target):
                    raise ValueError("Classification labels must be at most 200 characters.")
                if not 2 <= len(set(raw_target)) <= 20:
                    raise ValueError("Classification requires 2-20 distinct labels.")
                estimator = LogisticRegression(max_iter=500, random_state=42)
                estimator.fit(x, raw_target)
            elif kind == "regressor":
                try:
                    values = np.array([float(value) for value in raw_target])
                except ValueError as exc:
                    raise ValueError("Regression targets must be numeric.") from exc
                if not np.isfinite(values).all():
                    raise ValueError("Regression targets must be finite.")
                estimator = Ridge(alpha=1.0)
                estimator.fit(x, values)
            else:
                raise ValueError("Unsupported model type.")
    except ConvergenceWarning as exc:
        raise ValueError("Model training did not converge.") from exc
    model = {"version": 1, "kind": kind, "features": spec, "target": target,
             "coefficients": np.asarray(estimator.coef_).tolist(),
             "intercept": np.asarray(estimator.intercept_).tolist()}
    if kind == "classifier":
        model["classes"] = estimator.classes_.tolist()
    json.dumps(model, allow_nan=False)
    return model


def validate_model(model):
    if not isinstance(model, dict) or model.get("version") != 1 or model.get("kind") not in ("classifier", "regressor"):
        raise ValueError("Unsupported ML model format.")
    spec = model.get("features")
    if not isinstance(spec, list) or not 1 <= len(spec) <= MAX_FEATURES:
        raise ValueError("Invalid ML model features.")
    dimensions, names = 0, set()
    for feature in spec:
        if not isinstance(feature, dict):
            raise ValueError("Invalid ML model feature.")
        name, kind = feature.get("name"), feature.get("kind")
        if not isinstance(name, str) or not name or len(name) > 200 or name in names:
            raise ValueError("Invalid ML model feature name.")
        names.add(name)
        if kind == "numeric":
            values = [feature.get(key) for key in ("median", "mean", "scale")]
            if (not all(type(v) in (int, float) and math.isfinite(v) for v in values)
                    or values[2] <= 0):
                raise ValueError("Invalid ML model numeric transformation.")
            dimensions += 1
        elif kind == "categorical":
            levels = feature.get("levels")
            if (not isinstance(levels, list) or not 1 <= len(levels) <= MAX_CATEGORIES
                    or not all(isinstance(v, str) and len(v) <= 1000 for v in levels)
                    or len(set(levels)) != len(levels)):
                raise ValueError("Invalid ML model categories.")
            dimensions += len(levels)
        else:
            raise ValueError("Invalid ML model feature type.")
    if dimensions > MAX_DIMENSIONS or not isinstance(model.get("target"), str) or not model["target"]:
        raise ValueError("Invalid ML model dimensions or target.")
    coefficients, intercept = model.get("coefficients"), model.get("intercept")
    if model["kind"] == "classifier":
        classes = model.get("classes")
        if (not isinstance(classes, list) or not 2 <= len(classes) <= 20
                or not all(isinstance(c, str) and c and len(c) <= 200 for c in classes)
                or len(set(classes)) != len(classes)):
            raise ValueError("Invalid ML model labels.")
        n_rows = 1 if len(classes) == 2 else len(classes)
        if (not isinstance(coefficients, list) or len(coefficients) != n_rows
                or not isinstance(intercept, list) or len(intercept) != n_rows
                or any(not isinstance(row, list) or len(row) != dimensions for row in coefficients)):
            raise ValueError("Invalid ML model coefficients.")
        values = [v for row in coefficients for v in row] + intercept
    else:
        if not isinstance(coefficients, list) or len(coefficients) != dimensions:
            raise ValueError("Invalid ML model coefficients.")
        values = coefficients + [intercept]
    if not all(type(v) in (int, float) and math.isfinite(v) for v in values):
        raise ValueError("Invalid ML model coefficients.")


def predict(model, rows):
    validate_model(model)
    x = transform(rows, model["features"])
    with np.errstate(over="ignore", invalid="ignore"):
        scores = x @ np.asarray(model["coefficients"]).T + np.asarray(model["intercept"])
    if not np.isfinite(scores).all():
        raise ValueError("Prediction is outside the supported numeric range.")
    if model["kind"] == "regressor":
        return scores.tolist()
    classes = model["classes"]
    indices = (scores[:, 0] > 0).astype(int) if scores.shape[1] == 1 else scores.argmax(axis=1)
    return [classes[index] for index in indices]


def evaluate(model, rows):
    from sklearn.metrics import accuracy_score, f1_score, mean_absolute_error, mean_squared_error, r2_score

    predictions = predict(model, rows)
    actual = [row[len(model["features"])].strip() for row in rows]
    if not all(actual):
        raise ValueError("Evaluation targets must not be blank.")
    if model["kind"] == "classifier":
        return {"rows": len(rows), "accuracy": float(accuracy_score(actual, predictions)),
                "f1_macro": float(f1_score(actual, predictions, average="macro", zero_division=0))}
    try:
        actual = np.asarray([float(value) for value in actual])
    except ValueError as exc:
        raise ValueError("Regression targets must be numeric.") from exc
    if not np.isfinite(actual).all():
        raise ValueError("Regression targets must be finite.")
    metrics = {"rows": len(rows), "mae": float(mean_absolute_error(actual, predictions)),
               "mse": float(mean_squared_error(actual, predictions))}
    if len(rows) >= 2:
        metrics["r2"] = float(r2_score(actual, predictions))
    json.dumps(metrics, allow_nan=False)
    return metrics


def create_job(connection, owner_id, operation, payload):
    encoded = json.dumps(payload, ensure_ascii=False, allow_nan=False)
    if len(encoded.encode("utf-8")) > MAX_TABLE_BYTES:
        raise ValueError("Machine-learning job data exceeds the 2 MiB limit.")
    active = connection.execute(
        "SELECT COUNT(*) FROM ml_jobs WHERE owner_id=? AND status IN ('queued','running')",
        (owner_id,),
    ).fetchone()[0]
    if active >= MAX_ACTIVE:
        raise QueueFull(f"At most {MAX_ACTIVE} machine-learning jobs may be active per account.")
    cursor = connection.execute(
        "INSERT INTO ml_jobs (owner_id, operation, payload_json, status, created_at) "
        "VALUES (?, ?, ?, 'queued', ?)",
        (owner_id, operation, encoded, now()),
    )
    return cursor.lastrowid


def job_record(row):
    return {
        "id": row["id"], "operation": row["operation"], "status": row["status"],
        "result": json.loads(row["result_json"]) if row["result_json"] else None,
        "error": row["error"], "created_at": row["created_at"],
        "started_at": row["started_at"], "finished_at": row["finished_at"],
    }


def claim_job(connection, worker):
    connection.execute("BEGIN IMMEDIATE")
    try:
        job = connection.execute(
            "SELECT * FROM ml_jobs WHERE status='queued' ORDER BY id LIMIT 1"
        ).fetchone()
        if job is not None:
            connection.execute(
                "UPDATE ml_jobs SET status='running', claimed_by=?, started_at=? WHERE id=?",
                (worker, now(), job["id"]),
            )
        connection.commit()
        return job
    except BaseException:
        connection.rollback()
        raise


def requeue_interrupted(connection, host, is_alive):
    for row in connection.execute(
        "SELECT id, claimed_by FROM ml_jobs WHERE status='running'"
    ).fetchall():
        claimed_host, _, pid = (row["claimed_by"] or "").rpartition(":")
        if claimed_host == host and pid.isdigit() and not is_alive(int(pid)):
            connection.execute(
                "UPDATE ml_jobs SET status='queued', claimed_by=NULL WHERE id=? AND status='running'",
                (row["id"],),
            )


def finish_job(connection, job, result=None, model=None, error=None):
    """Commit a model and its completed job atomically."""
    connection.execute("BEGIN IMMEDIATE")
    try:
        current = connection.execute(
            "SELECT status FROM ml_jobs WHERE id=?", (job["id"],)
        ).fetchone()
        if current is None or current["status"] != "running":
            raise ValueError("The machine-learning job is no longer running.")
        if model is not None:
            validate_model(model)
            count = connection.execute(
                "SELECT COUNT(*) FROM ml_models WHERE owner_id=?", (job["owner_id"],)
            ).fetchone()[0]
            if count >= MAX_MODELS:
                error = f"The account already has {MAX_MODELS} saved ML models."
            else:
                cursor = connection.execute(
                    "INSERT INTO ml_models (owner_id, kind, model_json, created_at) VALUES (?, ?, ?, ?)",
                    (job["owner_id"], model["kind"],
                     json.dumps(model, ensure_ascii=False, allow_nan=False), now()),
                )
                result = {"model_id": cursor.lastrowid, "kind": model["kind"],
                          "features": [item["name"] for item in model["features"]],
                          "target": model["target"]}
        result_json = json.dumps(result, ensure_ascii=False, allow_nan=False) if result is not None else None
        if result_json is not None and len(result_json.encode("utf-8")) > MAX_TABLE_BYTES:
            error, result_json = "Machine-learning result exceeds the 2 MiB limit.", None
        connection.execute(
            "UPDATE ml_jobs SET status=?, result_json=?, error=?, payload_json='{}', finished_at=? "
            "WHERE id=? AND status='running'",
            ("failed" if error else "succeeded",
             result_json, error, now(), job["id"]),
        )
        connection.commit()
        return error
    except BaseException:
        connection.rollback()
        raise


def prune_jobs(connection):
    cutoff = (datetime.now(timezone.utc) - timedelta(days=7)).replace(microsecond=0).isoformat()
    connection.execute("DELETE FROM ml_jobs WHERE finished_at IS NOT NULL AND finished_at < ?", (cutoff,))

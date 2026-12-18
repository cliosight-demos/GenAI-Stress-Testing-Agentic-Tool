"""Small, native operations for preparing tabular data."""

import random
import math
import statistics
from collections import Counter


def quality_summary(headers, rows):
    seen = set()
    duplicates = 0
    missing = [0] * len(headers)
    for row in rows:
        key = tuple(row)
        if key in seen:
            duplicates += 1
        seen.add(key)
        for index, value in enumerate(row):
            if not value.strip():
                missing[index] += 1
    return {
        "rows": len(rows),
        "duplicate_rows": duplicates,
        "missing_by_column": dict(zip(headers, missing)),
    }


def prepare_rows(headers, rows, options):
    allowed = {"trim", "deduplicate", "fill_missing", "duplicate_rows", "seed"}
    if set(options) - allowed:
        raise ValueError("Unknown preparation option.")
    for key in ("trim", "deduplicate"):
        if key in options and not isinstance(options[key], bool):
            raise ValueError(f"{key} must be a boolean.")
    fill = options.get("fill_missing")
    if fill is not None and (not isinstance(fill, str) or not fill.strip()):
        raise ValueError("fill_missing must be a non-empty string or null.")
    count = options.get("duplicate_rows", 0)
    seed = options.get("seed", 0)
    if isinstance(count, bool) or not isinstance(count, int) or count < 0:
        raise ValueError("duplicate_rows must be a non-negative integer.")
    if isinstance(seed, bool) or not isinstance(seed, int):
        raise ValueError("seed must be an integer.")
    if len(rows) > 100000:
        raise ValueError("Input exceeds the 100,000-row limit.")
    before = quality_summary(headers, rows)
    result = []
    seen = set()
    for row in rows:
        values = [value.strip() if options.get("trim", False) else value for value in row]
        if fill is not None:
            values = [value if value.strip() else fill for value in values]
        key = tuple(values)
        if options.get("deduplicate", False) and key in seen:
            continue
        seen.add(key)
        result.append(values)
    if count and not result:
        raise ValueError("Cannot duplicate rows from an empty dataset.")
    if len(result) + count > 100000:
        raise ValueError("Output exceeds the 100,000-row limit.")
    if count:
        generator = random.Random(seed)
        original_count = len(result)
        result.extend(list(result[generator.randrange(original_count)]) for _ in range(count))
    return result, {"before": before, "after": quality_summary(headers, result)}


def prepare_ml_splits(headers, rows, options):
    allowed = {"train_percent", "validation_percent", "seed", "numeric_columns",
               "imputation", "scaling", "categorical_columns", "target_column", "balance"}
    if not isinstance(options, dict) or set(options) - allowed:
        raise ValueError("Invalid ML preparation options.")
    train_percent = options.get("train_percent", 70)
    validation_percent = options.get("validation_percent", 15)
    seed = options.get("seed", 0)
    for name, value in (("train_percent", train_percent), ("validation_percent", validation_percent),
                        ("seed", seed)):
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError(f"{name} must be an integer.")
    if train_percent <= 0 or validation_percent <= 0 or train_percent + validation_percent >= 100:
        raise ValueError("Train and validation percentages must be positive and sum to less than 100.")
    if len(rows) > 100000:
        raise ValueError("Input exceeds the 100,000-row limit.")
    if len(rows) * len(headers) > 2000000:
        raise ValueError("Input exceeds the 2,000,000-cell processing limit.")
    train_size = len(rows) * train_percent // 100
    validation_size = len(rows) * validation_percent // 100
    if min(train_size, validation_size, len(rows) - train_size - validation_size) < 1:
        raise ValueError("The chosen split must leave at least one row in each partition.")

    def columns(name):
        value = options.get(name, [])
        if (not isinstance(value, list) or not all(isinstance(item, str) for item in value)
                or len(set(value)) != len(value) or any(item not in headers for item in value)):
            raise ValueError(f"{name} must contain distinct existing column names.")
        return value

    numeric = columns("numeric_columns")
    categorical = columns("categorical_columns")
    target = options.get("target_column")
    if target is not None and (not isinstance(target, str) or target not in headers):
        raise ValueError("target_column must be an existing column or null.")
    if set(numeric) & set(categorical) or target in numeric or target in categorical:
        raise ValueError("Numeric, categorical and target columns must not overlap.")
    imputation = options.get("imputation", "none")
    scaling = options.get("scaling", "none")
    balance = options.get("balance", False)
    if imputation not in ("none", "mean", "median"):
        raise ValueError("imputation must be none, mean or median.")
    if scaling not in ("none", "standard", "minmax"):
        raise ValueError("scaling must be none, standard or minmax.")
    if not isinstance(balance, bool):
        raise ValueError("balance must be a boolean.")
    if balance and target is None:
        raise ValueError("Choose a target column to balance classes.")
    if numeric and imputation == "none" and scaling == "none":
        raise ValueError("Choose imputation or scaling for the numeric columns.")
    if not numeric and (imputation != "none" or scaling != "none"):
        raise ValueError("Choose at least one numeric column for imputation or scaling.")

    shuffled = list(rows)
    generator = random.Random(seed)
    generator.shuffle(shuffled)
    parts = {
        "train": shuffled[:train_size],
        "validation": shuffled[train_size:train_size + validation_size],
        "test": shuffled[train_size + validation_size:],
    }
    if balance:
        target_index = headers.index(target)
        if any(not row[target_index].strip() for row in rows):
            raise ValueError("Class labels must not be blank.")
        all_classes = {row[target_index] for row in rows}
        train_classes = {row[target_index] for row in parts["train"]}
        if len(all_classes) < 2:
            raise ValueError("Class balancing requires at least two classes.")
        if train_classes != all_classes:
            raise ValueError("A class is missing from the training split; choose another seed or split.")

    def number(value, name):
        if not value.strip():
            return None
        try:
            result = float(value)
        except ValueError as exc:
            raise ValueError(f"Column {name!r} contains a non-numeric value.") from exc
        if not math.isfinite(result):
            raise ValueError(f"Column {name!r} contains a non-finite value.")
        return result

    numeric_parameters = {}
    for name in numeric:
        index = headers.index(name)
        values = [number(row[index], name) for row in parts["train"]]
        present = [value for value in values if value is not None]
        if not present:
            raise ValueError(f"Column {name!r} has no numeric training values.")
        if imputation == "none" and len(present) != len(values):
            raise ValueError(f"Column {name!r} has missing values; choose an imputation method.")
        try:
            replacement = (statistics.mean(present) if imputation == "mean"
                           else statistics.median(present) if imputation == "median" else None)
            filled = [replacement if value is None else value for value in values]
            offset = statistics.mean(filled) if scaling == "standard" else min(filled) if scaling == "minmax" else 0
            scale = (statistics.pstdev(filled) if scaling == "standard"
                     else max(filled) - offset if scaling == "minmax" else 1)
        except (OverflowError, ValueError) as exc:
            raise ValueError(f"Column {name!r} cannot be processed with finite numeric precision.") from exc
        if (replacement is not None and not math.isfinite(replacement)) or not math.isfinite(offset) or not math.isfinite(scale):
            raise ValueError(f"Column {name!r} cannot be processed with finite numeric precision.")
        if scale == 0:
            raise ValueError(f"Column {name!r} has zero training variation and cannot be scaled.")
        numeric_parameters[name] = {"impute_value": replacement, "offset": offset, "scale": scale}

    categories = {name: sorted({row[headers.index(name)] for row in parts["train"]}) for name in categorical}
    output_headers = []
    for name in headers:
        if name in categories:
            output_headers.extend(f"{name}__{index}" for index in range(len(categories[name])))
            output_headers.append(f"{name}__unknown")
        else:
            output_headers.append(name)
    if len(output_headers) > 200 or len({name.casefold() for name in output_headers}) != len(output_headers):
        raise ValueError("Encoded columns exceed 200 or conflict with existing column names.")

    if balance:
        counts = Counter(row[target_index] for row in parts["train"])
        maximum = max(counts.values())
        if maximum * len(counts) > 100000:
            raise ValueError("Balanced training data exceeds the 100,000-row limit.")
        if (maximum * len(counts) + len(parts["validation"]) + len(parts["test"])) * len(output_headers) > 2000000:
            raise ValueError("Prepared data exceeds the 2,000,000-cell processing limit.")
        by_class = {label: [] for label in counts}
        for row in parts["train"]:
            by_class[row[target_index]].append(row)
        for label, group in by_class.items():
            parts["train"].extend(list(generator.choice(group)) for _ in range(maximum - len(group)))
    if sum(len(part) for part in parts.values()) * len(output_headers) > 2000000:
        raise ValueError("Prepared data exceeds the 2,000,000-cell processing limit.")

    category_indices = {name: {value: index for index, value in enumerate(values)}
                        for name, values in categories.items()}
    output = {}
    for part, values in parts.items():
        converted = []
        for row in values:
            result = []
            for name, value in zip(headers, row):
                if name in numeric_parameters:
                    params = numeric_parameters[name]
                    original = value
                    value = number(original, name)
                    if value is None:
                        value = params["impute_value"]
                        if value is None:
                            raise ValueError(f"Column {name!r} has missing values; choose an imputation method.")
                    elif scaling == "none":
                        result.append(original)
                        continue
                    value = (value - params["offset"]) / params["scale"]
                    if not math.isfinite(value):
                        raise ValueError(f"Column {name!r} cannot be processed with finite numeric precision.")
                    result.append(str(value))
                elif name in categories:
                    indices = category_indices[name]
                    selected = indices.get(value, len(indices))
                    result.extend("1" if index == selected else "0" for index in range(len(indices) + 1))
                else:
                    result.append(value)
            converted.append(result)
        output[part] = converted
    return output_headers, output, {
        "rows": {name: len(part) for name, part in output.items()},
        "numeric_parameters": numeric_parameters,
        "categories": categories,
    }

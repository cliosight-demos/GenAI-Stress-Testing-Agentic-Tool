"""Descriptive scores for independently reviewed supporting-role evaluations."""

import math
from collections import defaultdict


def _text(value, label):
    if not isinstance(value, str) or not value.strip() or value != value.strip():
        raise ValueError(f"{label} must be a non-empty string without surrounding whitespace")
    return value


def _interval(passed, total):
    # Wilson interval for a binomial proportion; descriptive, not a paired comparison.
    z = 1.959963984540054
    proportion = passed / total
    denominator = 1 + z * z / total
    center = (proportion + z * z / (2 * total)) / denominator
    margin = z * math.sqrt(proportion * (1 - proportion) / total + z * z / (4 * total * total)) / denominator
    return [max(0.0, center - margin), min(1.0, center + margin)]


def build_role_scores(context, cases):
    """Summarize matched development-case outcomes supplied by the caller.

    The caller is responsible for the accuracy and independence of human reviews.
    This function does not select models or establish evaluation sufficiency.
    """
    fields = {"role", "domain", "business_rule", "language", "evaluation"}
    if not isinstance(context, dict) or set(context) != fields:
        raise ValueError("Context must specify role, domain, business_rule, language and evaluation")
    for field in fields:
        _text(context[field], field)
    if context["role"].casefold() == "target":
        raise ValueError("Target-model results are not supporting-role evidence")
    if not isinstance(cases, list) or not 1 <= len(cases) <= 10000:
        raise ValueError("Provide 1-10000 reviewed development cases")

    groups = defaultdict(lambda: defaultdict(list))
    expected_models = None
    seen = set()
    for case in cases:
        if not isinstance(case, dict) or set(case) != {"id", "dimension", "split", "reviewed_by", "outcomes"}:
            raise ValueError("Each case must specify id, dimension, split, reviewed_by and outcomes")
        case_id = _text(case["id"], "case id")
        dimension = _text(case["dimension"], "dimension")
        _text(case["reviewed_by"], "reviewer")
        if case["split"] != "development":
            raise ValueError("Only development cases may be used for role scores")
        if (case_id, dimension) in seen:
            raise ValueError("A case may appear only once per dimension")
        seen.add((case_id, dimension))
        outcomes = case["outcomes"]
        if not isinstance(outcomes, list) or not outcomes:
            raise ValueError("Each case must contain model outcomes")
        models = {}
        for outcome in outcomes:
            if not isinstance(outcome, dict) or set(outcome) != {"provider", "model", "version", "passed"}:
                raise ValueError("Each outcome must specify provider, model, version and passed")
            model = tuple(_text(outcome[field], field) for field in ("provider", "model", "version"))
            if model in models or type(outcome["passed"]) is not bool:
                raise ValueError("Model outcomes must be distinct and have boolean results")
            models[model] = outcome["passed"]
        if expected_models is None:
            expected_models = set(models)
        elif set(models) != expected_models:
            raise ValueError("Every case must have outcomes for the same model versions")
        for model, passed in models.items():
            groups[dimension][model].append(passed)

    scores = []
    for dimension, models in sorted(groups.items()):
        for (provider, model, version), results in sorted(models.items()):
            passed = sum(results)
            scores.append({
                "dimension": dimension, "provider": provider, "model": model, "version": version,
                "passed": passed, "cases": len(results), "score": passed / len(results),
                "interval_95": _interval(passed, len(results)),
            })
    return {"context": dict(context), "scores": scores}


def select_role_model(context, cases, current, available, required_dimensions):
    """Choose only a clearly superior, available same-provider candidate.

    The evidence and availability snapshot must be authenticated and matched to
    the actual request by the caller. This function does not authorize use of a
    provider, verify model versions, or change any application configuration.
    """
    result = build_role_scores(context, cases)

    def identity(value):
        if not isinstance(value, dict) or set(value) != {"provider", "model", "version"}:
            raise ValueError("A model identity must specify provider, model and version")
        return tuple(_text(value[field], field) for field in ("provider", "model", "version"))

    baseline = identity(current)
    if not isinstance(available, list):
        raise ValueError("Available models must be a list")
    available_models = {identity(model) for model in available}
    if (not isinstance(required_dimensions, list) or not required_dimensions
            or any(not isinstance(item, str) or not item.strip() or item != item.strip()
                   for item in required_dimensions)
            or len(set(required_dimensions)) != len(required_dimensions)):
        raise ValueError("Required dimensions must be distinct non-empty strings")

    def decision(model, reason):
        return {"model": dict(zip(("provider", "model", "version"), model)),
                "selected": model != baseline, "reason": reason, "scores": result["scores"]}

    if baseline not in available_models:
        return decision(baseline, "The configured model is not in the availability snapshot")
    if baseline[1] == "auto":
        return decision(baseline, "An auto-routed configured model has no fixed identity")
    outcomes = defaultdict(lambda: defaultdict(dict))
    for case in cases:
        if case["dimension"] in required_dimensions:
            for outcome in case["outcomes"]:
                model = tuple(outcome[field] for field in ("provider", "model", "version"))
                outcomes[case["dimension"]][model][case["id"]] = outcome["passed"]
    if any(baseline not in outcomes[dimension] or len(outcomes[dimension][baseline]) < 30
           for dimension in required_dimensions):
        return decision(baseline, "Insufficient matched development cases for a required dimension")

    candidates = sorted({
        model for model in outcomes[required_dimensions[0]]
        if model != baseline and model in available_models and model[0] == baseline[0]
        and model[1] != "auto"
    })
    if not candidates:
        return decision(baseline, "No available comparable candidate")
    passing = []
    for candidate in candidates:
        rates = []
        for dimension in required_dimensions:
            values = outcomes[dimension].get(candidate, {})
            reference = outcomes[dimension][baseline]
            if values.keys() != reference.keys() or len(values) < 30:
                break
            wins = sum(values[key] and not reference[key] for key in values)
            losses = sum(not values[key] and reference[key] for key in values)
            if wins <= losses:
                break
            discordant = wins + losses
            term = tail = 1
            for count in range(1, losses + 1):
                term = term * (discordant - count + 1) // count
                tail += term
            if 20 * len(candidates) * len(required_dimensions) * tail > 2 ** discordant:
                break
            rates.append(sum(values.values()) / len(values))
        else:
            passing.append((candidate, rates))
    if not passing:
        return decision(baseline, "No candidate shows sufficient paired evidence in every required dimension")
    winners = [
        (model, rates) for model, rates in passing
        if all(all(left >= right for left, right in zip(rates, other_rates))
               and any(left > right for left, right in zip(rates, other_rates))
               for other, other_rates in passing if other != model)
    ]
    if len(winners) != 1:
        return decision(baseline, "Comparable candidates do not have a unique accuracy leader")
    return decision(winners[0][0], "Candidate shows stronger paired evidence in every required dimension")

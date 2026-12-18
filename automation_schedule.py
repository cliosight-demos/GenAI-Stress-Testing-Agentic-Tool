"""Schedule rules for workflow triggers: cron, fixed interval and one-time."""

from datetime import datetime, timedelta, timezone
from typing import Optional
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


CRON_FIELDS = (
    ("minute", 0, 59),
    ("hour", 0, 23),
    ("day of month", 1, 31),
    ("month", 1, 12),
    ("day of week", 0, 7),
)
MIN_INTERVAL_SECONDS = 60
MAX_INTERVAL_SECONDS = 366 * 24 * 60 * 60


def _number(text: str, name: str, low: int, high: int) -> int:
    if not text.isdigit() or not low <= int(text) <= high:
        raise ValueError(f"Cron {name} must use numbers from {low} to {high}; got {text!r}.")
    return int(text)


def _cron_field(text: str, name: str, low: int, high: int) -> frozenset:
    values = set()
    for part in text.split(","):
        base, _, step_text = part.partition("/")
        step = 1
        if "/" in part:
            step = _number(step_text, name + " step", 1, high)
        if base == "*":
            start, end = low, high
        elif "-" in base:
            first, _, last = base.partition("-")
            start, end = _number(first, name, low, high), _number(last, name, low, high)
            if start > end:
                raise ValueError(f"Cron {name} range {base!r} must go from low to high.")
        else:
            start = end = _number(base, name, low, high)
            if "/" in part:
                raise ValueError(f"Cron {name} step needs '*' or a range before '/'; got {part!r}.")
        values.update(range(start, end + 1, step))
    return frozenset(values)


def parse_cron(expression: str) -> tuple:
    """Return (minutes, hours, days, months, weekdays, any_day, any_weekday)."""
    if not isinstance(expression, str) or len(expression) > 200:
        raise ValueError("Cron expression must be text of at most 200 characters.")
    parts = expression.split()
    if len(parts) != 5:
        raise ValueError(
            "Cron expression needs 5 fields: minute hour day-of-month month day-of-week."
        )
    fields = [_cron_field(part, name, low, high)
              for part, (name, low, high) in zip(parts, CRON_FIELDS)]
    # Cron allows both 0 and 7 for Sunday.
    weekdays = frozenset(value % 7 for value in fields[4])
    return (fields[0], fields[1], fields[2], fields[3], weekdays,
            len(fields[2]) == 31, len(weekdays) == 7)


def _zone(name: str) -> ZoneInfo:
    if not isinstance(name, str) or not name or len(name) > 64:
        raise ValueError("timezone must be an IANA name such as Asia/Kolkata or UTC.")
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ValueError(f"Unknown timezone {name!r}; use an IANA name such as Asia/Kolkata.") from exc


def next_cron(expression: str, zone_name: str, after: datetime) -> datetime:
    """First UTC time strictly after `after` that matches the cron expression."""
    minutes, hours, days, months, weekdays, any_day, any_weekday = parse_cron(expression)
    zone = _zone(zone_name)
    local = after.astimezone(zone).replace(second=0, microsecond=0, tzinfo=None)
    local += timedelta(minutes=1)
    limit = local + timedelta(days=5 * 366)
    while local <= limit:
        if local.month not in months:
            year, month = (local.year + 1, 1) if local.month == 12 else (local.year, local.month + 1)
            local = datetime(year, month, 1)
            continue
        day_ok = local.day in days
        weekday_ok = (local.weekday() + 1) % 7 in weekdays
        # Standard cron: when both day fields are restricted, either may match.
        matches_day = (day_ok or weekday_ok) if not (any_day or any_weekday) else (day_ok and weekday_ok)
        if not matches_day:
            local = datetime(local.year, local.month, local.day) + timedelta(days=1)
            continue
        if local.hour not in hours:
            local = local.replace(minute=0) + timedelta(hours=1)
            continue
        if local.minute in minutes:
            moment = local.replace(tzinfo=zone).astimezone(timezone.utc)
            # A wall-clock time skipped by daylight saving does not round-trip.
            if moment.astimezone(zone).replace(tzinfo=None) == local and moment > after:
                return moment
        local += timedelta(minutes=1)
    raise ValueError("This cron expression never matches a real date.")


def parse_time(text: str) -> datetime:
    if not isinstance(text, str) or len(text) > 40:
        raise ValueError("run_at must be an ISO 8601 date and time.")
    try:
        moment = datetime.fromisoformat(text[:-1] + "+00:00" if text.endswith("Z") else text)
    except ValueError as exc:
        raise ValueError("run_at must look like 2026-12-31T09:00:00+05:30.") from exc
    if moment.tzinfo is None:
        raise ValueError("run_at needs a timezone offset, for example +05:30 or Z.")
    return moment.astimezone(timezone.utc)


def validate_schedule(schedule: dict) -> None:
    if not isinstance(schedule, dict):
        raise ValueError("schedule must be an object.")
    kind = schedule.get("type")
    allowed = {
        "cron": {"type", "expression", "timezone"},
        "interval": {"type", "every_seconds"},
        "one_time": {"type", "run_at"},
    }
    if kind not in allowed:
        raise ValueError("schedule.type must be cron, interval, or one_time.")
    if set(schedule) != allowed[kind]:
        raise ValueError(f"A {kind} schedule needs exactly: {', '.join(sorted(allowed[kind]))}.")
    if kind == "cron":
        next_cron(schedule["expression"], schedule["timezone"], datetime.now(timezone.utc))
    elif kind == "interval":
        seconds = schedule["every_seconds"]
        if (isinstance(seconds, bool) or not isinstance(seconds, int)
                or not MIN_INTERVAL_SECONDS <= seconds <= MAX_INTERVAL_SECONDS):
            raise ValueError(
                f"every_seconds must be a whole number from {MIN_INTERVAL_SECONDS} "
                f"to {MAX_INTERVAL_SECONDS}."
            )
    else:
        parse_time(schedule["run_at"])


def first_run(schedule: dict, now: datetime) -> datetime:
    """When a newly created or resumed schedule should first start its workflow."""
    kind = schedule["type"]
    if kind == "cron":
        return next_cron(schedule["expression"], schedule["timezone"], now)
    if kind == "interval":
        return now + timedelta(seconds=schedule["every_seconds"])
    moment = parse_time(schedule["run_at"])
    if moment <= now:
        raise ValueError("run_at is in the past; choose a future date and time.")
    return moment


def next_run(schedule: dict, previous: datetime, now: datetime) -> Optional[datetime]:
    """Next start after `previous` fired. Missed occurrences are skipped, not replayed."""
    kind = schedule["type"]
    if kind == "cron":
        return next_cron(schedule["expression"], schedule["timezone"], max(previous, now))
    if kind == "interval":
        step = timedelta(seconds=schedule["every_seconds"])
        missed = max(0, (now - previous) // step)
        return previous + (missed + 1) * step
    return None

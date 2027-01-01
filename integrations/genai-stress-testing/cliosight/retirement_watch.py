"""Weekly retirement monitoring without model calls."""

import argparse
import errno
import fcntl
import json
import logging
import os
import re
import tempfile
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta, timezone
from html.parser import HTMLParser
from pathlib import Path

from . import ai_review, baseline, models, preflight, role_committee
from .llm import _NoRedirect

LOGGER = logging.getLogger("cliosight.retirement_watch")
SOURCE = "https://docs.github.com/en/copilot/reference/ai-models/supported-models"
ROOT = Path(__file__).resolve().parents[1]
INTERVAL = timedelta(days=7)
RETRY = timedelta(hours=1)


class RetirementError(ValueError):
    pass


class _Defaults(HTMLParser):
    def __init__(self):
        super().__init__()
        self.active = False
        self.found = False
        self.parts = []

    def handle_starttag(self, tag, attrs):
        if tag == "script" and dict(attrs).get("id") == "level-defaults":
            if self.found:
                raise RetirementError("Duplicate tier defaults")
            self.found = self.active = True

    def handle_data(self, data):
        if self.active:
            self.parts.append(data)

    def handle_endtag(self, tag):
        if tag == "script" and self.active:
            self.active = False


class _Retirements(HTMLParser):
    def __init__(self):
        super().__init__()
        self.section = False
        self.table = False
        self.finished = False
        self.cell = None
        self.row = None
        self.rows = []
        self.skip = 0

    def handle_starttag(self, tag, attrs):
        if tag == "h2" and dict(attrs).get("id") == "model-retirement-history":
            self.section = True
        elif self.section and not self.finished and tag == "table":
            self.table = True
        elif self.table and tag == "tr":
            self.row = []
        elif self.table and self.row is not None and tag in ("td", "th"):
            self.cell = []
        elif self.cell is not None and tag == "sup":
            self.skip += 1

    def handle_data(self, data):
        if self.cell is not None and not self.skip:
            self.cell.append(data)

    def handle_endtag(self, tag):
        if tag == "sup" and self.skip:
            self.skip -= 1
        elif self.table and tag in ("td", "th") and self.cell is not None:
            self.row.append(" ".join("".join(self.cell).split()))
            self.cell = None
        elif self.table and tag == "tr" and self.row is not None:
            if self.row:
                self.rows.append(self.row)
            self.row = None
        elif self.table and tag == "table":
            self.table = False
            self.finished = True


def _key(name):
    return re.sub(r"[\s_-]+", "", name.casefold())


def parse_retirements(body):
    parser = _Retirements()
    parser.feed(body)
    if not parser.finished or not parser.rows or parser.rows[0] != [
        "Model name", "Retirement date", "Suggested alternative"
    ]:
        raise RetirementError("GitHub retirement table was not recognized")
    result = {}
    for row in parser.rows[1:]:
        if len(row) != 3 or not row[0] or not row[2]:
            raise RetirementError("GitHub retirement table contains an invalid row")
        try:
            date.fromisoformat(row[1])
        except ValueError as exc:
            raise RetirementError("GitHub retirement date was not recognized") from exc
        key = _key(row[0])
        if key in result:
            raise RetirementError("GitHub retirement table has duplicate model names")
        result[key] = {"name": row[0], "date": row[1], "alternative": row[2]}
    if not result:
        raise RetirementError("GitHub retirement table is empty")
    return result


def _fetch():
    request = urllib.request.Request(SOURCE, headers={"User-Agent": "Cliosight-retirement-watch/1"})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
    with opener.open(request, timeout=20) as response:
        body = response.read(4_000_001)
    if len(body) > 4_000_000:
        raise RetirementError("GitHub retirement page exceeded the size limit")
    return parse_retirements(body.decode("utf-8"))


def monitored_models(root=ROOT):
    root = Path(root)
    parser = _Defaults()
    parser.feed((root / "cliosight/static/index.html").read_text(encoding="utf-8"))
    if not parser.found:
        raise RetirementError("Tier defaults were not found")
    defaults = json.loads("".join(parser.parts))
    if not isinstance(defaults, dict) or set(defaults) != {"easy", "medium", "hard"}:
        raise RetirementError("Invalid tier defaults")
    monitored = {}

    def add(model, location):
        if not isinstance(model, str) or not models.MODEL_ID.fullmatch(model):
            raise RetirementError("Invalid monitored model")
        monitored.setdefault(model, []).append(location)

    for tier, selections in defaults.items():
        if not isinstance(selections, dict) or set(selections) != set(models.ROLES):
            raise RetirementError("Invalid tier role defaults")
        for role, selection in selections.items():
            if not isinstance(selection, list) or len(selection) != 2:
                raise RetirementError("Invalid tier model default")
            if selection[0] == "copilot":
                add(selection[1], f"{tier} preset {role}")

    config_path = root / "runs/ui_config.json"
    try:
        saved = json.loads(config_path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        saved = None
    if saved is not None:
        checked = models.validate_config(saved)
        for role, (provider, model) in checked.items():
            if provider == "copilot":
                add(model, f"saved {role}")

    profiles = baseline.reviewer_profiles(root / "runs/baseline-creation")
    for tier, reviewers in profiles.items():
        for model in reviewers:
            add(model, f"{tier} baseline reviewer")
    fixed = {
        "preflight reviewer": preflight.REVIEWER,
        "preflight checker": preflight.CHECKER,
        "case AI reviewer": ai_review.MODEL,
        "baseline generator": baseline.GENERATOR,
        "baseline critic": baseline.CRITIC,
        "baseline second critic": baseline.SECOND_CRITIC,
        "baseline dispute critic": baseline.DISPUTE_CRITIC,
    }
    for location, model in fixed.items():
        add(model, location)
    for model in role_committee.MODELS:
        add(model, "role evidence committee")
    return monitored


def _write(path, value):
    path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".retirement-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as file:
            json.dump(value, file, indent=2, allow_nan=False)
            file.write("\n")
            file.flush()
            os.fsync(file.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def status(path):
    try:
        result = json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {"status": "not_run", "alerts": []}
    if (not isinstance(result, dict) or result.get("status") not in ("ok", "error", "in_progress")
            or not isinstance(result.get("alerts"), list)):
        raise RetirementError("Invalid retirement monitoring state")
    return result


def refresh(path, *, now=None, fetch=_fetch, root=ROOT):
    now = now or datetime.now(timezone.utc)
    if now.utcoffset() is None:
        raise RetirementError("Retirement check time must include a timezone")
    path = Path(path)
    path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    with path.with_suffix(path.suffix + ".lock").open("a", encoding="utf-8") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            if exc.errno in (errno.EACCES, errno.EAGAIN):
                return {"status": "already_running"}
            raise
        state = status(path)
        last = state.get("last_attempt")
        if last:
            previous = datetime.fromisoformat(last)
            if previous.utcoffset() is None:
                raise RetirementError("Invalid retirement check time")
            delay = INTERVAL if state["status"] == "ok" else RETRY
            if now - previous < delay:
                return state
        state.update(status="in_progress", last_attempt=now.isoformat())
        _write(path, state)
        try:
            retirement = fetch()
            monitored = monitored_models(root)
            alerts = [
                {"model": model, "locations": locations, **retirement[_key(model)]}
                for model, locations in sorted(monitored.items())
                if _key(model) in retirement
            ]
        except (OSError, ValueError, UnicodeError, urllib.error.URLError) as exc:
            LOGGER.error("Retirement check failed: %s", exc)
            state.update(status="error", error=str(exc))
        else:
            state.update(status="ok", last_success=now.isoformat(), source=SOURCE, alerts=alerts,
                         untracked_auto=monitored.get("auto", []))
            for alert in alerts:
                LOGGER.warning("Copilot model %s retires on %s: %s",
                               alert["model"], alert["date"], ", ".join(alert["locations"]))
            state.pop("error", None)
        _write(path, state)
        return state


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", required=True, type=Path)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO)
    result = refresh(args.state)
    if result["status"] == "error":
        raise SystemExit(1)


if __name__ == "__main__":
    main()

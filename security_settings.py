"""Security settings and usage limits for running the demo on a server.

Settings come from environment variables. Every numeric setting has a hard
upper cap, so a typing mistake cannot switch a limit off. When the app is
started through wsgi.py ("hosted" mode) the defaults are the safe ones:
registration closed, HTTPS-only cookies, and public links that expire.
"""

import os
import sqlite3
import threading
import time
from pathlib import Path


MEGABYTE = 1024 * 1024
LOGIN_WINDOW_SECONDS = 15 * 60
# Fixed per-minute caps for expensive or exposed endpoints.
ENDPOINT_REQUESTS_PER_MINUTE = {
    "run_integrity_check": 2,
    "api_integrity_check": 2,
    "download_database_export": 2,
    "api_automation_webhook": 60,
    "api_generate_automation_draft": 10,
    "api_agent_query": 10,
    "api_cancel_agent_query": 30,
    "api_create_agent_proposal": 10,
    "api_approve_agent_proposal": 10,
    "api_reject_agent_proposal": 10,
    "api_summary": 10,
    "api_create_row_summary": 10,
}
CONTENT_SECURITY_POLICY = (
    "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
    "object-src 'none'; base-uri 'self'; form-action 'self'; frame-ancestors 'none'"
)


def _flag(name: str, default: bool) -> bool:
    value = os.environ.get(name, "").strip().lower()
    if not value:
        return default
    if value in ("1", "true", "yes", "on"):
        return True
    if value in ("0", "false", "no", "off"):
        return False
    raise ValueError(f"{name} must be 1 or 0.")


def _number(name: str, default: int, low: int, cap: int) -> int:
    value = os.environ.get(name, "").strip()
    if not value:
        return default
    if not value.isdecimal() or not low <= int(value) <= cap:
        raise ValueError(f"{name} must be a whole number from {low} to {cap}.")
    return int(value)


def load_settings() -> dict:
    """Read and validate settings; raises ValueError so a bad value stops startup."""
    hosted = _flag("CLIOSIGHT_HOSTED", False)
    return {
        "HOSTED": hosted,
        "ALLOW_REGISTRATION": _flag("CLIOSIGHT_ALLOW_REGISTRATION", not hosted),
        "SESSION_COOKIE_SECURE": _flag("CLIOSIGHT_HTTPS", hosted),
        "TRUSTED_PROXIES": _number("CLIOSIGHT_TRUSTED_PROXIES", 1 if hosted else 0, 0, 2),
        "EXTERNAL_API_HOSTS": tuple(dict.fromkeys(
            host.strip().lower() for host in os.environ.get(
                "CLIOSIGHT_EXTERNAL_API_HOSTS", "").split(",") if host.strip()
        )),
        "SESSION_HOURS": _number("CLIOSIGHT_SESSION_HOURS", 12, 1, 168),
        # 0 means a public link never expires.
        "PUBLIC_LINK_DAYS": _number("CLIOSIGHT_PUBLIC_LINK_DAYS", 30 if hosted else 0, 0, 365),
        "LIMITS": {
            "account_requests_per_minute": _number(
                "CLIOSIGHT_LIMIT_ACCOUNT_REQUESTS_PER_MINUTE", 300, 1, 6000),
            "address_requests_per_minute": _number(
                "CLIOSIGHT_LIMIT_ADDRESS_REQUESTS_PER_MINUTE", 120, 1, 6000),
            "account_bytes_per_hour": MEGABYTE * _number(
                "CLIOSIGHT_LIMIT_ACCOUNT_MB_PER_HOUR", 500, 1, 10240),
            "address_bytes_per_hour": MEGABYTE * _number(
                "CLIOSIGHT_LIMIT_ADDRESS_MB_PER_HOUR", 100, 1, 10240),
            "failed_logins": _number("CLIOSIGHT_LIMIT_FAILED_LOGINS", 5, 1, 20),
        },
        "NOTEBOOK_LIMITS": {
            "count": _number("CLIOSIGHT_LIMIT_NOTEBOOKS", 10, 1, 10),
            "storage_bytes": MEGABYTE * _number(
                "CLIOSIGHT_LIMIT_NOTEBOOK_STORAGE_MB", 250, 1, 250),
            "file_bytes": 1024 * _number(
                "CLIOSIGHT_LIMIT_NOTEBOOK_FILE_KB", 5120, 1, 5120),
        },
    }


class UsageLimiter:
    """Counts usage per key in fixed time windows, shared by all server processes.

    Counters live in a small SQLite file beside the app database, so the limit
    holds when several web processes run.
    """

    _ready = set()
    _cleaned = {}
    _setup_lock = threading.Lock()

    def __init__(self, path: Path):
        self.path = str(path)

    def _connect(self) -> sqlite3.Connection:
        if self.path not in self._ready:
            # Only one thread may create the file; several doing so at once lock each other out.
            with self._setup_lock:
                if self.path not in self._ready:
                    setup = sqlite3.connect(self.path, timeout=5, isolation_level=None)
                    try:
                        setup.execute("PRAGMA journal_mode = WAL")
                        setup.execute(
                            "CREATE TABLE IF NOT EXISTS usage (key TEXT NOT NULL, "
                            "window_start INTEGER NOT NULL, total INTEGER NOT NULL, "
                            "PRIMARY KEY (key, window_start))"
                        )
                    finally:
                        setup.close()
                    self._ready.add(self.path)
        return sqlite3.connect(self.path, timeout=5, isolation_level=None)

    @staticmethod
    def _window(seconds: int) -> tuple:
        now = int(time.time())
        start = now - now % seconds
        return start, max(1, start + seconds - now)

    def used(self, key: str, seconds: int) -> tuple:
        """Return (amount used in the current window, seconds until it resets)."""
        start, remaining = self._window(seconds)
        connection = self._connect()
        try:
            row = connection.execute(
                "SELECT total FROM usage WHERE key = ? AND window_start = ?", (key, start)
            ).fetchone()
        finally:
            connection.close()
        return (row[0] if row else 0), remaining

    def add(self, key: str, seconds: int, amount: int = 1, limit: int = None) -> tuple:
        """Add usage. With a limit, refuse instead of going over it.

        Returns (accepted, seconds until the window resets).
        """
        start, remaining = self._window(seconds)
        connection = self._connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT total FROM usage WHERE key = ? AND window_start = ?", (key, start)
            ).fetchone()
            if limit is not None and (row[0] if row else 0) + amount > limit:
                connection.execute("ROLLBACK")
                return False, remaining
            connection.execute(
                "INSERT INTO usage (key, window_start, total) VALUES (?, ?, ?) "
                "ON CONFLICT (key, window_start) DO UPDATE SET total = total + excluded.total",
                (key, start, amount),
            )
            # Every ten minutes, drop counters that can no longer matter.
            now = time.time()
            if now - self._cleaned.get(self.path, 0) > 600:
                connection.execute("DELETE FROM usage WHERE window_start < ?", (int(now) - 7200,))
                self._cleaned[self.path] = now
            connection.execute("COMMIT")
        finally:
            connection.close()
        return True, remaining

    def remove(self, key: str, seconds: int, amount: int = 1) -> None:
        """Undo a reserved attempt. It is safe to call after a later reset."""
        start, _ = self._window(seconds)
        connection = self._connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute(
                "UPDATE usage SET total = MAX(0, total - ?) "
                "WHERE key = ? AND window_start = ?",
                (amount, key, start),
            )
            connection.commit()
        finally:
            connection.close()

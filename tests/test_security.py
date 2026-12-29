import sqlite3
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from app import app, init_db
from cliosight_app.security_settings import UsageLimiter, load_settings


class SecurityTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.database = Path(self.directory.name) / "app.sqlite3"
        self.original = {
            key: app.config[key]
            for key in (
                "TESTING",
                "DATABASE",
                "ALLOW_REGISTRATION",
                "SESSION_COOKIE_SECURE",
                "PUBLIC_LINK_DAYS",
                "LIMITS",
            )
        }
        app.config.update(
            TESTING=True,
            DATABASE=str(self.database),
            ALLOW_REGISTRATION=True,
            SESSION_COOKIE_SECURE=False,
            PUBLIC_LINK_DAYS=30,
            LIMITS={
                "account_requests_per_minute": 300,
                "address_requests_per_minute": 300,
                "account_bytes_per_hour": 100 * 1024 * 1024,
                "address_bytes_per_hour": 100 * 1024 * 1024,
                "failed_logins": 5,
            },
        )
        init_db()
        self.client = app.test_client()

    def tearDown(self):
        app.config.update(self.original)
        self.directory.cleanup()

    def token(self):
        return self.client.get("/api/session").get_json()["csrf_token"]

    def create_account(self, username="owner"):
        return self.client.post(
            "/register",
            data={
                "username": username,
                "password": "password123",
                "csrf_token": self.token(),
            },
        )

    def login(self, username="owner"):
        return self.client.post(
            "/login",
            data={
                "username": username,
                "password": "password123",
                "csrf_token": self.token(),
            },
        )

    def test_hosted_security_headers_and_safe_cookies(self):
        app.config["SESSION_COOKIE_SECURE"] = True
        response = self.client.get("/login")

        self.assertEqual(response.headers["Content-Security-Policy"],
                         "default-src 'self'; script-src 'self'; style-src 'self'; "
                         "img-src 'self' data:; object-src 'none'; base-uri 'self'; "
                         "form-action 'self'; frame-ancestors 'none'")
        self.assertEqual(response.headers["X-Content-Type-Options"], "nosniff")
        self.assertEqual(response.headers["X-Frame-Options"], "DENY")
        self.assertEqual(response.headers["Referrer-Policy"], "no-referrer")
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.assertEqual(response.headers["Strict-Transport-Security"], "max-age=31536000")

        self.create_account()
        response = self.login()
        cookie = response.headers["Set-Cookie"]
        self.assertIn("HttpOnly", cookie)
        self.assertIn("SameSite=Lax", cookie)
        self.assertIn("Secure", cookie)

    def test_registration_can_be_closed_without_hiding_login(self):
        app.config["ALLOW_REGISTRATION"] = False

        self.assertEqual(self.client.get("/register").status_code, 403)
        self.assertEqual(self.client.post(
            "/register",
            data={"username": "other", "password": "password123", "csrf_token": self.token()},
        ).status_code, 403)
        response = self.client.get("/login")
        self.assertEqual(response.status_code, 200)
        self.assertNotIn(b"Create an account", response.data)

    def test_request_limit_returns_429_with_retry_after(self):
        app.config["LIMITS"]["address_requests_per_minute"] = 1

        self.assertEqual(self.client.get("/api/session").status_code, 200)
        limited = self.client.get("/api/session")
        self.assertEqual(limited.status_code, 429)
        self.assertGreaterEqual(int(limited.headers["Retry-After"]), 1)
        self.assertIn("Too many requests", limited.get_json()["error"])

    def test_hourly_transfer_limit_uses_comparison_not_text_matching(self):
        limiter = UsageLimiter(Path(app.config["DATABASE"]).with_name("limits.sqlite3"))
        key = "address:127.0.0.1:bytes"
        app.config["LIMITS"]["address_bytes_per_hour"] = 10
        limiter.add(key, 3600, 10)

        limited = self.client.get("/api/session")
        self.assertEqual(limited.status_code, 429)
        self.assertIn("data transfer limit", limited.get_json()["error"])

    def test_failed_login_has_a_short_limit(self):
        app.config["LIMITS"]["failed_logins"] = 1
        self.create_account()
        token = self.token()
        bad = {
            "username": "owner",
            "password": "not-right",
            "csrf_token": token,
        }
        self.assertEqual(self.client.post("/login", data=bad).status_code, 200)
        limited = self.client.post("/login", data=bad)
        self.assertEqual(limited.status_code, 429)
        self.assertGreaterEqual(int(limited.headers["Retry-After"]), 1)
        self.assertIn(b"Too many failed sign-in attempts", limited.data)

    def test_successful_login_releases_its_attempt_reservation(self):
        app.config["LIMITS"]["failed_logins"] = 1
        self.create_account()
        self.assertEqual(self.login().status_code, 302)
        csrf = self.token()
        self.client.post("/logout", data={"csrf_token": csrf})
        self.assertEqual(self.login().status_code, 302)

    def test_expired_public_link_is_not_a_privacy_bypass(self):
        self.create_account()
        self.login()
        headers = {"X-CSRF-Token": self.token()}
        created = self.client.post(
            "/api/reports",
            headers=headers,
            json={"name": "Secret", "columns": ["value"], "rows": [["private"]]},
        )
        report_id = created.get_json()["id"]
        shared = self.client.post(f"/reports/{report_id}/share", data={
            "csrf_token": self.token(),
            "allow_sql": "on",
        })
        self.assertEqual(shared.status_code, 302)
        with sqlite3.connect(app.config["DATABASE"]) as connection:
            row = connection.execute(
                "SELECT share_token FROM reports WHERE id = ?", (report_id,)
            ).fetchone()
            self.assertIsNotNone(row[0])
            token = row[0]
            connection.execute(
                "UPDATE reports SET share_expires_at = '2000-01-01T00:00:00+00:00' "
                "WHERE id = ?", (report_id,)
            )

        self.assertEqual(self.client.get(f"/public/reports/{token}").status_code, 404)
        self.assertEqual(self.client.get(f"/public/reports/{token}/download").status_code, 404)
        self.assertEqual(self.client.get(f"/api/public/reports/{token}").status_code, 404)

    def test_non_expiring_links_remain_supported_locally(self):
        app.config["PUBLIC_LINK_DAYS"] = 0
        self.create_account()
        self.login()
        headers = {"X-CSRF-Token": self.token()}
        report_id = self.client.post(
            "/api/reports",
            headers=headers,
            json={"name": "Local", "columns": ["value"], "rows": [["visible"]]},
        ).get_json()["id"]
        self.client.post(
            f"/reports/{report_id}/share",
            data={"csrf_token": self.token()},
        )
        with sqlite3.connect(app.config["DATABASE"]) as connection:
            token, expires = connection.execute(
                "SELECT share_token, share_expires_at FROM reports WHERE id = ?", (report_id,)
            ).fetchone()
        self.assertIsNotNone(token)
        self.assertIsNone(expires)
        self.assertEqual(self.client.get(f"/public/reports/{token}").status_code, 200)

    def test_legacy_null_link_expires_when_hosted_expiry_is_enabled(self):
        self.create_account()
        self.login()
        headers = {"X-CSRF-Token": self.token()}
        report_id = self.client.post(
            "/api/reports",
            headers=headers,
            json={"name": "Legacy", "columns": ["value"], "rows": [["private"]]},
        ).get_json()["id"]
        self.client.post(
            f"/reports/{report_id}/share",
            data={"csrf_token": self.token()},
        )
        with sqlite3.connect(app.config["DATABASE"]) as connection:
            token = connection.execute(
                "SELECT share_token FROM reports WHERE id = ?", (report_id,)
            ).fetchone()[0]
            connection.execute(
                "UPDATE reports SET share_expires_at = NULL WHERE id = ?", (report_id,)
            )
        app.config["PUBLIC_LINK_DAYS"] = 30
        self.assertEqual(self.client.get(f"/public/reports/{token}").status_code, 404)
        self.assertEqual(self.client.get(f"/api/public/reports/{token}").status_code, 404)


class UsageLimiterTests(unittest.TestCase):
    def test_limit_is_atomic_and_restores_after_window(self):
        with tempfile.TemporaryDirectory() as directory:
            limiter = UsageLimiter(Path(directory) / "limits.sqlite3")
            self.assertEqual(limiter.add("key", 1, 2, 2), (True, 1))
            accepted, retry_after = limiter.add("key", 1, 1, 2)
            self.assertFalse(accepted)
            self.assertGreaterEqual(retry_after, 1)

    def test_concurrent_attempts_cannot_exceed_the_limit(self):
        with tempfile.TemporaryDirectory() as directory:
            limiter = UsageLimiter(Path(directory) / "limits.sqlite3")
            outcomes = []
            lock = threading.Lock()

            def reserve():
                try:
                    result = limiter.add("login", 60, 1, 5)[0]
                except Exception as exc:
                    result = exc
                with lock:
                    outcomes.append(result)

            threads = [threading.Thread(target=reserve) for _ in range(20)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
            self.assertEqual((outcomes.count(True), outcomes.count(False)), (5, 15), outcomes)

    def test_hosted_defaults_are_safe(self):
        with patch.dict("os.environ", {"CLIOSIGHT_HOSTED": "1"}, clear=True):
            settings = load_settings()
        self.assertFalse(settings["ALLOW_REGISTRATION"])
        self.assertTrue(settings["SESSION_COOKIE_SECURE"])
        self.assertEqual(settings["PUBLIC_LINK_DAYS"], 30)
        self.assertEqual(settings["TRUSTED_PROXIES"], 1)

    def test_invalid_limit_stops_startup_instead_of_disabling_it(self):
        with patch.dict("os.environ", {
            "CLIOSIGHT_HOSTED": "1",
            "CLIOSIGHT_LIMIT_ACCOUNT_MB_PER_HOUR": "0",
        }, clear=True):
            with self.assertRaisesRegex(ValueError, "CLIOSIGHT_LIMIT_ACCOUNT_MB_PER_HOUR"):
                load_settings()

    def test_notebook_limits_are_configurable_and_bounded(self):
        variables = {
            "CLIOSIGHT_LIMIT_NOTEBOOKS": "4",
            "CLIOSIGHT_LIMIT_NOTEBOOK_FILE_KB": "1024",
            "CLIOSIGHT_LIMIT_NOTEBOOK_STORAGE_MB": "2",
        }
        with patch.dict("os.environ", variables, clear=True):
            limits = load_settings()["NOTEBOOK_LIMITS"]
        self.assertEqual(limits, {
            "count": 4, "file_bytes": 1024 * 1024, "storage_bytes": 2 * 1024 * 1024,
        })
        for name, value in (("CLIOSIGHT_LIMIT_NOTEBOOKS", "11"),
                            ("CLIOSIGHT_LIMIT_NOTEBOOK_FILE_KB", "0"),
                            ("CLIOSIGHT_LIMIT_NOTEBOOK_STORAGE_MB", "251")):
            with self.subTest(name=name), patch.dict("os.environ", {name: value}, clear=True):
                with self.assertRaisesRegex(ValueError, name):
                    load_settings()


if __name__ == "__main__":
    unittest.main()

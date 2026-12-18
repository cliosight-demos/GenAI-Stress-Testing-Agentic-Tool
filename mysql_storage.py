"""Private local MySQL storage for datasets in the prototype."""

import csv
import hashlib
import hmac
import io
import json
import re
from pathlib import Path

import pymysql
import sqlglot
from sqlglot import expressions as exp
from sqlglot.errors import ParseError, TokenError


class MySQLStorageError(Exception):
    pass


def _names(key):
    if not isinstance(key, str) or not re.fullmatch(r"[0-9a-f]{32}", key):
        raise ValueError("Invalid MySQL dataset key.")
    return "clio_" + key, "cd_" + key[:28]


def _credentials(instance):
    try:
        content = json.loads((Path(instance) / "mysql-credentials.json").read_text())
        password = content["root_password"]
        if not isinstance(password, str) or not password:
            raise ValueError("Invalid MySQL password.")
        return password
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise MySQLStorageError("Local MySQL credentials are unavailable or invalid.") from exc


def _connect(instance, key=None):
    password = _credentials(instance)
    if key is None:
        user = "root"
        database = None
    else:
        database, user = _names(key)
        password = hmac.new(password.encode(), key.encode(), hashlib.sha256).hexdigest()
    try:
        return pymysql.connect(
            unix_socket=str(Path(instance) / "mysql.sock"), user=user, password=password,
            database=database, charset="utf8mb4", connect_timeout=5,
            read_timeout=10, write_timeout=10, autocommit=False,
        )
    except pymysql.MySQLError as exc:
        raise MySQLStorageError("Cannot connect to the private local MySQL server.") from exc


def _quoted(identifier):
    return "`" + identifier.replace("`", "``") + "`"


def _csv_content(headers, rows):
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(headers)
    writer.writerows(rows)
    content = output.getvalue()
    if len(content.encode("utf-8")) > 5 * 1024 * 1024:
        raise ValueError("The resulting data exceeds the 5 MB limit.")
    return content


def _replace(cursor, headers, rows):
    cursor.execute("SELECT * FROM data LIMIT 0")
    existing = [column[0] for column in cursor.description]
    if headers != existing:
        raise ValueError("Columns must match the existing dataset, in the same order.")
    cursor.execute("DELETE FROM data")
    placeholders = ", ".join(["%s"] * len(headers))
    if rows:
        cursor.executemany(f"INSERT INTO data VALUES ({placeholders})", rows)


def create(instance, key, headers, rows):
    schema, user = _names(key)
    if any(len(header) > 64 or header.casefold() == "__cliosight_row_id" for header in headers):
        raise ValueError("MySQL column names must be at most 64 characters and cannot use __cliosight_row_id.")
    password = hmac.new(_credentials(instance).encode(), key.encode(), hashlib.sha256).hexdigest()
    connection = _connect(instance)
    schema_created = False
    user_created = False
    try:
        with connection.cursor() as cursor:
            cursor.execute(f"CREATE DATABASE {_quoted(schema)} CHARACTER SET utf8mb4")
            schema_created = True
            columns = ", ".join(f"{_quoted(header)} LONGTEXT NOT NULL" for header in headers)
            cursor.execute(
                f"CREATE TABLE {_quoted(schema)}.data "
                f"(`__cliosight_row_id` BIGINT UNSIGNED NOT NULL AUTO_INCREMENT INVISIBLE PRIMARY KEY, {columns}) "
                "ENGINE=InnoDB"
            )
            cursor.execute("CREATE USER %s@'localhost' IDENTIFIED BY %s", (user, password))
            user_created = True
            cursor.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {_quoted(schema)}.data "
                           "TO %s@'localhost'", (user,))
        write(instance, key, headers, rows)
    except (pymysql.MySQLError, MySQLStorageError, ValueError) as exc:
        try:
            with connection.cursor() as cursor:
                if user_created:
                    cursor.execute("DROP USER %s@'localhost'", (user,))
                if schema_created:
                    cursor.execute(f"DROP DATABASE {_quoted(schema)}")
        except pymysql.MySQLError as cleanup_error:
            raise MySQLStorageError(f"MySQL setup failed and cleanup failed: {cleanup_error}") from exc
        if isinstance(exc, (MySQLStorageError, ValueError)):
            raise
        raise MySQLStorageError(f"Could not create the MySQL dataset: {exc}") from exc
    finally:
        connection.close()


def remove(instance, key):
    schema, user = _names(key)
    password = hmac.new(_credentials(instance).encode(), key.encode(), hashlib.sha256).hexdigest()
    connection = _connect(instance)
    try:
        with connection.cursor() as cursor:
            cursor.execute("DROP USER %s@'localhost'", (user,))
            try:
                cursor.execute(f"DROP DATABASE {_quoted(schema)}")
            except pymysql.MySQLError as exc:
                try:
                    cursor.execute("CREATE USER %s@'localhost' IDENTIFIED BY %s", (user, password))
                    cursor.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {_quoted(schema)}.data "
                                   "TO %s@'localhost'", (user,))
                except pymysql.MySQLError as restore_error:
                    raise MySQLStorageError(f"MySQL deletion failed and access could not be restored: "
                                            f"{restore_error}") from exc
                raise MySQLStorageError(f"MySQL deletion failed; dataset access was restored: {exc}") from exc
    except pymysql.MySQLError as exc:
        raise MySQLStorageError(f"Could not remove the MySQL dataset: {exc}") from exc
    finally:
        connection.close()


def read(instance, key):
    connection = _connect(instance, key)
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT * FROM data ORDER BY `__cliosight_row_id`")
            return _csv_content([column[0] for column in cursor.description], cursor.fetchall())
    except pymysql.MySQLError as exc:
        raise MySQLStorageError(f"Could not read the MySQL dataset: {exc}") from exc
    finally:
        connection.close()


def write(instance, key, headers, rows):
    connection = _connect(instance, key)
    try:
        with connection.cursor() as cursor:
            _replace(cursor, headers, rows)
        connection.commit()
    except pymysql.MySQLError as exc:
        connection.rollback()
        raise MySQLStorageError(f"Could not save the MySQL dataset: {exc}") from exc
    finally:
        connection.close()


def query(instance, key, sql, writable=False, draft=None, result_limit=500):
    if not sql.strip() or len(sql) > 10000:
        raise ValueError("Enter a SQL statement of at most 10,000 characters.")
    try:
        statements = sqlglot.parse(sql, read="mysql")
    except (ParseError, TokenError) as exc:
        raise ValueError(f"SQL error: {exc}") from exc
    allowed = (exp.Select, exp.Union, exp.Intersect, exp.Except)
    if writable:
        allowed += (exp.Insert, exp.Update, exp.Delete)
    if len(statements) != 1 or not isinstance(statements[0], allowed):
        raise ValueError("Use a single SELECT, INSERT, UPDATE, or DELETE statement." if writable
                         else "Use a single read-only SELECT statement.")
    is_write = isinstance(statements[0], (exp.Insert, exp.Update, exp.Delete))
    connection = _connect(instance, key)
    try:
        with connection.cursor() as cursor:
            cursor.execute("SET SESSION MAX_EXECUTION_TIME = 2000")
            if draft is not None:
                headers, rows = draft
                _replace(cursor, headers, rows)
            if is_write:
                cursor.execute(sql)
                cursor.execute("SELECT * FROM data ORDER BY `__cliosight_row_id`")
                updated = _csv_content([column[0] for column in cursor.description], cursor.fetchall())
        if is_write:
            result_headers, result_rows, truncated = [], [], False
        else:
            updated = None
            with connection.cursor(pymysql.cursors.SSCursor) as cursor:
                cursor.execute(sql)
                if cursor.description is None:
                    raise ValueError("The SELECT statement must return columns.")
                result_headers = [column[0] for column in cursor.description]
                result_rows = cursor.fetchmany(result_limit + 1)
                truncated = len(result_rows) > result_limit
        connection.rollback()
        return result_headers, result_rows[:result_limit], truncated, updated
    except pymysql.MySQLError as exc:
        if exc.args and exc.args[0] in (2003, 2006, 2013):
            raise MySQLStorageError("The MySQL connection failed while running the query.") from exc
        raise ValueError(f"SQL error: {exc}") from exc
    finally:
        connection.close()

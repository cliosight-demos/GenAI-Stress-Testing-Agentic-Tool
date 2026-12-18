"""Secure a newly initialized, socket-only local MySQL instance."""

import json
import os
import secrets
from pathlib import Path

import pymysql

ROOT = Path(__file__).resolve().parent
instance = Path(os.environ.get("CLIOSIGHT_INSTANCE", ROOT / "instance"))
credentials = instance / "mysql-credentials.json"
socket = instance / "mysql.sock"

if credentials.exists():
    raise SystemExit("MySQL credentials already exist; refusing to overwrite them.")

password = secrets.token_urlsafe(32)
fd = os.open(str(credentials), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
with os.fdopen(fd, "w") as file:
    json.dump({"root_password": password}, file)

try:
    connection = pymysql.connect(unix_socket=str(socket), user="root", password="", connect_timeout=5)
    try:
        with connection.cursor() as cursor:
            cursor.execute("ALTER USER 'root'@'localhost' IDENTIFIED BY %s", (password,))
        connection.commit()
    finally:
        connection.close()
except pymysql.MySQLError as exc:
    raise SystemExit(f"MySQL setup failed: {exc}. Keep the credentials file for recovery.") from exc

print("MySQL root password secured in the private instance directory.")

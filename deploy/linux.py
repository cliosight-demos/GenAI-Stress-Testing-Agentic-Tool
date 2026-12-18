"""Run from the checkout root with python3.12 -m deploy.linux."""

import argparse
import getpass
import os
import platform
import sqlite3
import subprocess
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
ENV = ROOT / ".venv-linux"
PYTHON = ENV / "bin" / "python"


def configure():
    os.umask(0o077)
    os.chdir(ROOT)
    state = Path(os.environ.get("CLIOSIGHT_INSTANCE", Path.home() / ".local/share/cliosight"))
    if not state.is_absolute() or state.resolve() == ROOT or ROOT in state.resolve().parents:
        raise SystemExit("Choose an absolute CLIOSIGHT_INSTANCE outside the checkout.")
    state.mkdir(mode=0o700, parents=True, exist_ok=True)
    if state.stat().st_uid != os.getuid() or state.stat().st_mode & 0o077:
        raise SystemExit(f"{state} must be owned by this user and private (mode 700).")
    os.environ.update(CLIOSIGHT_INSTANCE=str(state), CLIOSIGHT_HOSTED="1",
                      CLIOSIGHT_ALLOW_REGISTRATION="0")
    os.environ.setdefault("CLIOSIGHT_TRUSTED_PROXIES", "0")


def install():
    if (sys.platform != "linux" or platform.machine() != "x86_64"
            or sys.version_info[:2] != (3, 12)):
        raise SystemExit("The lock targets Ubuntu 24.04 x86-64 with Python 3.12.")
    subprocess.run([sys.executable, "-m", "venv", str(ENV)], check=True)
    subprocess.run([str(PYTHON), "-m", "pip", "install", "--require-hashes",
                    "--only-binary=:all:", "-r", "deploy/linux.lock"], check=True)
    subprocess.run([str(PYTHON), "-m", "pip", "check"], check=True)
    subprocess.run([str(PYTHON), "-c", "from app import init_db; init_db()"], check=True)


def account():
    from app import app, create_account, init_db

    if not sys.stdin.isatty():
        raise SystemExit("Run account creation in an interactive terminal.")
    username = input("Username: ").strip()
    password = getpass.getpass("Password: ")
    if password != getpass.getpass("Confirm password: "):
        raise SystemExit("Passwords do not match.")
    init_db()
    with app.app_context():
        try:
            create_account(username, password)
        except ValueError as exc:
            raise SystemExit(str(exc)) from exc
        except sqlite3.IntegrityError as exc:
            raise SystemExit("Username already exists; no changes made.") from exc
    print("Account created.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("install", "account", "web", "worker"))
    action = parser.parse_args().action
    if os.getuid() == 0:
        parser.error("Use a dedicated, unprivileged Linux user.")
    if action != "install" and Path(sys.prefix) != ENV:
        parser.error("Run install first, then use .venv-linux/bin/python -m deploy.linux")
    configure()
    if action == "install":
        install()
    elif action == "account":
        account()
    elif action == "web":
        os.execl(str(PYTHON), str(PYTHON), "-m", "gunicorn", "--bind", "127.0.0.1:5000",
                 "--workers", "1", "--threads", "4", "--timeout", "300", "app:app")
    else:
        os.execl(str(PYTHON), str(PYTHON), "automation_worker.py")


if __name__ == "__main__":
    main()

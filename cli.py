import argparse
import getpass
import http.cookiejar
import os
from pathlib import Path

import requests

from cliosight_client import CliosightClient


def main():
    parser = argparse.ArgumentParser(description="Cliosight prototype CLI")
    parser.add_argument("--url", default="http://127.0.0.1:5000", help="Prototype server URL")
    parser.add_argument("--cookies", default=str(Path.home() / ".cliosight-demo" / "cookies.txt"))
    subcommands = parser.add_subparsers(dest="command", required=True)
    login = subcommands.add_parser("login", help="Sign in to an existing account")
    login.add_argument("username")
    subcommands.add_parser("list", help="List your CSV datasets")
    upload = subcommands.add_parser("upload", help="Upload a CSV")
    upload.add_argument("path")
    upload.add_argument("--database", choices=("sqlite", "mysql"), default="sqlite",
                        help="Storage database (default: sqlite)")
    read = subcommands.add_parser("read", help="Print a dataset")
    read.add_argument("id", type=int)
    args = parser.parse_args()

    cookie_path = Path(args.cookies).expanduser()
    cookie_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    jar = http.cookiejar.MozillaCookieJar(str(cookie_path))
    if cookie_path.exists():
        jar.load(ignore_discard=True, ignore_expires=False)
    session = requests.Session()
    session.cookies = jar
    client = CliosightClient(args.url, session)
    try:
        if args.command == "login":
            client.login(args.username, getpass.getpass())
            print("Signed in.")
        elif args.command == "list":
            for item in client.datasets():
                print(f"{item['id']}\t{item['name']}")
        elif args.command == "upload":
            print(f"Uploaded dataset {client.upload_csv(args.path, database_id=args.database)}.")
        elif args.command == "read":
            print(client.read_dataset(args.id).to_string(index=False))
        fd = os.open(str(cookie_path), os.O_WRONLY | os.O_CREAT, 0o600)
        os.close(fd)
        os.chmod(cookie_path, 0o600)
        jar.save(ignore_discard=True, ignore_expires=False)
    except (requests.RequestException, ValueError, OSError) as exc:
        parser.exit(1, f"Error: {exc}\n")


if __name__ == "__main__":
    main()

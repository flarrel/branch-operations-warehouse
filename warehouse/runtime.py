"""Manage the local database, mock receipts API, and dashboard server."""

import argparse
import json
import os
import secrets
import signal
import subprocess
import sys
import time
from urllib.error import URLError
from urllib.request import urlopen

import psycopg
from psycopg import sql

from .config import BI_PORT, HOST, PG_PORT, REPO, RUNTIME, SOURCE_PORT, TOOLCHAIN, connection_options
from .source import generate

SECRET_FILE = RUNTIME / "credentials.json"
PG_BIN = TOOLCHAIN / "postgres" / "bin"
PG_DATA = RUNTIME / "pgdata"


def credentials():
    if not SECRET_FILE.exists():
        with os.fdopen(os.open(SECRET_FILE, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as file:
            json.dump({
                "branch_owner": secrets.token_urlsafe(30),
                "branch_reader": secrets.token_urlsafe(30),
                "metabase_password": secrets.token_urlsafe(24) + "7!",
                "metabase_encryption": secrets.token_hex(32),
            }, file)
    return json.loads(SECRET_FILE.read_text())


def pgctl(action, **options):
    arguments = [str(PG_BIN / "pg_ctl"), "-D", str(PG_DATA), action]
    for name, value in options.items():
        arguments.extend((f"-{name}", str(value)))
    return subprocess.run(arguments, check=False, cwd=RUNTIME).returncode


def start_db():
    passwords = credentials()
    if not (PG_DATA / "PG_VERSION").exists():
        passfile = RUNTIME / "initdb-password"
        with os.fdopen(os.open(passfile, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as file:
            file.write(passwords["branch_owner"] + "\n")
        try:
            subprocess.run(
                [str(PG_BIN / "initdb"), "-D", str(PG_DATA), "-U", "branch_owner",
                 "--no-locale", "--encoding=UTF8", "--auth-local=trust",
                 "--auth-host=scram-sha-256", f"--pwfile={passfile}"], check=True
            )
        finally:
            passfile.unlink()
    if pgctl("status") != 0:
        rc = pgctl("start", l=RUNTIME / "postgres.log",
                   o=f"-h {HOST} -p {PG_PORT} -c unix_socket_directories=")
        if rc:
            raise RuntimeError("PostgreSQL did not start. See runtime/postgres.log.")

    with psycopg.connect(**(connection_options() | {"dbname": "postgres"}), autocommit=True) as conn:
        if conn.execute("SELECT 1 FROM pg_database WHERE datname = 'branch_ops'").fetchone() is None:
            conn.execute("CREATE DATABASE branch_ops")
        if conn.execute("SELECT 1 FROM pg_roles WHERE rolname = 'branch_reader'").fetchone() is None:
            conn.execute(sql.SQL("CREATE ROLE branch_reader LOGIN PASSWORD {}").format(
                sql.Literal(passwords["branch_reader"])
            ))

    with psycopg.connect(**connection_options()) as conn:
        for migration in sorted((REPO / "sql").glob("[0-9]*.sql")):
            conn.execute(migration.read_text())
        conn.execute("REVOKE ALL ON SCHEMA public FROM PUBLIC")
        conn.execute("GRANT USAGE ON SCHEMA reporting TO branch_reader")
        conn.execute("GRANT SELECT ON ALL TABLES IN SCHEMA reporting TO branch_reader")
        conn.execute("REVOKE EXECUTE ON ALL ROUTINES IN SCHEMA reporting FROM PUBLIC")


def http_ready(url):
    try:
        with urlopen(url, timeout=2) as response:
            return response.status == 200
    except (URLError, OSError):
        return False


def wait_for(url, process, log_path, timeout):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError(f"Service exited with code {process.returncode}. See {log_path}.")
        if http_ready(url):
            return
        time.sleep(1)
    raise RuntimeError(f"Service startup timed out. See {log_path}.")


def start_service(name, url, arguments, env=None, timeout=30):
    if http_ready(url):
        return
    log_path = RUNTIME / f"{name}.log"
    with log_path.open("ab") as log:
        process = subprocess.Popen(
            arguments, cwd=RUNTIME, stdout=log, stderr=log, env=env, start_new_session=True
        )
    (RUNTIME / f"{name}.pid").write_text(f"{process.pid}\n")
    wait_for(url, process, log_path, timeout)


def start_source():
    generate(RUNTIME / "fixtures")
    env = os.environ | {"PYTHONPATH": str(REPO), "TMPDIR": str(RUNTIME / "tmp")}
    start_service("source", f"http://{HOST}:{SOURCE_PORT}/health",
                  [sys.executable, "-m", "warehouse.source", "serve"], env)


def start_bi():
    passwords = credentials()
    app = RUNTIME / "metabase"
    app.mkdir(exist_ok=True)
    env = os.environ | {
        "MB_JETTY_HOST": HOST,
        "MB_JETTY_PORT": str(BI_PORT),
        "MB_DB_FILE": str(app / "application.db"),
        "MB_PLUGINS_DIR": str(app / "plugins"),
        "MB_ANON_TRACKING_ENABLED": "false",
        "MB_CHECK_FOR_UPDATES": "false",
        "MB_ENCRYPTION_SECRET_KEY": passwords["metabase_encryption"],
        "MB_LOAD_SAMPLE_CONTENT": "false",
        "TMPDIR": str(RUNTIME / "tmp"),
    }
    java = TOOLCHAIN / "java25" / "Contents" / "Home" / "bin" / "java"
    start_service(
        "metabase", f"http://{HOST}:{BI_PORT}/api/health",
        [str(java), "-Xmx2g", "--add-opens", "java.base/java.nio=ALL-UNNAMED",
         f"-Djava.io.tmpdir={RUNTIME / 'tmp'}", "-jar", str(TOOLCHAIN / "downloads" / "metabase.jar")],
        env, timeout=240,
    )


def stop_service(name, marker):
    pid_file = RUNTIME / f"{name}.pid"
    if not pid_file.exists():
        return
    pid = int(pid_file.read_text())
    result = subprocess.run(["ps", "-p", str(pid), "-o", "command="], capture_output=True, text=True)
    if marker in result.stdout:
        os.kill(pid, signal.SIGTERM)
        for _ in range(100):
            state = subprocess.run(
                ["ps", "-p", str(pid), "-o", "stat="], capture_output=True, text=True
            ).stdout.strip()
            if not state or "Z" in state:
                break
            time.sleep(0.1)
    pid_file.unlink()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("start", "bi", "stop"))
    args = parser.parse_args()
    RUNTIME.mkdir(mode=0o700, parents=True, exist_ok=True)
    (RUNTIME / "tmp").mkdir(exist_ok=True)
    if args.action == "start":
        start_db()
        start_source()
    elif args.action == "bi":
        start_bi()
    else:
        stop_service("metabase", str(TOOLCHAIN / "downloads" / "metabase.jar"))
        stop_service("source", "-m warehouse.source serve")
        if (PG_DATA / "PG_VERSION").exists() and pgctl("status") == 0:
            if pgctl("stop", m="fast"):
                raise RuntimeError("PostgreSQL did not stop.")


if __name__ == "__main__":
    main()

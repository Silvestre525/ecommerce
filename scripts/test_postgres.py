#!/usr/bin/env python3
"""Run tests in a private PostgreSQL cluster; never reuse a configured database."""
import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pg-bin", default="/usr/lib/postgresql/15/bin")
    parser.add_argument("--timeout", type=int, default=600)
    parser.add_argument("pytest_args", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        parser.error("Run as a normal user: PostgreSQL refuses root.")
    pg = Path(args.pg_bin)
    for binary in ("initdb", "pg_ctl", "createdb", "postgres"):
        if not (pg / binary).is_file():
            parser.error(f"Missing {pg / binary}; install PostgreSQL server tools or set --pg-bin.")
    root = Path(tempfile.mkdtemp(prefix="ecommerce-pg-"))
    data = root / "data"
    env = {key: value for key, value in os.environ.items() if not key.startswith("PG")}
    env.update(
        DJANGO_SETTINGS_MODULE="core.test_postgres_settings", TEST_DB_NAME="test_ecommerce_isolated",
        TEST_DB_USER="ecommerce_test", TEST_DB_PASSWORD="disposable-only",
        TEST_DB_HOST=str(root), TEST_DB_PORT="55439",
    )
    project = Path(__file__).resolve().parents[1]

    def run(*command):
        subprocess.run([str(arg) for arg in command], check=True, env=env, cwd=project, timeout=30)

    print(f"Private, disposable PostgreSQL cluster: {root}", flush=True)
    try:
        run(pg / "initdb", "-D", data, "-U", "ecommerce_test", "-A", "trust", "--no-locale", "--encoding=UTF8")
        run(pg / "pg_ctl", "-D", data, "-l", root / "postgres.log", "-o",
            f"-F -p 55439 -c listen_addresses= -k {root}", "-w", "-t", "20", "start")
        run(pg / "createdb", "-h", root, "-p", "55439", "-U", "ecommerce_test", "test_ecommerce_isolated")
        pytest_args = args.pytest_args or ["-q"]
        if pytest_args and pytest_args[0] == "--":
            pytest_args = pytest_args[1:]
        return subprocess.run(
            [sys.executable, "-m", "pytest", "--ds=core.test_postgres_settings", "--create-db", *pytest_args],
            cwd=project, env=env, timeout=args.timeout,
        ).returncode
    finally:
        if (data / "PG_VERSION").exists():
            status = subprocess.run([str(pg / "pg_ctl"), "-D", str(data), "status"], env=env,
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10)
            if status.returncode == 0:
                # If shutdown fails, leave the files for inspection rather than delete a running cluster.
                run(pg / "pg_ctl", "-D", data, "-m", "fast", "-w", "-t", "20", "stop")
        shutil.rmtree(root)
        print("Disposable PostgreSQL cluster stopped and removed.", flush=True)


if __name__ == "__main__":
    raise SystemExit(main())

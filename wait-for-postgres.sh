#!/bin/sh
set -eu

# Use authenticated readiness, not a TCP-only probe. Never print connection details.
python - <<'PY'
import os
import sys
import time

import psycopg2

try:
    timeout = int(os.getenv("DB_WAIT_TIMEOUT", "60"))
    if not 1 <= timeout <= 300:
        raise ValueError
except ValueError:
    sys.exit("DB_WAIT_TIMEOUT must be an integer between 1 and 300 seconds")

required = ("DB_HOST", "DB_NAME", "DB_USER", "DB_PASSWORD")
if any(not os.getenv(name) for name in required):
    sys.exit("Database readiness requires DB_HOST, DB_NAME, DB_USER and DB_PASSWORD")

deadline = time.monotonic() + timeout
while time.monotonic() < deadline:
    try:
        connection = psycopg2.connect(
            host=os.environ["DB_HOST"],
            port=os.getenv("DB_PORT", "5432"),
            dbname=os.environ["DB_NAME"],
            user=os.environ["DB_USER"],
            password=os.environ["DB_PASSWORD"],
            sslmode=os.getenv("DB_SSLMODE", "prefer"),
            connect_timeout=max(1, min(3, int(deadline - time.monotonic()))),
            options="-c statement_timeout=3000",
        )
        try:
            with connection.cursor() as cursor:
                cursor.execute("SELECT 1")
        finally:
            connection.close()
        break
    except psycopg2.OperationalError:
        time.sleep(min(1, max(0, deadline - time.monotonic())))
else:
    sys.exit("PostgreSQL readiness timed out")
PY

if [ "$#" -gt 0 ]; then
    exec "$@"
fi

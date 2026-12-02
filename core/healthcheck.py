"""Silent, loopback-only HTTP readiness probe for the container healthcheck."""

import os
from http.client import HTTPConnection, HTTPException


def main():
    hosts = [host.strip() for host in os.getenv("ALLOWED_HOSTS", "localhost").split(",") if host.strip()]
    host = hosts[0].lstrip(".") if hosts else "localhost"
    if host == "*":
        host = "localhost"
    connection = HTTPConnection("127.0.0.1", 8000, timeout=10)
    try:
        connection.request("GET", "/health/ready/", headers={"Host": host})
        return 0 if connection.getresponse().status == 200 else 1
    except (OSError, HTTPException, ValueError):
        return 1
    finally:
        connection.close()


if __name__ == "__main__":
    raise SystemExit(main())

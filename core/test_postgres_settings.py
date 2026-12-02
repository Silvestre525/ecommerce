"""Disposable PostgreSQL only. Never fall back to the application's DB_* values."""

import os

from django.core.exceptions import ImproperlyConfigured

from .test_settings import *  # noqa: F403


def required_test_env(name):
    value = os.getenv(name, "").strip()
    if not value:
        raise ImproperlyConfigured(f"{name} is required for isolated PostgreSQL tests")
    return value


_test_db_name = required_test_env("TEST_DB_NAME")
if not _test_db_name.startswith("test_"):
    raise ImproperlyConfigured("TEST_DB_NAME must start with test_ and refer to a disposable database")

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": _test_db_name,
        "USER": required_test_env("TEST_DB_USER"),
        "PASSWORD": required_test_env("TEST_DB_PASSWORD"),
        "HOST": required_test_env("TEST_DB_HOST"),
        "PORT": os.getenv("TEST_DB_PORT", "5432"),
        "CONN_MAX_AGE": 0,
        "OPTIONS": {"connect_timeout": 3},
        "TEST": {"NAME": f"test_{_test_db_name}"},
    },
}

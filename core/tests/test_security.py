import json
import logging
import os
import subprocess
import sys

import pytest
from django.core.management import call_command, get_commands
from django.core.management.base import CommandError
from rest_framework.request import Request
from rest_framework.test import APIRequestFactory

from core.demo import require_demo_data
from core.environment import env_bool
from core.logging import RedactingFormatter
from core.pagination import StandardResultsSetPagination


def load_settings(module="core.settings", **values):
    script = (
        "import importlib, json; "
        f"s = importlib.import_module({module!r}); "
        "print(json.dumps({name: getattr(s, name) for name in "
        "['APP_ENV', 'DEBUG', 'SECRET_KEY', 'ALLOWED_HOSTS', 'ALLOW_DEMO_DATA', "
        "'SECURE_SSL_REDIRECT', 'SESSION_COOKIE_SECURE', 'CSRF_COOKIE_SECURE', "
        "'SECURE_PROXY_SSL_HEADER', 'DATABASES', 'CACHES', 'CELERY_BROKER_URL', "
        "'CELERY_BEAT_SCHEDULE', 'ORDER_RESERVATION_MINUTES', 'AFIP_ENABLED', "
        "'AFIP_PRODUCTION', 'AFIP_PRODUCTION_ENABLED', 'AFIPSDK_CUIT', 'AFIPSDK_POS', 'AFIPSDK_TYPE']}))"
    )
    return subprocess.run(
        [sys.executable, "-c", script],
        env={"PATH": os.environ.get("PATH", ""), "DJANGO_LOAD_DOTENV": "false", **values},
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )


def test_default_environment_requires_secret_without_explicit_dev_opt_in():
    result = load_settings()
    assert result.returncode != 0
    assert "SECRET_KEY is required" in result.stderr
    result = load_settings(SECRET_KEY="supplied-local-key")
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["APP_ENV"] == "development"


@pytest.mark.parametrize("environment", ["development", "test"])
def test_explicit_local_environment_allows_fallback(environment):
    result = load_settings(APP_ENV=environment)
    assert result.returncode == 0, result.stderr
    config = json.loads(result.stdout)
    assert config["DEBUG"] is False
    assert config["ALLOW_DEMO_DATA"] is False
    assert config["SECRET_KEY"].startswith("django-insecure-")
    assert config["SECURE_PROXY_SSL_HEADER"] is None


@pytest.mark.parametrize("environment", ["production", "staging", "typo"])
def test_nonlocal_environments_require_secret(environment):
    result = load_settings(APP_ENV=environment)
    assert result.returncode != 0
    assert "SECRET_KEY is required" in result.stderr


PRODUCTION = {
    "APP_ENV": "production",
    "SECRET_KEY": "test-only-strong-key-not-a-real-secret-28df903ac17e546b9872a",
    "ALLOWED_HOSTS": "shop.example.invalid, api.example.invalid",
}


def test_production_security_defaults_and_demo_lock():
    result = load_settings(**PRODUCTION, ALLOW_DEMO_DATA="true", DEBUG="invalid")
    assert result.returncode == 0, result.stderr
    config = json.loads(result.stdout)
    assert config["DEBUG"] is False
    assert config["ALLOW_DEMO_DATA"] is False
    assert config["SESSION_COOKIE_SECURE"] is True
    assert config["CSRF_COOKIE_SECURE"] is True
    assert config["SECURE_SSL_REDIRECT"] is True
    assert config["SECURE_PROXY_SSL_HEADER"] is None
    assert config["ALLOWED_HOSTS"] == ["shop.example.invalid", "api.example.invalid"]


def test_production_rejects_debug_and_weak_keys_and_wildcard_hosts():
    for overrides, message in [
        ({"DEBUG": "true"}, "DEBUG must be false"),
        ({"SECRET_KEY": "weak"}, "SECRET_KEY must be a strong key"),
        ({"ALLOWED_HOSTS": "*"}, "Set explicit ALLOWED_HOSTS"),
        ({"ALLOWED_HOSTS": ""}, "Set explicit ALLOWED_HOSTS"),
    ]:
        result = load_settings(**(PRODUCTION | overrides))
        assert result.returncode != 0
        assert message in result.stderr


def test_proxy_header_requires_opt_in():
    result = load_settings(**PRODUCTION, TRUST_PROXY_HEADERS="true")
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["SECURE_PROXY_SSL_HEADER"] == ["HTTP_X_FORWARDED_PROTO", "https"]


def test_test_settings_ignore_production_services():
    result = load_settings(
        "core.test_settings", APP_ENV="production", DB_HOST="production.invalid",
        CACHE_URL="redis://production.invalid/1", CELERY_BROKER_URL="redis://production.invalid/0",
    )
    assert result.returncode == 0, result.stderr
    config = json.loads(result.stdout)
    assert config["DATABASES"]["default"]["NAME"] == ":memory:"
    assert config["CACHES"]["default"]["BACKEND"].endswith("LocMemCache")
    assert config["CELERY_BROKER_URL"] == "memory://"
    assert config["APP_ENV"] == "test"


def test_postgres_settings_never_fall_back_to_application_database():
    result = load_settings("core.test_postgres_settings", DB_NAME="production", DB_HOST="production.invalid")
    assert result.returncode != 0
    assert "TEST_DB_NAME is required" in result.stderr
    result = load_settings("core.test_postgres_settings", TEST_DB_NAME="production")
    assert result.returncode != 0
    assert "TEST_DB_NAME must start with test_" in result.stderr


@pytest.mark.parametrize("raw, default, expected", [
    ("true", False, True), ("1", False, True), ("false", True, False),
    ("invalid", False, False), ("invalid", True, True), ("0", True, False),
])
def test_bool_parsing(monkeypatch, raw, default, expected):
    monkeypatch.setenv("CORE_TEST_BOOL", raw)
    assert env_bool("CORE_TEST_BOOL", default) is expected


@pytest.mark.parametrize("environment, enabled, allowed", [
    ("development", False, False), ("test", False, False),
    ("production", True, False), ("staging", True, False),
    ("development", True, True), ("test", True, True),
])
def test_demo_guard(settings, environment, enabled, allowed):
    settings.APP_ENV = environment
    settings.ALLOW_DEMO_DATA = enabled
    if allowed:
        require_demo_data()
    else:
        with pytest.raises(CommandError, match="Demo data requires"):
            require_demo_data()


@pytest.mark.parametrize("name", ["load_sample_data", "create_test_users"])
def test_demo_commands_block_before_any_database_access(settings, name):
    settings.APP_ENV = "production"
    settings.ALLOW_DEMO_DATA = True
    assert get_commands()[name] == "core"
    with pytest.raises(CommandError, match="Demo data requires"):
        call_command(name)


@pytest.mark.parametrize("query, expected", [("", 20), ("?page_size=50", 50), ("?page_size=1000", 100), ("?page_size=invalid", 20)])
def test_pagination_is_bounded(query, expected):
    request = Request(APIRequestFactory().get("/api/product/" + query))
    paginator = StandardResultsSetPagination()
    page = paginator.paginate_queryset(list(range(150)), request)
    assert len(page) == expected
    assert paginator.page.paginator.count == 150


def test_global_rates_and_broker_limits(settings):
    assert settings.REST_FRAMEWORK["DEFAULT_THROTTLE_RATES"] == {
        "anon": "100/hour", "user": "1000/hour", "login": "10/min",
        "register": "5/hour", "login_account": "10/hour",
    }
    assert settings.REST_FRAMEWORK["NUM_PROXIES"] == 0
    assert settings.CELERY_BROKER_CONNECTION_MAX_RETRIES == 5
    assert settings.CELERY_TASK_PUBLISH_RETRY_POLICY["max_retries"] == 2
    assert settings.CELERY_BROKER_TRANSPORT_OPTIONS["socket_timeout"] == 3


def test_beat_schedule_matches_registered_order_tasks(settings):
    from apps.order.tasks import expire_pending_orders, process_order_outbox

    assert settings.CELERY_BEAT_SCHEDULE == {
        "process-order-outbox": {"task": process_order_outbox.name, "schedule": 60.0},
        "expire-pending-orders": {"task": expire_pending_orders.name, "schedule": 60.0},
    }


def test_order_reservation_default_and_override():
    result = load_settings(APP_ENV="development")
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["ORDER_RESERVATION_MINUTES"] == 30
    result = load_settings(APP_ENV="development", ORDER_RESERVATION_MINUTES="1")
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["ORDER_RESERVATION_MINUTES"] == 1


@pytest.mark.parametrize("value", ["0", "-1", "invalid"])
def test_order_reservation_rejects_invalid_values(value):
    result = load_settings(APP_ENV="development", ORDER_RESERVATION_MINUTES=value)
    assert result.returncode != 0
    assert "ORDER_RESERVATION_MINUTES must be" in result.stderr


@pytest.mark.parametrize("value", ["false", "invalid", ""])
def test_afip_gates_fail_closed(value):
    result = load_settings(
        APP_ENV="development", AFIP_ENABLED=value, AFIP_PRODUCTION=value,
        AFIP_PRODUCTION_ENABLED=value,
    )
    assert result.returncode == 0, result.stderr
    config = json.loads(result.stdout)
    assert config["AFIP_ENABLED"] is False
    assert config["AFIP_PRODUCTION"] is False
    assert config["AFIP_PRODUCTION_ENABLED"] is False


def test_afip_defaults_do_not_select_fiscal_configuration():
    result = load_settings(APP_ENV="development")
    assert result.returncode == 0, result.stderr
    config = json.loads(result.stdout)
    assert config["AFIP_ENABLED"] is False
    assert config["AFIP_PRODUCTION"] is False
    assert config["AFIP_PRODUCTION_ENABLED"] is False
    assert config["AFIPSDK_CUIT"] == ""
    assert config["AFIPSDK_POS"] is None
    assert config["AFIPSDK_TYPE"] is None


def test_sdk_configuration_does_not_implicitly_enable_afip():
    result = load_settings(
        APP_ENV="development", AFIPSDK_CUIT="20123456786", AFIPSDK_POS="1", AFIPSDK_TYPE="11",
    )
    assert result.returncode == 0, result.stderr
    config = json.loads(result.stdout)
    assert config["AFIPSDK_CUIT"] == "20123456786"
    assert config["AFIPSDK_POS"] == 1
    assert config["AFIPSDK_TYPE"] == 11
    assert config["AFIP_ENABLED"] is False


def test_test_settings_disable_inherited_afip_gates():
    result = load_settings(
        "core.test_settings", AFIP_ENABLED="true", AFIP_PRODUCTION="true",
        AFIP_PRODUCTION_ENABLED="true", AFIPSDK_ACCESS_TOKEN="not-a-real-token",
        AFIPSDK_POS="invalid",
    )
    assert result.returncode == 0, result.stderr
    config = json.loads(result.stdout)
    assert config["AFIP_ENABLED"] is False
    assert config["AFIP_PRODUCTION"] is False
    assert config["AFIP_PRODUCTION_ENABLED"] is False
    assert config["AFIPSDK_POS"] is None


def test_logging_redacts_secrets_credentials_and_tokens():
    formatter = RedactingFormatter("%(message)s", secrets=["known-secret-value"])
    record = logging.LogRecord(
        "test", logging.ERROR, __file__, 1,
        'known-secret-value redis://user:pass@redis/0 redis://:pass-only@redis/1 password="hunter2" '
        'Authorization: Bearer abc123 /?token=query-secret', (), None,
    )
    result = formatter.format(record)
    for secret in ["known-secret-value", "user:pass", "pass-only", "hunter2", "abc123", "query-secret"]:
        assert secret not in result
    assert "[REDACTED]" in result


def test_http_cors_allowlist(client, settings):
    settings.CORS_ALLOWED_ORIGINS = ["https://frontend.example.invalid"]
    allowed = client.get("/__cors_probe__", HTTP_ORIGIN="https://frontend.example.invalid")
    assert allowed["Access-Control-Allow-Origin"] == "https://frontend.example.invalid"
    denied = client.get("/__cors_probe__", HTTP_ORIGIN="https://untrusted.example.invalid")
    assert "Access-Control-Allow-Origin" not in denied


def test_forwarded_https_header_is_ignored_by_default(settings):
    request = APIRequestFactory().get("/", HTTP_X_FORWARDED_PROTO="https")
    settings.SECURE_PROXY_SSL_HEADER = None
    assert request.is_secure() is False
    settings.SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
    assert request.is_secure() is True


def test_logging_redacts_exception_text():
    try:
        raise ValueError("password=exception-secret")
    except ValueError:
        record = logging.LogRecord("test", logging.ERROR, __file__, 1, "failed", (), sys.exc_info())
    assert "exception-secret" not in RedactingFormatter("%(message)s").format(record)

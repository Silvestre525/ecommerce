
import time
from http.client import HTTPException
from unittest.mock import patch

import pytest
from django.core.cache import cache
from django.db import OperationalError
from django_redis.exceptions import ConnectionInterrupted
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import RedisError
from redis.exceptions import TimeoutError as RedisTimeoutError
from rest_framework.throttling import AnonRateThrottle

from core.exceptions import exception_handler
from core.healthcheck import main as probe
from core.tests.health_urls import ThrottleProbe

SENSITIVE = "private-marker-do-not-log"


@pytest.fixture(autouse=True)
def isolated_http_settings(settings):
    settings.ROOT_URLCONF = "core.tests.health_urls"
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def db_cursor():
    # No migrations or external DB: only exercise the readiness SQL contract.
    with patch("core.health.connection.cursor") as cursor:
        cursor.return_value.__enter__.return_value.fetchone.return_value = (1,)
        yield cursor


def assert_safe_failure(response, caplog, capfd, logger_name, error_type):
    assert response.status_code == 503
    assert "no-store" in response["Cache-Control"]
    records = [record for record in caplog.records if record.name == logger_name]
    assert len(records) == 1
    assert records[0].getMessage().endswith(f"error_type={error_type}")
    assert records[0].exc_info is None
    captured = capfd.readouterr()
    assert SENSITIVE not in response.content.decode() + caplog.text + captured.out + captured.err


def test_live_does_not_use_database_cache_or_drf(client):
    with (
        patch("core.health.connection.cursor", side_effect=AssertionError("DB accessed")),
        patch("core.health.cache.get", side_effect=AssertionError("cache accessed")),
        patch.object(AnonRateThrottle, "allow_request", side_effect=AssertionError("DRF accessed")),
    ):
        response = client.get("/health/live/", HTTP_AUTHORIZATION="Token invalid")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
    assert "no-store" in response["Cache-Control"]


def test_ready_uses_select_one_and_locmem_cache(client, db_cursor):
    with patch.object(AnonRateThrottle, "allow_request", side_effect=AssertionError("DRF accessed")):
        response = client.get("/health/ready/", HTTP_AUTHORIZATION="Token invalid")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
    db_cursor.return_value.__enter__.return_value.execute.assert_called_once_with("SELECT 1")


def test_ready_uses_distinct_cache_keys_with_five_second_ttl(client, db_cursor):
    with patch("core.health.cache.set", wraps=cache.set) as set_value:
        assert client.get("/health/ready/").status_code == 200
        assert client.get("/health/ready/").status_code == 200
    first, second = set_value.call_args_list
    assert first.args[0].startswith("health:ready:")
    assert first.args[0] != second.args[0]
    assert first.kwargs == second.kwargs == {"timeout": 5}


def test_ready_db_outage_is_safe_503(client, db_cursor, caplog, capfd):
    db_cursor.side_effect = OperationalError(SENSITIVE)
    with patch("core.health.cache.set") as cache_set:
        response = client.get("/health/ready/")
    cache_set.assert_not_called()
    assert response.json() == {"status": "unavailable"}
    assert_safe_failure(response, caplog, capfd, "core.health", "OperationalError")


@pytest.mark.parametrize("method, error", [
    ("set", RedisConnectionError(SENSITIVE)),
    ("get", RedisTimeoutError(SENSITIVE)),
])
def test_ready_cache_outage_is_safe_503(client, db_cursor, caplog, capfd, method, error):
    with patch(f"core.health.cache.{method}", side_effect=error):
        response = client.get("/health/ready/")
    assert response.json() == {"status": "unavailable"}
    assert_safe_failure(response, caplog, capfd, "core.health", type(error).__name__)


def test_ready_cache_miss_is_not_reported_as_healthy(client, db_cursor, caplog, capfd):
    with patch("core.health.cache.get", return_value=None):
        response = client.get("/health/ready/")
    assert_safe_failure(response, caplog, capfd, "core.health", "RuntimeError")


def test_ready_recovers_after_cache_outage(client, db_cursor):
    with patch("core.health.cache.set", side_effect=RedisConnectionError(SENSITIVE)):
        assert client.get("/health/ready/").status_code == 503
    assert client.get("/health/ready/").status_code == 200


@pytest.mark.parametrize("path", ["/health/live/", "/health/ready/"])
def test_health_supports_head_and_rejects_writes(client, db_cursor, path):
    response = client.head(path)
    assert response.status_code == 200
    assert response.content == b""
    db_cursor.reset_mock()
    assert client.post(path).status_code == 405
    db_cursor.assert_not_called()


def test_only_exact_health_paths_are_exempt_from_production_ssl_redirect(client, settings, db_cursor):
    settings.SECURE_SSL_REDIRECT = True
    settings.SECURE_PROXY_SSL_HEADER = None
    settings.ALLOWED_HOSTS = ["shop.example.invalid"]
    for path in ("/health/live/", "/health/ready/"):
        assert client.get(path, HTTP_HOST="shop.example.invalid").status_code == 200
    for path in ("/__test__/throttled/", "/health/ready/extra", "/health/ready"):
        assert client.get(path, HTTP_HOST="shop.example.invalid").status_code == 301


@pytest.mark.parametrize("error", [
    RedisConnectionError(SENSITIVE), RedisTimeoutError(SENSITIVE), RedisError(SENSITIVE),
    ConnectionInterrupted(None), ConnectionError(SENSITIVE), TimeoutError(SENSITIVE),
])
def test_throttle_cache_outage_returns_503_without_running_view(client, caplog, capfd, error):
    with (
        patch.object(AnonRateThrottle.cache, "get", side_effect=error),
        patch.object(ThrottleProbe, "get") as view,
    ):
        response = client.get("/__test__/throttled/")
    view.assert_not_called()
    assert response.json() == {"detail": "Service temporarily unavailable."}
    assert response["Retry-After"] == "5"
    assert_safe_failure(response, caplog, capfd, "core.exceptions", type(error).__name__)


def test_throttle_cache_recovers_without_disabling_throttling(client):
    with patch.object(AnonRateThrottle.cache, "get", side_effect=RedisConnectionError(SENSITIVE)):
        assert client.get("/__test__/throttled/").status_code == 503
    assert client.get("/__test__/throttled/").status_code == 200
    with patch.object(AnonRateThrottle.cache, "get", return_value=[time.time()] * 100):
        assert client.get("/__test__/throttled/").status_code == 429


def test_exception_handler_preserves_validation_errors_and_unexpected_bugs(client):
    assert client.get("/__test__/validation/").status_code == 400
    assert exception_handler(ValueError(SENSITIVE), {}) is None


def test_dependency_failure_marks_atomic_requests_for_rollback():
    with patch("rest_framework.views.set_rollback") as rollback:
        assert exception_handler(RedisConnectionError(SENSITIVE), {}).status_code == 503
    rollback.assert_called_once_with()


@pytest.mark.parametrize("allowed_hosts, expected_host", [
    ("shop.example.invalid,api.example.invalid", "shop.example.invalid"),
    (" .example.invalid , localhost ", "example.invalid"),
    ("localhost", "localhost"), ("[::1]", "[::1]"), ("*", "localhost"),
])
def test_container_probe_uses_loopback_and_allowed_host_without_output(monkeypatch, capfd, allowed_hosts, expected_host):
    monkeypatch.setenv("ALLOWED_HOSTS", allowed_hosts)
    with patch("core.healthcheck.HTTPConnection") as connection:
        connection.return_value.getresponse.return_value.status = 200
        assert probe() == 0
    connection.assert_called_once_with("127.0.0.1", 8000, timeout=10)
    connection.return_value.request.assert_called_once_with("GET", "/health/ready/", headers={"Host": expected_host})
    connection.return_value.close.assert_called_once_with()
    captured = capfd.readouterr()
    assert captured.out == captured.err == ""


@pytest.mark.parametrize("status", [301, 400, 503])
def test_container_probe_only_accepts_200(monkeypatch, capfd, status):
    monkeypatch.setenv("ALLOWED_HOSTS", "shop.example.invalid")
    with patch("core.healthcheck.HTTPConnection") as connection:
        connection.return_value.getresponse.return_value.status = status
        assert probe() == 1
    captured = capfd.readouterr()
    assert captured.out == captured.err == ""


@pytest.mark.parametrize("error", [OSError(SENSITIVE), HTTPException(SENSITIVE), ValueError(SENSITIVE)])
def test_container_probe_does_not_print_errors(monkeypatch, capfd, error):
    monkeypatch.setenv("ALLOWED_HOSTS", "shop.example.invalid")
    with patch("core.healthcheck.HTTPConnection") as connection:
        connection.return_value.request.side_effect = error
        assert probe() == 1
    connection.return_value.close.assert_called_once_with()
    captured = capfd.readouterr()
    assert captured.out == captured.err == ""

import logging
from datetime import timedelta

import pytest
from django.conf import settings as django_settings
from django.contrib.auth import get_user_model
from django.test import RequestFactory
from django.utils import timezone
from rest_framework.authtoken.models import Token
from rest_framework.exceptions import AuthenticationFailed
from rest_framework.test import APIClient

from apps.utils.authentication import BearerTokenAuthentication, FlexibleTokenAuthentication
from apps.utils.token_policy import get_auth_token_ttl


@pytest.fixture
def user():
    return get_user_model().objects.create_user(username="testuser", password="Strong-Test-Password!")


@pytest.fixture
def token(user):
    return Token.objects.create(user=user)


@pytest.mark.django_db
@pytest.mark.parametrize("auth_class", [BearerTokenAuthentication, FlexibleTokenAuthentication])
@pytest.mark.parametrize("prefix", ["Token", "Bearer", "token", "bEaReR"])
def test_supported_schemes(auth_class, prefix, user, token):
    request = RequestFactory().get("/", HTTP_AUTHORIZATION=f"{prefix} {token.key}")
    assert auth_class().authenticate(request) == (user, token)
    assert auth_class().authenticate_header(request) == "Token"


@pytest.mark.django_db
def test_raw_compatibility_is_exact(user, token):
    request = RequestFactory().get("/", HTTP_AUTHORIZATION=token.key)
    assert FlexibleTokenAuthentication().authenticate(request) == (user, token)
    assert BearerTokenAuthentication().authenticate(request) is None
    for value in ("short", "x" * 40, "a" * 39, "a" * 41, f" {token.key}"):
        invalid_request = RequestFactory().get("/", HTTP_AUTHORIZATION=value)
        assert FlexibleTokenAuthentication().authenticate(invalid_request) is None


@pytest.mark.django_db
@pytest.mark.parametrize("auth_class", [BearerTokenAuthentication, FlexibleTokenAuthentication])
@pytest.mark.parametrize("header", ["Token", "Bearer", "Token one two", "Bearer invalid", "Token " + "a" * 40])
def test_invalid_credentials_fail_closed(auth_class, header):
    request = RequestFactory().get("/", HTTP_AUTHORIZATION=header)
    with pytest.raises(AuthenticationFailed):
        auth_class().authenticate(request)


@pytest.mark.parametrize("auth_class", [BearerTokenAuthentication, FlexibleTokenAuthentication])
@pytest.mark.parametrize("header", ["Token \u2603", "B\u00e9arer abc", b"Token \xff\xfe", "Token \ud800"])
def test_unicode_is_controlled(auth_class, header):
    request = RequestFactory().get("/")
    request.META["HTTP_AUTHORIZATION"] = header
    with pytest.raises(AuthenticationFailed, match="invalid characters"):
        auth_class().authenticate(request)


@pytest.mark.parametrize("header", ["", "Basic dXNlcjpwYXNz"])
def test_missing_or_other_authentication(header):
    request = RequestFactory().get("/", HTTP_AUTHORIZATION=header)
    assert FlexibleTokenAuthentication().authenticate(request) is None


@pytest.mark.django_db
def test_inactive_users_rejected(user, token):
    user.is_active = False
    user.save()
    request = RequestFactory().get("/", HTTP_AUTHORIZATION=f"Bearer {token.key}")
    with pytest.raises(AuthenticationFailed):
        FlexibleTokenAuthentication().authenticate(request)


@pytest.mark.django_db
def test_credentials_never_logged(token, caplog):
    request = RequestFactory().get("/", HTTP_AUTHORIZATION=f"Bearer {token.key}")
    with caplog.at_level(logging.DEBUG, logger="apps.utils.authentication"):
        FlexibleTokenAuthentication().authenticate(request)
    assert token.key not in caplog.text
    assert "Authorization" not in caplog.text


@pytest.mark.django_db
@pytest.mark.parametrize("prefix", ["Token ", "Bearer ", ""])
def test_real_profile_endpoint_authentication(prefix, user, token):
    response = APIClient().get("/api/profile/", HTTP_AUTHORIZATION=f"{prefix}{token.key}")
    assert response.status_code == 200
    assert response.data["username"] == user.username


@pytest.mark.django_db
def test_real_endpoint_rejects_invalid_unicode():
    response = APIClient().get("/api/profile/", HTTP_AUTHORIZATION="Bearer \u2603")
    assert response.status_code == 401


@pytest.mark.django_db
def test_profile_requires_credentials():
    assert APIClient().get("/api/profile/").status_code == 401


@pytest.mark.django_db
@pytest.mark.parametrize("auth_class,prefix", [
    (BearerTokenAuthentication, "Token "),
    (BearerTokenAuthentication, "Bearer "),
    (FlexibleTokenAuthentication, "Token "),
    (FlexibleTokenAuthentication, "Bearer "),
    (FlexibleTokenAuthentication, ""),
])
@pytest.mark.parametrize("age,expired", [(86399, False), (86400, True), (86401, True)])
def test_token_expiry_boundary_is_shared_and_never_deletes(auth_class, prefix, age, expired, user, token, settings, monkeypatch):
    settings.AUTH_TOKEN_TTL_SECONDS = 86400
    now = timezone.now()
    Token.objects.filter(pk=token.pk).update(created=now - timedelta(seconds=age))
    token.refresh_from_db()
    monkeypatch.setattr("apps.utils.token_policy.timezone.now", lambda: now)
    request = RequestFactory().get("/", HTTP_AUTHORIZATION=f"{prefix}{token.key}")
    if expired:
        with pytest.raises(AuthenticationFailed) as error:
            auth_class().authenticate(request)
        assert str(error.value) == "Invalid token."
    else:
        assert auth_class().authenticate(request) == (user, token)
    assert Token.objects.filter(key=token.key, created=token.created).exists()


@pytest.mark.django_db
@pytest.mark.parametrize("prefix", ["Token ", "Bearer ", ""])
@pytest.mark.parametrize("age,expected", [(30, 200), (61, 401)])
def test_real_endpoint_honors_configured_token_ttl(prefix, age, expected, token, settings):
    settings.AUTH_TOKEN_TTL_SECONDS = 60
    Token.objects.filter(pk=token.pk).update(created=timezone.now() - timedelta(seconds=age))
    response = APIClient().get("/api/profile/", HTTP_AUTHORIZATION=f"{prefix}{token.key}")
    assert response.status_code == expected
    if expected == 401:
        assert response.data == {"detail": "Invalid token."}
    assert Token.objects.filter(key=token.key).exists()


@pytest.mark.django_db
def test_changing_ttl_applies_without_mutating_existing_token(token, settings):
    Token.objects.filter(pk=token.pk).update(created=timezone.now() - timedelta(seconds=120))
    settings.AUTH_TOKEN_TTL_SECONDS = 60
    with pytest.raises(AuthenticationFailed):
        FlexibleTokenAuthentication().authenticate_credentials(token.key)
    settings.AUTH_TOKEN_TTL_SECONDS = 180
    assert FlexibleTokenAuthentication().authenticate_credentials(token.key)[1].key == token.key
    assert Token.objects.filter(key=token.key).exists()


@pytest.mark.django_db
@pytest.mark.parametrize("auth_class", [BearerTokenAuthentication, FlexibleTokenAuthentication])
@pytest.mark.parametrize("invalid", [None, True, False, "86400", "secret-invalid-config", 0, -1, 59, 60.0, float("inf"), 10 ** 100])
def test_invalid_ttl_fails_closed_without_disclosing_configuration(auth_class, invalid, token, settings):
    settings.AUTH_TOKEN_TTL_SECONDS = invalid
    with pytest.raises(AuthenticationFailed) as error:
        auth_class().authenticate_credentials(token.key)
    assert str(error.value) == "Invalid token."
    assert Token.objects.filter(key=token.key).exists()


def test_token_ttl_default_is_24_hours(monkeypatch):
    monkeypatch.delattr(django_settings, "AUTH_TOKEN_TTL_SECONDS", raising=False)
    assert get_auth_token_ttl() == timedelta(hours=24)

import json
import logging
import re
import smtplib
from datetime import datetime, timedelta
from urllib.parse import parse_qs, urlsplit

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.tokens import default_token_generator
from django.core.exceptions import ImproperlyConfigured
from django.core.mail import get_connection
from django.core.cache import cache
from django.utils import timezone
from rest_framework.authtoken.models import Token
from rest_framework.test import APIClient

from apps.person import account_security
from apps.person.models import EmailVerification
from apps.person.tokens import email_verification_token_generator

pytestmark = pytest.mark.django_db
User = get_user_model()
NEW_PASSWORD = "Brand-New-Account-Password!72"


@pytest.fixture(autouse=True)
def security_settings(settings, mailoutbox):
    settings.APP_ENV = "test"
    settings.FRONTEND_URL = "https://store.example.test/account"
    settings.EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
    settings.EMAIL_TIMEOUT = 5
    settings.DEFAULT_FROM_EMAIL = "no-reply@example.test"
    settings.PASSWORD_RESET_TIMEOUT = 600
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def user():
    return User.objects.create_user(
        username="security_user", email="owner@example.test", password="Original-Account-Password!"
    )


@pytest.fixture
def authenticated(user):
    token = Token.objects.create(user=user)
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {token.key}")
    return client


def link_data(mailoutbox):
    link = re.search(r"https?://\S+", mailoutbox[-1].body).group()
    query = parse_qs(urlsplit(link).query)
    return link, {"uid": query["uid"][0], "token": query["token"][0]}


def issue_reset(user, mailoutbox):
    response = APIClient().post("/api/password-reset/", {"email": user.email})
    assert response.status_code == 200
    assert set(response.data) == {"detail"}
    assert len(mailoutbox) >= 1
    return link_data(mailoutbox)[1]


def issue_verification(authenticated, mailoutbox):
    response = authenticated.post("/api/email-verification/")
    assert response.status_code == 200
    assert set(response.data) == {"detail"}
    assert len(mailoutbox) >= 1
    return link_data(mailoutbox)[1]


def test_password_reset_real_mail_changes_password_revokes_tokens_and_is_single_use(user, mailoutbox):
    old_api_token = Token.objects.create(user=user)
    data = issue_reset(user, mailoutbox)
    assert mailoutbox[0].to == [user.email]
    assert mailoutbox[0].from_email == "no-reply@example.test"
    link, _ = link_data(mailoutbox)
    assert link.startswith("https://store.example.test/account/password-reset/confirm/?")
    response = APIClient().post("/api/password-reset/confirm/", {**data, "new_password": NEW_PASSWORD})
    assert response.status_code == 200
    assert set(response.data) == {"detail"}
    user.refresh_from_db()
    assert user.check_password(NEW_PASSWORD)
    assert not Token.objects.filter(user=user).exists()
    assert APIClient().get("/api/profile/", HTTP_AUTHORIZATION=f"Token {old_api_token.key}").status_code == 401
    assert APIClient().post("/api/password-reset/confirm/", {**data, "new_password": NEW_PASSWORD}).status_code == 400
    login = APIClient().post("/api/login/", {"username": user.username, "password": NEW_PASSWORD})
    assert login.status_code == 200
    assert login.data["token"] != old_api_token.key


def test_request_response_does_not_enumerate_accounts_or_expose_tokens(user, mailoutbox):
    active = APIClient().post("/api/password-reset/", {"email": user.email})
    token = link_data(mailoutbox)[1]["token"]
    unknown = APIClient().post("/api/password-reset/", {"email": "missing@example.test"})
    user.is_active = False
    user.save()
    inactive = APIClient().post("/api/password-reset/", {"email": user.email})
    assert active.status_code == unknown.status_code == inactive.status_code == 200
    assert active.data == unknown.data == inactive.data
    assert token.encode() not in active.content
    assert len(mailoutbox) == 1


@pytest.mark.parametrize("condition", ["duplicate", "unusable", "blank", "invalid"])
def test_ineligible_accounts_receive_no_reset_mail(user, condition, mailoutbox):
    email = user.email
    if condition == "duplicate":
        User.objects.create_user(username="legacy_duplicate", email=user.email.upper(), password="Legacy-Password!")
    elif condition == "unusable":
        user.set_unusable_password()
        user.save()
    else:
        user.email = "" if condition == "blank" else "not-an-email"
        user.save()
    response = APIClient().post("/api/password-reset/", {"email": email})
    assert response.status_code == 200
    assert not mailoutbox


@pytest.mark.parametrize("password", ["12345678", "password", "short", "security_user"])
def test_reset_validates_password_without_consuming_valid_token(user, mailoutbox, password):
    old_token = Token.objects.create(user=user)
    data = issue_reset(user, mailoutbox)
    response = APIClient().post("/api/password-reset/confirm/", {**data, "new_password": password})
    assert response.status_code == 400
    assert "new_password" in response.data
    user.refresh_from_db()
    assert user.check_password("Original-Account-Password!")
    assert Token.objects.filter(key=old_token.key).exists()
    assert default_token_generator.check_token(user, data["token"])


@pytest.mark.parametrize("change", ["password", "email", "last_login", "inactive", "duplicate"])
def test_reset_invalidated_by_account_changes(user, mailoutbox, change):
    data = issue_reset(user, mailoutbox)
    if change == "password":
        user.set_password("Changed-Elsewhere-Password!")
    elif change == "email":
        user.email = "different@example.test"
    elif change == "last_login":
        user.last_login = timezone.now()
    elif change == "inactive":
        user.is_active = False
    else:
        User.objects.create_user(username="later_duplicate", email=user.email, password="Other-Password!")
    user.save()
    response = APIClient().post("/api/password-reset/confirm/", {**data, "new_password": NEW_PASSWORD})
    assert response.status_code == 400
    assert response.data == {"detail": account_security.INVALID_LINK}


def test_verification_mail_confirm_profile_and_replay(user, authenticated, mailoutbox):
    assert authenticated.get("/api/profile/").data["email_verified"] is False
    data = issue_verification(authenticated, mailoutbox)
    record = EmailVerification.objects.get(user=user)
    assert not record.is_verified
    assert link_data(mailoutbox)[0].startswith("https://store.example.test/account/email-verification/confirm/?")
    response = APIClient().post("/api/email-verification/confirm/", data)
    assert response.status_code == 200
    assert set(response.data) == {"detail"}
    record.refresh_from_db()
    assert record.is_verified
    assert authenticated.get("/api/profile/").data["email_verified"] is True
    assert APIClient().post("/api/email-verification/confirm/", data).status_code == 400
    repeated = authenticated.post("/api/email-verification/")
    assert repeated.status_code == 200
    assert repeated.data == {"detail": account_security.GENERIC_EMAIL_RESPONSE}
    assert len(mailoutbox) == 1


def test_email_change_invalidates_snapshot_and_old_verification_link(user, authenticated, mailoutbox):
    data = issue_verification(authenticated, mailoutbox)
    assert APIClient().post("/api/email-verification/confirm/", data).status_code == 200
    User.objects.filter(pk=user.pk).update(email="new-owner@example.test")
    assert authenticated.get("/api/profile/").data["email_verified"] is False
    assert not EmailVerification.objects.get(user=user).is_verified
    assert APIClient().post("/api/email-verification/confirm/", data).status_code == 400
    fresh = issue_verification(authenticated, mailoutbox)
    assert mailoutbox[-1].to == ["new-owner@example.test"]
    assert APIClient().post("/api/email-verification/confirm/", fresh).status_code == 200
    assert authenticated.get("/api/profile/").data["email_verified"] is True


@pytest.mark.parametrize("purpose", ["reset", "verify"])
def test_tokens_expire(user, authenticated, mailoutbox, monkeypatch, settings, purpose):
    now = datetime(2026, 1, 1, 12, 0)
    generator = default_token_generator if purpose == "reset" else email_verification_token_generator
    monkeypatch.setattr(generator, "_now", lambda: now)
    data = issue_reset(user, mailoutbox) if purpose == "reset" else issue_verification(authenticated, mailoutbox)
    monkeypatch.setattr(generator, "_now", lambda: now + timedelta(seconds=settings.PASSWORD_RESET_TIMEOUT + 1))
    route = "password-reset" if purpose == "reset" else "email-verification"
    if purpose == "reset":
        data["new_password"] = NEW_PASSWORD
    assert APIClient().post(f"/api/{route}/confirm/", data).status_code == 400


def test_token_purposes_are_not_interchangeable(user, authenticated, mailoutbox):
    reset = issue_reset(user, mailoutbox)
    verify = issue_verification(authenticated, mailoutbox)
    assert APIClient().post("/api/email-verification/confirm/", reset).status_code == 400
    assert APIClient().post("/api/password-reset/confirm/", {**verify, "new_password": NEW_PASSWORD}).status_code == 400
    assert APIClient().post("/api/email-verification/confirm/", verify).status_code == 200
    assert APIClient().post("/api/password-reset/confirm/", {**reset, "new_password": NEW_PASSWORD}).status_code == 200


def test_verification_token_invalidated_by_password_change(user, authenticated, mailoutbox):
    data = issue_verification(authenticated, mailoutbox)
    user.set_password("Changed-Elsewhere-Password!")
    user.save()
    assert APIClient().post("/api/email-verification/confirm/", data).status_code == 400


def test_pending_verification_binds_current_email(user, authenticated, mailoutbox):
    data = issue_verification(authenticated, mailoutbox)
    User.objects.filter(pk=user.pk).update(email="changed@example.test")
    assert APIClient().post("/api/email-verification/confirm/", data).status_code == 400
    assert not EmailVerification.objects.get(user=user).is_verified


def test_duplicate_introduced_after_verification_request_rejects_confirmation(user, authenticated, mailoutbox):
    data = issue_verification(authenticated, mailoutbox)
    User.objects.create_user(username="later_duplicate", email=user.email.upper())
    assert APIClient().post("/api/email-verification/confirm/", data).status_code == 400
    assert not EmailVerification.objects.get(user=user).is_verified


def test_verification_request_requires_authentication():
    assert APIClient().post("/api/email-verification/").status_code == 401


def test_ambiguous_email_cannot_be_verified(user, authenticated, mailoutbox):
    User.objects.create_user(username="duplicate_email", email=user.email)
    response = authenticated.post("/api/email-verification/")
    assert response.status_code == 200
    assert response.data == {"detail": account_security.GENERIC_EMAIL_RESPONSE}
    assert not mailoutbox
    assert not EmailVerification.objects.filter(user=user).exists()


@pytest.mark.parametrize("uid,token", [("invalid", "invalid"), ("OTk5OTk5OTk5", "bad"), ("☃", "bad"), ("MQ", "a-☃")])
@pytest.mark.parametrize("route", ["password-reset", "email-verification"])
def test_invalid_links_are_controlled_and_generic(uid, token, route):
    data = {"uid": uid, "token": token, "new_password": NEW_PASSWORD}
    response = APIClient().post(f"/api/{route}/confirm/", data, format="json")
    assert response.status_code == 400
    assert response.data == {"detail": account_security.INVALID_LINK}


@pytest.mark.parametrize("route", ["password-reset", "email-verification"])
@pytest.mark.parametrize("field", ["uid", "token"])
def test_surrogate_json_is_rejected_without_server_error(route, field):
    data = {"uid": "MQ", "token": "a-bad", "new_password": NEW_PASSWORD, field: "\ud800"}
    response = APIClient().post(
        f"/api/{route}/confirm/", json.dumps(data, ensure_ascii=True), content_type="application/json"
    )
    assert response.status_code == 400


@pytest.mark.parametrize("route,field", [("password-reset", "email"), ("login", "username"), ("login-token", "username")])
def test_surrogate_account_identifiers_do_not_break_throttling(route, field, mailoutbox):
    data = {field: "\ud800", "password": "password"}
    response = APIClient().post(
        f"/api/{route}/", json.dumps(data, ensure_ascii=True), content_type="application/json"
    )
    assert response.status_code == 400
    assert not mailoutbox


def test_frontend_link_does_not_use_request_host(user, mailoutbox, settings):
    settings.ALLOWED_HOSTS = ["*"]
    response = APIClient().post("/api/password-reset/", {"email": user.email}, HTTP_HOST="attacker.example")
    assert response.status_code == 200
    assert "attacker.example" not in mailoutbox[0].body
    assert "https://store.example.test/account/" in mailoutbox[0].body


@pytest.mark.parametrize("environment,frontend", [
    ("production", ""), ("production", "http://store.example.test"), ("staging", ""),
    ("test", "javascript:alert(1)"), ("test", "//attacker.example"),
    ("test", "https://user:password@store.example.test"),
    ("test", "https://store.example.test/?redirect=https://attacker.example"),
    ("test", "https://store.example.test/#fragment"),
    ("test", "https://store.example.test/?"), ("test", "https://store.example.test/#"),
    ("test", "https://store.example.test/\r\nheader"),
    ("test", "https://store.example.test:99999"),
])
def test_invalid_frontend_configuration_sends_nothing(user, mailoutbox, settings, environment, frontend):
    settings.APP_ENV = environment
    settings.FRONTEND_URL = frontend
    response = APIClient().post("/api/password-reset/", {"email": user.email})
    assert response.status_code == 200
    assert response.data == {"detail": account_security.GENERIC_EMAIL_RESPONSE}
    assert not mailoutbox


def test_production_frontend_requires_explicit_https(user, settings):
    settings.APP_ENV = "production"
    settings.FRONTEND_URL = "https://shop.example.test/app"
    assert account_security.frontend_link("reset", user, "token").startswith("https://shop.example.test/app/password-reset/")
    settings.FRONTEND_URL = ""
    with pytest.raises(ImproperlyConfigured):
        account_security.frontend_link("reset", user, "token")


def test_production_does_not_treat_locmem_as_real_delivery(user, mailoutbox, settings):
    settings.APP_ENV = "production"
    settings.FRONTEND_URL = "https://shop.example.test"
    response = APIClient().post("/api/password-reset/", {"email": user.email})
    assert response.status_code == 200
    assert response.data == {"detail": account_security.GENERIC_EMAIL_RESPONSE}
    assert not mailoutbox


def test_development_frontend_default(user, mailoutbox, settings):
    settings.APP_ENV = "development"
    settings.FRONTEND_URL = ""
    issue_reset(user, mailoutbox)
    assert link_data(mailoutbox)[0].startswith("http://localhost:3000/password-reset/confirm/")


def test_smtp_failure_does_not_leak_or_return_500(user, mailoutbox, monkeypatch, caplog):
    secret_token = default_token_generator.make_token(user)
    def fail_send(*args, **kwargs):
        raise smtplib.SMTPException(f"recipient={user.email} token={secret_token}")
    monkeypatch.setattr(account_security, "send_mail", fail_send)
    monkeypatch.setattr(logging.getLogger("apps"), "propagate", True)
    with caplog.at_level(logging.WARNING, logger="apps.person.account_security"):
        response = APIClient().post("/api/password-reset/", {"email": user.email})
    assert response.status_code == 200
    assert response.data == {"detail": account_security.GENERIC_EMAIL_RESPONSE}
    assert not mailoutbox
    assert "SMTPException" in caplog.text
    assert user.email not in caplog.text
    assert secret_token not in caplog.text


def test_verification_delivery_error_remains_generic_and_unverified(user, authenticated, mailoutbox, monkeypatch):
    def fail_send(*args, **kwargs):
        raise smtplib.SMTPException("delivery failed")
    monkeypatch.setattr(account_security, "send_mail", fail_send)
    response = authenticated.post("/api/email-verification/")
    assert response.status_code == 200
    assert response.data == {"detail": account_security.GENERIC_EMAIL_RESPONSE}
    assert not mailoutbox
    assert not EmailVerification.objects.get(user=user).is_verified


@pytest.mark.parametrize("configured,expected", [(2, 2), (100, 5), (None, 5)])
def test_mail_timeout_is_bounded_with_real_locmem_delivery(user, mailoutbox, settings, monkeypatch, configured, expected):
    settings.EMAIL_TIMEOUT = configured
    seen = []
    def connection(**kwargs):
        seen.append(kwargs["timeout"])
        return get_connection(**kwargs)
    monkeypatch.setattr(account_security, "get_connection", connection)
    issue_reset(user, mailoutbox)
    assert seen == [expected]
    assert len(mailoutbox) == 1


@pytest.mark.parametrize("backend", ["django.core.mail.backends.dummy.EmailBackend", "django.core.mail.backends.console.EmailBackend"])
def test_non_delivery_backends_are_not_treated_as_email_delivery(user, settings, mailoutbox, backend):
    settings.EMAIL_BACKEND = backend
    response = APIClient().post("/api/password-reset/", {"email": user.email})
    assert response.status_code == 200
    assert not mailoutbox


def test_password_reset_account_throttle_across_ips():
    client = APIClient()
    for index in range(3):
        assert client.post("/api/password-reset/", {"email": "unknown@example.test"}, REMOTE_ADDR=f"192.0.2.{index}").status_code == 200
    assert client.post("/api/password-reset/", {"email": "UNKNOWN@EXAMPLE.TEST"}, REMOTE_ADDR="192.0.2.99").status_code == 429


def test_password_reset_ip_throttle():
    client = APIClient()
    for index in range(5):
        assert client.post("/api/password-reset/", {"email": f"unknown{index}@example.test"}).status_code == 200
    assert client.post("/api/password-reset/", {"email": "another@example.test"}).status_code == 429


def test_verification_throttle_tracks_authenticated_account(authenticated):
    for index in range(5):
        assert authenticated.post("/api/email-verification/", REMOTE_ADDR=f"192.0.2.{index}").status_code == 200
    assert authenticated.post("/api/email-verification/", REMOTE_ADDR="192.0.2.99").status_code == 429


@pytest.mark.parametrize("route", ["password-reset", "email-verification"])
def test_confirmation_throttle(route):
    client = APIClient()
    data = {"uid": "invalid", "token": "invalid", "new_password": NEW_PASSWORD}
    for _ in range(10):
        assert client.post(f"/api/{route}/confirm/", data).status_code == 400
    assert client.post(f"/api/{route}/confirm/", data).status_code == 429

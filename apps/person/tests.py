from datetime import timedelta

import pytest
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import connection
from django.db.models.deletion import ProtectedError
from django.utils import timezone
from rest_framework import serializers
from rest_framework.authtoken.models import Token
from rest_framework.exceptions import AuthenticationFailed
from rest_framework.test import APIClient

from apps.geo.models import City, Country, Province
from apps.person.models import Person
from apps.person.serializers import UserRegistrationSerializer
from apps.person.services import AuthService

User = get_user_model()
pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def isolated_throttles():
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def city():
    country = Country.objects.create(name="Test country")
    province = Province.objects.create(name="Test province", country=country)
    return City.objects.create(name="Test city", province=province)


@pytest.fixture
def registration(city):
    return {
        "username": "new_customer",
        "email": "customer@example.invalid",
        "password": "Strong-Customer-Password!42",
        "persona": {"name": "Ana", "last_name": "Test", "dni": "TEST-123", "city": city.pk},
    }


@pytest.fixture
def user(city):
    user = User.objects.create_user(username="customer", password="Strong-Customer-Password!42")
    Person.objects.create(user=user, city=city, name="Ana", last_name="Test", dni="TEST-456")
    return user


@pytest.mark.parametrize("route", ["login", "login-token"])
def test_login_routes_share_contract(route, user):
    response = APIClient().post(
        f"/api/{route}/", {"username": user.username, "password": "Strong-Customer-Password!42"}, format="json"
    )
    assert response.status_code == 200
    assert response.data["username"] == user.username
    assert response.data["token"] == Token.objects.get(user=user).key


def test_login_aliases_share_ip_limit_and_ignore_spoofed_forwarding():
    client = APIClient()
    for index in range(10):
        route = "login" if index % 2 else "login-token"
        response = client.post(
            f"/api/{route}/", {"username": f"unknown_{index}", "password": "wrong"}, format="json",
            HTTP_X_FORWARDED_FOR=f"192.0.2.{index}",
        )
        assert response.status_code == 401
    response = client.post("/api/login/", {"username": "another", "password": "wrong"}, format="json")
    assert response.status_code == 429
    assert "Retry-After" in response


def test_login_account_limit_across_ips_and_aliases():
    client = APIClient()
    for index in range(10):
        route = "login" if index % 2 else "login-token"
        response = client.post(
            f"/api/{route}/", {"username": "Unknown_Account", "password": "wrong"},
            format="json", REMOTE_ADDR=f"192.0.2.{index}",
        )
        assert response.status_code == 401
    response = client.post(
        "/api/login-token/", {"username": "unknown_account", "password": "wrong"},
        format="json", REMOTE_ADDR="192.0.2.99",
    )
    assert response.status_code == 429


def test_account_throttle_key_does_not_contain_username():
    from rest_framework.test import APIRequestFactory

    from apps.person.views import LoginView
    from apps.utils.throttling import LoginAccountThrottle

    raw_request = APIRequestFactory().post("/", {"username": "private_account"}, format="json")
    request = LoginView().initialize_request(raw_request)
    assert "private_account" not in LoginAccountThrottle().get_cache_key(request, None)


def test_inactive_login_is_generic(user):
    user.is_active = False
    user.save()
    response = APIClient().post(
        "/api/login/", {"username": user.username, "password": "Strong-Customer-Password!42"}
    )
    assert response.status_code == 401
    assert not Token.objects.filter(user=user).exists()


def test_registration_creates_complete_account_and_can_login(registration):
    client = APIClient()
    response = client.post("/api/register/", registration, format="json")
    assert response.status_code == 201
    user = User.objects.get(username=registration["username"])
    assert user.check_password(registration["password"])
    assert user.person.city_id == registration["persona"]["city"]
    assert list(user.groups.values_list("name", flat=True)) == ["Visitante"]
    assert not user.is_staff and not user.is_superuser
    profile = client.get("/api/profile/", HTTP_AUTHORIZATION=f"Bearer {response.data['token']}")
    assert profile.status_code == 200
    assert profile.data["persona"]["dni"] == registration["persona"]["dni"]


@pytest.mark.parametrize("password", ["12345678", "password", "short", "new_customer"])
def test_registration_applies_django_password_validators(registration, password):
    registration["password"] = password
    response = APIClient().post("/api/register/", registration, format="json")
    assert response.status_code == 400
    assert "password" in response.data
    assert not User.objects.filter(username=registration["username"]).exists()


@pytest.mark.parametrize("username", ["invalid user!", "x" * 151])
def test_registration_username_validation(registration, username):
    registration["username"] = username
    response = APIClient().post("/api/register/", registration, format="json")
    assert response.status_code == 400
    assert "username" in response.data


@pytest.mark.parametrize("email", ["customer@example.invalid", "CUSTOMER@EXAMPLE.INVALID", " customer@example.invalid "])
@pytest.mark.parametrize("active", [True, False])
def test_registration_rejects_existing_email(registration, email, active):
    existing = User.objects.create_user(
        username="existing_owner", email="Customer@Example.Invalid", password="Original-Password!", is_active=active
    )
    registration["email"] = email
    response = APIClient().post("/api/register/", registration, format="json")
    assert response.status_code == 400
    assert "email" in response.data
    assert not User.objects.filter(username=registration["username"]).exists()
    existing.refresh_from_db()
    assert existing.check_password("Original-Password!")
    assert existing.is_active == active


def test_registration_normalizes_email(registration):
    registration["email"] = " Customer@Example.Invalid "
    response = APIClient().post("/api/register/", registration, format="json")
    assert response.status_code == 201
    assert User.objects.get(username=registration["username"]).email == "customer@example.invalid"


def test_registration_rechecks_email_after_validation(registration):
    first = UserRegistrationSerializer(data=registration)
    second = UserRegistrationSerializer(data={**registration, "username": "other_customer"})
    assert first.is_valid(), first.errors
    assert second.is_valid(), second.errors
    first.save()
    with pytest.raises(serializers.ValidationError) as error:
        second.save()
    assert "email" in error.value.detail
    assert User.objects.filter(email__iexact=registration["email"]).count() == 1
    assert not User.objects.filter(username="other_customer").exists()
    assert Person.objects.filter(dni=registration["persona"]["dni"]).count() == 1
    assert Token.objects.count() == 1


def test_registration_throttle():
    client = APIClient()
    for _ in range(5):
        assert client.post("/api/register/", {}, format="json").status_code == 400
    assert client.post("/api/register/", {}, format="json").status_code == 429


def test_registration_integrity_race_rolls_back_without_breaking_connection(registration):
    serializer = UserRegistrationSerializer(data=registration)
    assert serializer.is_valid(), serializer.errors
    # Reproduce a competing registration after validation, without mocking persistence.
    User.objects.create_user(username=registration["username"], password="Other-Password!")
    with pytest.raises(serializers.ValidationError):
        serializer.save()
    assert User.objects.filter(username=registration["username"]).count() == 1
    assert not Person.objects.filter(dni=registration["persona"]["dni"]).exists()
    assert not Token.objects.exists()


def test_logout_revokes_token_and_next_login_issues_new_key(user):
    token = Token.objects.create(user=user)
    old_key = token.key
    client = APIClient()
    response = client.post("/api/logout/", HTTP_AUTHORIZATION=f"Token {old_key}")
    assert response.status_code == 204
    assert not Token.objects.filter(user=user).exists()
    assert client.get("/api/profile/", HTTP_AUTHORIZATION=f"Bearer {old_key}").status_code == 401
    login = client.post(
        "/api/login/", {"username": user.username, "password": "Strong-Customer-Password!42"}
    )
    assert login.status_code == 200
    assert login.data["token"] != old_key


def test_logout_requires_authentication():
    assert APIClient().post("/api/logout/").status_code == 401


def test_profile_is_only_current_user(user, city):
    other = User.objects.create_user(username="other_customer")
    Person.objects.create(user=other, city=city, name="Other", last_name="Test", dni="PRIVATE")
    token = Token.objects.create(user=user)
    response = APIClient().get(
        f"/api/profile/?user_id={other.pk}", HTTP_AUTHORIZATION=f"Bearer {token.key}"
    )
    assert response.status_code == 200
    assert response.data["username"] == user.username
    assert response.data["persona"]["dni"] == user.person.dni


def test_person_city_is_protected(user):
    with pytest.raises(ProtectedError):
        user.person.city.delete()
    assert Person.objects.filter(user=user).exists()


@pytest.mark.parametrize("route", ["login", "login-token", "register"])
def test_public_auth_routes_ignore_stale_credentials(route):
    response = APIClient().post(
        f"/api/{route}/", {}, format="json", HTTP_AUTHORIZATION="Bearer expired"
    )
    assert response.status_code == 400


@pytest.mark.parametrize("route", ["login", "login-token"])
def test_login_rejects_non_mapping_payload_without_server_error(route):
    assert APIClient().post(f"/api/{route}/", [], format="json").status_code == 400


@pytest.mark.parametrize("route", ["login", "login-token"])
@pytest.mark.parametrize("expired", [False, True])
def test_login_rotates_only_expired_token(route, expired, user, settings):
    settings.AUTH_TOKEN_TTL_SECONDS = 86400
    token = Token.objects.create(user=user)
    old_key = token.key
    old_created = timezone.now() - timedelta(seconds=86401 if expired else 60)
    Token.objects.filter(pk=old_key).update(created=old_created)
    response = APIClient().post(
        f"/api/{route}/", {"username": user.username, "password": "Strong-Customer-Password!42"}
    )
    assert response.status_code == 200
    current = Token.objects.get(user=user)
    assert response.data["token"] == current.key
    assert Token.objects.filter(user=user).count() == 1
    if expired:
        assert current.key != old_key
        assert current.created > old_created
        assert not Token.objects.filter(pk=old_key).exists()
        assert APIClient().get("/api/profile/", HTTP_AUTHORIZATION=f"Bearer {old_key}").status_code == 401
    else:
        assert current.key == old_key
        assert current.created == old_created
    assert APIClient().get("/api/profile/", HTTP_AUTHORIZATION=f"Bearer {current.key}").status_code == 200


@pytest.mark.parametrize("ttl,rotated", [(60, True), (180, False)])
def test_login_rotation_respects_configured_ttl(user, settings, ttl, rotated):
    settings.AUTH_TOKEN_TTL_SECONDS = ttl
    token = Token.objects.create(user=user)
    Token.objects.filter(pk=token.pk).update(created=timezone.now() - timedelta(seconds=120))
    _, current = AuthService.authenticate_user(user.username, "Strong-Customer-Password!42")
    assert (current.key != token.key) is rotated


@pytest.mark.parametrize("invalid", [None, "bad-config", 0, True])
@pytest.mark.parametrize("existing", [False, True])
def test_login_invalid_ttl_does_not_create_or_rotate_tokens(user, settings, invalid, existing):
    settings.AUTH_TOKEN_TTL_SECONDS = invalid
    token = Token.objects.create(user=user) if existing else None
    if token is not None:
        Token.objects.filter(pk=token.pk).update(created=timezone.now() - timedelta(days=2))
    with pytest.raises(AuthenticationFailed) as error:
        AuthService.authenticate_user(user.username, "Strong-Customer-Password!42")
    assert str(error.value) == "Invalid token."
    assert list(Token.objects.filter(user=user).values_list("key", flat=True)) == ([token.key] if token else [])


@pytest.mark.django_db(transaction=True)
def test_login_rotation_runs_after_user_lock_and_inside_atomic_block(user, settings):
    settings.AUTH_TOKEN_TTL_SECONDS = 86400
    token = Token.objects.create(user=user)
    Token.objects.filter(pk=token.pk).update(created=timezone.now() - timedelta(days=2))
    queries = []

    def observe(execute, sql, params, many, context):
        queries.append((sql, context["connection"].in_atomic_block))
        return execute(sql, params, many, context)

    with connection.execute_wrapper(observe):
        _, current = AuthService.authenticate_user(user.username, "Strong-Customer-Password!42")
    assert current.key != token.key
    user_table = connection.ops.quote_name(User._meta.db_table)
    token_table = connection.ops.quote_name(Token._meta.db_table)
    user_reads = [
        index for index, (sql, _) in enumerate(queries)
        if sql.startswith("SELECT") and f"FROM {user_table}" in sql
    ]
    deletion = next(index for index, (sql, _) in enumerate(queries) if sql.startswith(f"DELETE FROM {token_table}"))
    insertion = next(index for index, (sql, _) in enumerate(queries) if sql.startswith(f"INSERT INTO {token_table}"))
    assert not queries[user_reads[0]][1]
    assert queries[user_reads[-1]][1]
    assert user_reads[-1] < deletion < insertion
    assert queries[deletion][1] and queries[insertion][1]
    if connection.features.has_select_for_update:
        assert "FOR UPDATE" in queries[user_reads[-1]][0]

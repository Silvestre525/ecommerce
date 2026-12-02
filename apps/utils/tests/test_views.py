import pytest
from django.contrib.auth import get_user_model
from django.core.cache import cache
from rest_framework.authtoken.models import Token
from rest_framework.test import APIClient


pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def isolated_throttles():
    cache.clear()
    yield
    cache.clear()


def test_system_info_is_public_and_has_no_credentials():
    response = APIClient().get("/api/debug/system-info/", HTTP_AUTHORIZATION="Bearer stale")
    assert response.status_code == 200
    assert response.data == {
        "system": "Ecommerce API", "status": "active", "authentication_supported": ["Token", "Bearer"]
    }
    assert "password" not in response.content.decode().lower()
    assert "test_users" not in response.data


@pytest.mark.parametrize("debug, expected", [(False, 404), (True, 200)])
def test_debug_endpoint_is_debug_gated(settings, debug, expected):
    settings.DEBUG = debug
    user = get_user_model().objects.create_user(username="debug_user")
    token = Token.objects.create(user=user)
    response = APIClient().get("/api/debug/auth/", HTTP_AUTHORIZATION=f"Bearer {token.key}")
    assert response.status_code == expected
    assert token.key.encode() not in response.content
    if debug:
        assert response.data["user"]["username"] == user.username
        assert "person" not in response.data


def test_debug_endpoint_requires_authentication(settings):
    settings.DEBUG = True
    assert APIClient().get("/api/debug/auth/").status_code == 401

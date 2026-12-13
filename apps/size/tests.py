"""Títulos de talles sin normalizar; el contrato común está en apps.color.tests."""

import pytest
from django.contrib.auth.models import Group
from django.core.cache import cache
from django.urls import reverse
from rest_framework.test import APIClient

from .models import Size

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def isolated_api():
    cache.clear()
    yield
    cache.clear()


@pytest.mark.parametrize("title", ["38", "038", "37.50", "037.50", "38,5", " xs ", "m"])
def test_size_title_is_returned_verbatim(django_user_model, title):
    Size.objects.all().delete()
    size = Size.objects.create(title=title)
    user = django_user_model.objects.create_user(username="size-admin")
    group, _ = Group.objects.get_or_create(name="Administrador")
    user.groups.add(group)
    client = APIClient()
    client.force_authenticate(user)

    response = client.get(reverse("size-list"))

    assert response.status_code == 200
    assert response.data["results"] == [{"id": size.pk, "title": title}]
    assert isinstance(response.data["results"][0]["title"], str)
    size.refresh_from_db()
    assert size.title == title

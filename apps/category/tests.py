import pytest
from django.urls import reverse
from rest_framework.test import APIClient

from .models import Category

pytestmark = pytest.mark.django_db


def test_active_manager_and_public_pagination():
    active = Category.objects.create(name="Visible")
    inactive = Category.objects.create(name="Oculta", is_active=False)
    assert list(Category.objects.active()) == [active]
    response = APIClient().get(reverse("category_public_list"), {"page_size": 1})
    assert response.status_code == 200
    assert response.data["count"] == 1
    assert response.data["categories"] == response.data["results"]
    assert response.data["results"][0]["id"] == active.pk
    assert inactive.pk not in [row["id"] for row in response.data["results"]]

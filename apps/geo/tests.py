import pytest
from django.contrib.auth.models import Group
from django.db.models.deletion import ProtectedError
from rest_framework.test import APIRequestFactory, force_authenticate

from .models import City, Country, Province
from .services import GeoService
from .views import CityViewSet, CountryViewSet, ProvinceViewSet

pytestmark = pytest.mark.django_db


@pytest.fixture
def locations():
    country = Country.objects.create(name="Prueba")
    province = Province.objects.create(name="Prueba", country=country)
    city = City.objects.create(name="Prueba", province=province)
    return country, province, city


def test_geo_references_protected(locations):
    country, province, _ = locations
    for location in [country, province]:
        with pytest.raises(ProtectedError):
            location.delete()


def test_protected_geo_delete_returns_409(locations, django_user_model):
    country, _, _ = locations
    user = django_user_model.objects.create_user(username="geo-admin")
    group, _ = Group.objects.get_or_create(name="Administrador")
    user.groups.add(group)
    request = APIRequestFactory().delete("/")
    force_authenticate(request, user)
    response = CountryViewSet.as_view({"delete": "destroy"})(request, pk=country.pk)
    assert response.status_code == 409


@pytest.mark.parametrize("service", [GeoService.get_provinces_by_country, GeoService.get_cities_by_province, GeoService.get_cities_by_country])
@pytest.mark.parametrize("identifier", [None, "bad", "1.5", "-1", "0"])
def test_geo_lookup_rejects_invalid_ids(service, identifier):
    with pytest.raises(ValueError):
        service(identifier)


def test_city_action_paginated(locations):
    _, province, _ = locations
    for index in range(3):
        City.objects.create(name=f"Ciudad {index}", province=province)
    request = APIRequestFactory().get("/", {"province_id": province.pk, "page_size": 2})
    response = CityViewSet.as_view({"get": "by_province"})(request)
    assert response.status_code == 200
    assert response.data["count"] == 4
    assert len(response.data["cities"]) == 2
    assert response.data["next"]


@pytest.mark.parametrize("viewset", [CountryViewSet, ProvinceViewSet])
def test_geo_counts_have_no_n_plus_one(locations, viewset, django_user_model, django_assert_max_num_queries):
    country, _, _ = locations
    for index in range(5):
        Province.objects.create(name=f"Provincia {index}", country=country)
    user = django_user_model.objects.create_user(username="geo-reader")
    group, _ = Group.objects.get_or_create(name="Visitante")
    user.groups.add(group)
    request = APIRequestFactory().get("/")
    force_authenticate(request, user)
    # Role checks + count + aggregate/list, not one COUNT per returned location.
    with django_assert_max_num_queries(5):
        response = viewset.as_view({"get": "list"})(request)
    assert response.status_code == 200

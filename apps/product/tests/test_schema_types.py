from unittest.mock import patch

import pytest
from django.urls import include, path
from drf_spectacular.drainage import GENERATOR_STATS
from drf_spectacular.generators import SchemaGenerator
from drf_spectacular.validation import validate_schema
from rest_framework.routers import DefaultRouter

from apps.geo.views import CityViewSet, CountryViewSet, ProvinceViewSet

pytestmark = pytest.mark.django_db


def test_catalog_and_geo_schema_have_correct_types_without_warnings():
    router = DefaultRouter()
    router.register("countries", CountryViewSet, basename="schema-country")
    router.register("provinces", ProvinceViewSet, basename="schema-province")
    router.register("cities", CityViewSet, basename="schema-city")
    patterns = [
        path("products/", include("apps.product.urls")),
        path("geo/", include(router.urls)),
    ]
    with patch.object(GENERATOR_STATS, "emit", wraps=GENERATOR_STATS.emit) as emit:
        schema = SchemaGenerator(patterns=patterns).get_schema(request=None, public=True)
        validate_schema(schema)
    emit.assert_not_called()
    expected_types = {
        "ProductList": {"total_categories": "integer", "is_available": "boolean", "is_low_stock": "boolean"},
        "ProductDetail": {"is_available": "boolean", "is_low_stock": "boolean", "stock_status": "string"},
        "ProductPublic": {"stock_available": "boolean"},
        "Country": {"provinces_count": "integer"},
        "Province": {"cities_count": "integer"},
        "City": {"full_location": "string"},
    }
    for component, fields in expected_types.items():
        properties = schema["components"]["schemas"][component]["properties"]
        for name, expected in fields.items():
            assert properties[name]["type"] == expected, (component, name, properties[name])

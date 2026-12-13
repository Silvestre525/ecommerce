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
        path("colors/", include("apps.color.urls")),
        path("sizes/", include("apps.size.urls")),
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

    detail = schema["components"]["schemas"]["ProductDetail"]
    for field in ["category_ids", "supplier_ids"]:
        properties = detail["properties"][field]
        assert properties["type"] == "array"
        assert properties["items"]["type"] == "integer"
        assert properties["readOnly"] is True
    public = schema["components"]["schemas"]["ProductPublic"]["properties"]
    assert not {"category_ids", "supplier_ids"}.intersection(public)

    for route in ["/colors/", "/sizes/"]:
        assert set(schema["paths"][route]) == {"get"}
        operation = schema["paths"][route]["get"]
        assert {"page", "page_size", "search"}.issubset(
            {parameter["name"] for parameter in operation["parameters"]}
        )
        assert {"200", "401", "403"}.issubset(operation["responses"])
        response = operation["responses"]["200"]["content"]["application/json"]["schema"]
        pagination = schema["components"]["schemas"][response["$ref"].split("/")[-1]]
        assert set(pagination["properties"]) == {"count", "next", "previous", "results"}
        item = pagination["properties"]["results"]["items"]
        reference = schema["components"]["schemas"][item["$ref"].split("/")[-1]]
        assert set(reference["properties"]) == {"id", "title"}
        assert reference["properties"]["id"]["type"] == "integer"
        assert reference["properties"]["title"]["type"] == "string"

from django.urls import include, path
from drf_spectacular.generators import SchemaGenerator
from drf_spectacular.validation import validate_schema

from apps.person.urls import urlpatterns


def test_auth_schema_documents_logout_and_profile_without_database():
    schema = SchemaGenerator(patterns=[path("api/", include(urlpatterns))]).get_schema(public=True)
    validate_schema(schema)
    logout = schema["paths"]["/api/logout/"]["post"]
    assert "requestBody" not in logout
    assert "content" not in logout["responses"]["204"]
    profile = schema["paths"]["/api/profile/"]["get"]["responses"]["200"]
    assert profile["content"]["application/json"]["schema"] == {"$ref": "#/components/schemas/UserProfile"}
    fields = schema["components"]["schemas"]["UserProfile"]["properties"]
    assert set(fields) == {"username", "email", "email_verified", "persona", "groups"}
    assert fields["groups"]["type"] == "array"
    assert fields["persona"]["nullable"] is True
    for route in ("password-reset/", "password-reset/confirm/", "email-verification/", "email-verification/confirm/"):
        operation = schema["paths"][f"/api/{route}"]["post"]
        assert "200" in operation["responses"]
    assert "requestBody" not in schema["paths"]["/api/email-verification/"]["post"]

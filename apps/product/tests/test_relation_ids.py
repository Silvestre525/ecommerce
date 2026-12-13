import pytest
from django.contrib.auth.models import Group
from django.core.cache import cache
from django.urls import resolve, reverse
from rest_framework.test import APIClient

from apps.category.models import Category
from apps.color.models import Color
from apps.geo.models import City, Country, Province
from apps.product.models import Product
from apps.product.serializers import ProductDetailSerializer
from apps.size.models import Size
from apps.suppliers.models import Suppliers

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def isolated_cache():
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def clients(django_user_model):
    result = {"anonymous": APIClient()}
    for role, group_name in [
        ("admin", "Administrador"), ("visitor", "Visitante"), ("no-group", None),
    ]:
        user = django_user_model.objects.create_user(username=f"relations-{role}")
        if group_name:
            group, _ = Group.objects.get_or_create(name=group_name)
            user.groups.add(group)
        result[role] = APIClient()
        result[role].force_authenticate(user)
    return result


@pytest.fixture
def related_product():
    country = Country.objects.create(name="País de relaciones")
    province = Province.objects.create(name="Provincia", country=country)
    city = City.objects.create(name="Ciudad", province=province)
    product = Product.objects.create(
        name="Variante con relaciones", stock=5, price="12.50",
        color=Color.objects.create(title="Negro"), size=Size.objects.create(title="40"),
    )
    # Duplicate display names must not collapse distinct relationships into one ID.
    product.categories.set([
        Category.objects.create(name="Ropa"),
        Category.objects.create(name="Ropa", is_active=False),
    ])
    product.suppliers.set([
        Suppliers.objects.create(
            company_name="Proveedor", contact_person=f"Contacto {index}",
            contact_email=f"contacto-{index}@example.invalid", adress="Dirección",
            city=city,
        )
        for index in range(2)
    ])
    return product


@pytest.mark.parametrize("role", ["admin", "visitor"])
def test_private_detail_adds_real_ids_without_changing_legacy_fields(clients, related_product, role):
    response = clients[role].get(reverse("product-detail", args=[related_product.pk]))

    assert response.status_code == 200
    data = response.data
    assert set(data["category_ids"]) == set(related_product.categories.values_list("pk", flat=True))
    assert set(data["supplier_ids"]) == set(related_product.suppliers.values_list("pk", flat=True))
    assert len(data["category_ids"]) == len(data["supplier_ids"]) == 2
    assert all(type(pk) is int for pk in data["category_ids"] + data["supplier_ids"])
    assert set(zip(data["categories"], data["category_ids"])) == {
        (str(category), category.pk) for category in related_product.categories.all()
    }
    assert set(zip(data["suppliers"], data["supplier_ids"])) == {
        (str(supplier), supplier.pk) for supplier in related_product.suppliers.all()
    }
    assert not {"contact_email", "contact_person", "adress"}.intersection(data)


def test_empty_relationships_are_empty_arrays(clients, related_product):
    related_product.categories.clear()
    related_product.suppliers.clear()

    response = clients["admin"].get(reverse("product-detail", args=[related_product.pk]))

    assert response.status_code == 200
    for field in ["categories", "category_ids", "suppliers", "supplier_ids"]:
        assert response.data[field] == []


@pytest.mark.parametrize("role,expected", [("anonymous", 401), ("no-group", 403)])
def test_private_detail_keeps_authentication_and_role_requirements(clients, related_product, role, expected):
    assert clients[role].get(reverse("product-detail", args=[related_product.pk])).status_code == expected


def test_visitor_still_cannot_read_inactive_products_or_supplier_contacts(clients, related_product):
    related_product.deactivate()
    detail_url = reverse("product-detail", args=[related_product.pk])

    assert clients["visitor"].get(detail_url).status_code == 404
    assert clients["admin"].get(detail_url).status_code == 200
    supplier = related_product.suppliers.first()
    assert clients["visitor"].get(f"/api/suppliers/{supplier.pk}/").status_code == 403


def test_public_catalog_and_detail_do_not_expose_private_relation_ids(clients, related_product):
    client = clients["anonymous"]
    detail = client.get(reverse("product-public-detail", args=[related_product.pk]))
    catalog = client.get(reverse("product-public-catalog"))

    assert detail.status_code == catalog.status_code == 200
    assert catalog.data["count"] == 1
    for data in [detail.data, catalog.data["results"][0]]:
        assert not {"category_ids", "supplier_ids", "suppliers", "contact_email"}.intersection(data)


def test_admin_can_round_trip_relation_ids_through_existing_update_contract(clients, related_product):
    client = clients["admin"]
    url = reverse("product-detail", args=[related_product.pk])
    original = client.get(url).data
    assert len(original["category_ids"]) == len(original["supplier_ids"]) == 2
    payload = {
        "categories": original["category_ids"][:1],
        "suppliers": original["supplier_ids"][-1:],
    }

    response = client.patch(url, payload, format="json")

    assert response.status_code == 200
    assert response.data["category_ids"] == payload["categories"]
    assert response.data["supplier_ids"] == payload["suppliers"]
    related_product.refresh_from_db()
    assert related_product.stock == 5
    assert list(related_product.categories.values_list("pk", flat=True)) == payload["categories"]
    assert list(related_product.suppliers.values_list("pk", flat=True)) == payload["suppliers"]
    renamed = client.patch(url, {"name": "Variante editada"}, format="json")
    assert renamed.status_code == 200
    assert renamed.data["category_ids"] == payload["categories"]
    assert renamed.data["supplier_ids"] == payload["suppliers"]


def test_existing_patch_can_clear_relationships(clients, related_product):
    response = clients["admin"].patch(
        reverse("product-detail", args=[related_product.pk]),
        {"categories": [], "suppliers": []}, format="json",
    )

    assert response.status_code == 200
    assert response.data["category_ids"] == response.data["supplier_ids"] == []


def test_detail_serializer_reuses_prefetched_relationships(related_product, django_assert_num_queries):
    product = Product.objects.with_details().get(pk=related_product.pk)

    with django_assert_num_queries(0):
        data = ProductDetailSerializer(product).data

    assert len(data["category_ids"]) == len(data["supplier_ids"]) == 2


@pytest.mark.parametrize("resource", ["color", "size"])
def test_reference_routes_are_registered_in_project_urlconf(resource, clients):
    url = f"/api/{resource}/"
    assert resolve(url).url_name == f"{resource}-list"
    assert clients["admin"].get(url).status_code == 200
    assert clients["visitor"].get(url).status_code == 403
    assert clients["anonymous"].get(url).status_code == 401

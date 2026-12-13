"""Contrato común de colores/talles y uso de sus IDs en productos."""

from urllib.parse import parse_qs, urlsplit

import pytest
from django.contrib.auth.models import Group
from django.core.cache import cache
from django.urls import Resolver404, resolve, reverse
from rest_framework.authtoken.models import Token
from rest_framework.test import APIClient

from apps.color.models import Color
from apps.product.models import Product
from apps.size.models import Size

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def isolated_api():
    cache.clear()
    yield
    cache.clear()


@pytest.fixture(params=[(Color, "color-list"), (Size, "size-list")], ids=["color", "size"])
def reference(request):
    model, route_name = request.param
    model.objects.all().delete()
    return model, reverse(route_name)


@pytest.fixture
def admin_client(django_user_model):
    user = django_user_model.objects.create_user(username="variant-admin")
    group, _ = Group.objects.get_or_create(name="Administrador")
    user.groups.add(group)
    client = APIClient()
    client.force_authenticate(user)
    return client


@pytest.mark.parametrize(
    "role,expected_status",
    [
        ("anonymous", 401),
        ("no-group", 403),
        ("visitor", 403),
        ("staff", 403),
        ("superuser", 403),
        ("staff-superuser", 403),
        ("admin", 200),
        ("admin-visitor", 200),
    ],
)
def test_permissions(reference, django_user_model, role, expected_status):
    _, url = reference
    client = APIClient()
    if role != "anonymous":
        user = django_user_model.objects.create_user(
            username=f"reference-{role}",
            is_staff=role in {"staff", "staff-superuser"},
            is_superuser=role in {"superuser", "staff-superuser"},
        )
        groups = []
        if role in {"admin", "admin-visitor"}:
            groups.append("Administrador")
        if role in {"visitor", "admin-visitor"}:
            groups.append("Visitante")
        for name in groups:
            group, _ = Group.objects.get_or_create(name=name)
            user.groups.add(group)
        token = Token.objects.create(user=user)
        client.credentials(HTTP_AUTHORIZATION=f"Token {token.key}")

    response = client.get(url)

    assert response.status_code == expected_status
    if expected_status == 401:
        assert response["WWW-Authenticate"].startswith("Token")


def test_empty_list(reference, admin_client):
    _, url = reference

    response = admin_client.get(url)

    assert response.status_code == 200
    assert response.json() == {
        "count": 0, "next": None, "previous": None, "results": [],
    }


def test_exact_fields(reference, admin_client):
    model, url = reference
    item = model.objects.create(title="Referencia")

    response = admin_client.get(url)

    assert response.status_code == 200
    assert set(response.data) == {"count", "next", "previous", "results"}
    assert response.data["results"] == [{"id": item.pk, "title": item.title}]


@pytest.mark.parametrize(
    "search,expected_titles",
    [("aZuL", ["AZUL", "Azul marino"]), ("no-existe", []), ("", ["AZUL", "Azul marino", "Rojo"])],
)
def test_search_is_case_insensitive(reference, admin_client, search, expected_titles):
    model, url = reference
    for title in ["Rojo", "Azul marino", "AZUL"]:
        model.objects.create(title=title)

    response = admin_client.get(url, {"search": search})

    assert response.status_code == 200
    assert response.data["count"] == len(expected_titles)
    assert [item["title"] for item in response.data["results"]] == expected_titles


def test_fixed_order_and_title_ties_across_pages(reference, admin_client):
    model, url = reference
    zulu = model.objects.create(title="Zulu")
    # IDs explícitos para que insertar en otro orden no oculte el desempate.
    base_id = zulu.pk + 10
    second = model.objects.create(id=base_id + 1, title="Mismo")
    alpha = model.objects.create(title="Alfa")
    first = model.objects.create(id=base_id, title="Mismo")
    expected_ids = [alpha.pk, first.pk, second.pk, zulu.pk]

    response = admin_client.get(url, {"page_size": 2, "ordering": "-title,-id"})

    assert response.status_code == 200
    assert [item["id"] for item in response.data["results"]] == expected_ids[:2]
    second_page = admin_client.get(response.data["next"])
    assert second_page.status_code == 200
    assert [item["id"] for item in second_page.data["results"]] == expected_ids[2:]
    repeated = admin_client.get(url, {"page_size": 2, "ordering": "-title,-id"})
    assert repeated.data == response.data


def test_default_pagination_and_navigation(reference, admin_client):
    model, url = reference
    for index in range(45):
        model.objects.create(title=f"Referencia {index:03d}")
    expected_ids = list(model.objects.order_by("title", "id").values_list("id", flat=True))

    first = admin_client.get(url)

    assert first.status_code == 200
    assert first.data["count"] == 45
    assert first.data["previous"] is None
    assert [item["id"] for item in first.data["results"]] == expected_ids[:20]
    assert parse_qs(urlsplit(first.data["next"]).query)["page"] == ["2"]

    second = admin_client.get(first.data["next"])
    assert second.status_code == 200
    assert second.data["count"] == 45
    assert second.data["previous"] is not None
    assert [item["id"] for item in second.data["results"]] == expected_ids[20:40]
    previous = admin_client.get(second.data["previous"])
    assert previous.data == first.data

    last = admin_client.get(second.data["next"])
    assert last.status_code == 200
    assert last.data["count"] == 45
    assert [item["id"] for item in last.data["results"]] == expected_ids[40:]
    assert last.data["next"] is None
    assert last.data["previous"] is not None


@pytest.mark.parametrize("page_size,expected_size", [(1, 1), (7, 7), (100, 100), (101, 100), (999, 100)])
def test_custom_page_size_and_maximum(reference, admin_client, page_size, expected_size):
    model, url = reference
    for index in range(105):
        model.objects.create(title=f"Referencia {index:03d}")
    expected_ids = list(model.objects.order_by("title", "id").values_list("id", flat=True))

    first = admin_client.get(url, {"page_size": page_size})

    assert first.status_code == 200
    assert first.data["count"] == 105
    assert len(first.data["results"]) == expected_size
    assert [item["id"] for item in first.data["results"]] == expected_ids[:expected_size]
    assert first.data["previous"] is None
    assert parse_qs(urlsplit(first.data["next"]).query)["page_size"] == [str(page_size)]
    second = admin_client.get(first.data["next"])
    assert second.status_code == 200
    assert [item["id"] for item in second.data["results"]] == expected_ids[expected_size:expected_size * 2]
    assert second.data["previous"] is not None


@pytest.mark.parametrize("page", ["0", "-1", "abc", "1.5", "999"])
def test_invalid_or_missing_page_returns_404(reference, admin_client, page):
    model, url = reference
    model.objects.create(title="Referencia")

    response = admin_client.get(url, {"page": page})

    assert response.status_code == 404
    assert "detail" in response.data


@pytest.mark.parametrize("page_size", ["0", "-1", "abc", "1.5", ""])
def test_invalid_page_size_uses_standard_default(reference, admin_client, page_size):
    model, url = reference
    for index in range(21):
        model.objects.create(title=f"Referencia {index:03d}")

    response = admin_client.get(url, {"page_size": page_size})

    assert response.status_code == 200
    assert response.data["count"] == 21
    assert len(response.data["results"]) == 20
    assert response.data["next"] is not None


@pytest.mark.parametrize("method", ["post", "put", "patch", "delete"])
def test_write_methods_not_allowed_and_do_not_write(reference, admin_client, method):
    model, url = reference
    item = model.objects.create(title="Original")
    before = list(model.objects.order_by("id").values())

    response = getattr(admin_client, method)(
        url, {"id": item.pk, "title": "Modificado"}, format="json"
    )

    assert response.status_code == 405
    assert list(model.objects.order_by("id").values()) == before


@pytest.mark.parametrize("method", ["get", "post", "put", "patch", "delete"])
def test_no_detail_route(reference, admin_client, method):
    model, url = reference
    item = model.objects.create(title="Original")
    detail_url = f"{url}{item.pk}/"
    before = list(model.objects.order_by("id").values())

    with pytest.raises(Resolver404):
        resolve(detail_url)
    response = getattr(admin_client, method)(detail_url)

    assert response.status_code == 404
    assert list(model.objects.order_by("id").values()) == before


def test_listed_ids_can_create_a_product_variant(admin_client):
    color = Color.objects.create(title="Color integración")
    size = Size.objects.create(title="037.50")
    colors = admin_client.get(reverse("color-list"), {"search": color.title})
    sizes = admin_client.get(reverse("size-list"), {"search": size.title})
    assert colors.status_code == sizes.status_code == 200
    color_data = next(item for item in colors.data["results"] if item["id"] == color.pk)
    size_data = next(item for item in sizes.data["results"] if item["id"] == size.pk)

    response = admin_client.post(
        reverse("product-list"),
        {
            "name": "Variante desde referencias",
            "stock": 0,
            "price": "10.00",
            "color": color_data["id"],
            "size": size_data["id"],
        },
        format="json",
    )

    assert response.status_code == 201, response.data
    product = Product.objects.get(pk=response.data["id"])
    assert product.color_id == color.pk
    assert product.size_id == size.pk
    assert response.data["color"] == color_data
    assert response.data["size"] == size_data
    detail = admin_client.get(reverse("product-detail", kwargs={"pk": product.pk}))
    assert detail.status_code == 200
    assert detail.data["color"] == color_data
    assert detail.data["size"] == size_data

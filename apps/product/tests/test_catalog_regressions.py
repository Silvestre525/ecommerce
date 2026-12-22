from decimal import Decimal
from io import BytesIO
from unittest.mock import patch

import pytest
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import IntegrityError, transaction

from django.urls import reverse
from PIL import Image
from rest_framework.exceptions import ValidationError as APIValidationError
from rest_framework.test import APIClient

from apps.category.models import Category
from apps.color.models import Color
from apps.product.fields import SafeProductImageField
from apps.product.models import Product
from apps.product.serializers import (
    ProductCreateUpdateSerializer, ProductDetailSerializer, ProductListSerializer,
    ProductPublicSerializer, StockAdjustmentSerializer,
)
from apps.product.services import ProductService
from apps.size.models import Size

pytestmark = pytest.mark.django_db


@pytest.fixture
def product():
    return Product.objects.create(
        name="Producto de prueba", stock=10, price="12.50",
        color=Color.objects.create(title="Prueba"), size=Size.objects.create(title="Prueba"),
    )


@pytest.fixture
def admin_client(django_user_model):
    from django.contrib.auth.models import Group

    user = django_user_model.objects.create_user(username="catalog-admin")
    group, _ = Group.objects.get_or_create(name="Administrador")
    user.groups.add(group)
    client = APIClient()
    client.force_authenticate(user)
    return client


def image_upload(fmt="PNG", size=(8, 8), name="image.png"):
    stream = BytesIO()
    Image.new("RGB", size).save(stream, format=fmt)
    return SimpleUploadedFile(name, stream.getvalue(), content_type="image/png")


@pytest.mark.parametrize("serializer_class", [ProductListSerializer, ProductDetailSerializer, ProductPublicSerializer])
def test_read_serializers_include_price_and_consistent_availability(product, serializer_class):
    product.deactivate()
    data = serializer_class(product).data
    assert Decimal(data["price"]) == product.price
    assert not data.get("is_available", data.get("stock_available", False))
    assert not product.is_available


@pytest.mark.parametrize("price,active,valid", [("0", True, False), ("-1", False, False), ("0", False, True), ("1.25", True, True)])
def test_price_write_contract(price, active, valid):
    serializer = ProductCreateUpdateSerializer(data={"name": "Precio", "stock": 0, "price": price, "is_active": active})
    assert serializer.is_valid() is valid, serializer.errors


def test_price_partial_update_and_activation(product):
    invalid = ProductCreateUpdateSerializer(product, data={"price": "0"}, partial=True)
    assert not invalid.is_valid()
    serializer = ProductCreateUpdateSerializer(product, data={"is_active": False, "price": "0"}, partial=True)
    assert serializer.is_valid(), serializer.errors
    inactive = serializer.save()
    invalid = ProductCreateUpdateSerializer(inactive, data={"is_active": True}, partial=True)
    assert not invalid.is_valid()
    with pytest.raises(ValidationError):
        inactive.activate()
    inactive.refresh_from_db()
    assert not inactive.is_active


@pytest.mark.parametrize("changes", [{"stock": -1}, {"price": "-1"}, {"price": "0", "is_active": True}])
def test_database_constraints_protect_bulk_writes(product, changes):
    with pytest.raises(IntegrityError), transaction.atomic():
        Product.objects.filter(pk=product.pk).update(**changes)


def test_image_upload_accepts_file_and_rejects_fake_content():
    field = SafeProductImageField()
    assert field.run_validation(image_upload()).name == "image.png"
    with pytest.raises(APIValidationError):
        field.run_validation(SimpleUploadedFile("fake.png", b"not an image", content_type="image/png"))


def test_image_limits_checked_before_decode():
    field = SafeProductImageField()
    oversized = SimpleUploadedFile("big.png", b"x" * (field.max_bytes + 1))
    with patch("apps.product.fields.Image.open") as decode:
        from rest_framework.exceptions import ValidationError as APIValidationError
        with pytest.raises(APIValidationError):
            field.run_validation(oversized)
        decode.assert_not_called()


def test_image_dimensions_and_animation_rejected():
    from rest_framework.exceptions import ValidationError as APIValidationError

    field = SafeProductImageField()
    with pytest.raises(APIValidationError):
        field.run_validation(image_upload(size=(field.max_dimension + 1, 1)))
    stream = BytesIO()
    Image.new("RGB", (8, 8), "red").save(
        stream, format="GIF", save_all=True, append_images=[Image.new("RGB", (8, 8), "blue")],
    )
    with pytest.raises(APIValidationError):
        field.run_validation(SimpleUploadedFile("animated.gif", stream.getvalue()))


def test_multipart_image_and_price_create(admin_client, product):
    response = admin_client.post(reverse("product-list"), {
        "name": "Imagen", "stock": "1", "price": "9.99", "img": image_upload(),
        "color": product.color_id, "size": product.size_id,
    }, format="multipart")
    assert response.status_code == 201, response.data
    assert response.data["price"] == "9.99"
    assert response.data["img"].startswith("http://testserver/")


@pytest.mark.parametrize("quantity", [True, False, 1.0, 1.5, "1.0", "1.5", "bad", None, 0, -1])
def test_stock_adjustment_strict_integer_validation(quantity):
    serializer = StockAdjustmentSerializer(data={"action": "add", "quantity": quantity})
    assert not serializer.is_valid()


@pytest.mark.parametrize("quantity", [True, 1.5, "1", 0, -1])
def test_model_stock_adjustments_validate_input(product, quantity):
    for operation in [product.add_stock, product.reduce_stock]:
        with pytest.raises(ValueError):
            operation(quantity)


def test_generic_stock_edits_rejected_in_validate_and_update(product):
    from rest_framework.exceptions import ValidationError as APIValidationError

    serializer = ProductCreateUpdateSerializer(product, data={"stock": 20}, partial=True)
    assert not serializer.is_valid()
    with pytest.raises(APIValidationError):
        serializer.update(product, {"stock": 20})
    product.refresh_from_db()
    assert product.stock == 10


def test_stale_model_adjustments_preserve_stock_and_other_fields(product):
    stale = Product.objects.get(pk=product.pk)
    Product.objects.filter(pk=product.pk).update(name="Nuevo nombre", price="99.00", is_active=False)
    product.reduce_stock(3)
    assert stale.add_stock(2) == 9
    stale.refresh_from_db()
    assert (stale.name, stale.price, stale.is_active) == ("Nuevo nombre", Decimal("99.00"), False)


def test_generic_update_reloads_locked_row_and_only_changes_requested_fields(product):
    serializer = ProductCreateUpdateSerializer(product, data={"name": "Editado"}, partial=True)
    assert serializer.is_valid(), serializer.errors
    Product.objects.filter(pk=product.pk).update(stock=3, price="99.00", is_active=False)
    updated = serializer.save()
    updated.refresh_from_db()
    assert (updated.name, updated.stock, updated.price, updated.is_active) == ("Editado", 3, Decimal("99.00"), False)


def test_generic_update_revalidates_concurrent_price_change(product):
    serializer = ProductCreateUpdateSerializer(product, data={"is_active": True}, partial=True)
    assert serializer.is_valid()
    Product.objects.filter(pk=product.pk).update(price=0, is_active=False)
    from rest_framework.exceptions import ValidationError as APIValidationError
    with pytest.raises(APIValidationError):
        serializer.save()


def test_empty_m2m_update_preserves_stock_and_clears_relations(product):
    category = Category.objects.create(name="Catálogo")
    product.categories.add(category)
    serializer = ProductCreateUpdateSerializer(product, data={"categories": []}, partial=True)
    assert serializer.is_valid()
    saved = serializer.save()
    assert not saved.categories.exists()
    assert saved.stock == 10


def test_stock_statistics_uses_single_sql_query(product, django_assert_num_queries):
    with django_assert_num_queries(1):
        assert ProductService.get_stock_statistics(Product.objects.all()) == {
            "total_products": 1, "total_stock": 10, "low_stock_products": 0,
        }
    assert ProductService.get_stock_statistics(Product.objects.none())["total_stock"] == 0


def test_public_catalog_paginated_and_private_endpoints_stay_private(product):
    client = APIClient()
    for index in range(22):
        Product.objects.create(name=f"Producto {index:02}", stock=1, price=1, color=product.color, size=product.size)
    inactive = Product.objects.create(name="Oculto", stock=1, price=0, is_active=False, color=product.color, size=product.size)
    empty = Product.objects.create(name="Agotado", stock=0, price=1, color=product.color, size=product.size)
    url = reverse("product-public-catalog")
    response = client.get(url, {"page_size": 5})
    assert response.status_code == 200
    assert response.data["count"] == 23
    assert len(response.data["results"]) == 5
    assert response.data["next"]
    assert response.data["products"] == response.data["results"]
    second = client.get(url, {"page_size": 5, "page": 2})
    assert {p["id"] for p in response.data["results"]}.isdisjoint({p["id"] for p in second.data["results"]})
    detail = client.get(reverse("product-public-detail", args=[product.pk]))
    assert detail.status_code == 200
    assert not {"stock", "suppliers"}.intersection(detail.data)
    for hidden in [inactive, empty]:
        assert client.get(reverse("product-public-detail", args=[hidden.pk])).status_code == 404
    assert client.get(reverse("product-list")).status_code in [401, 403]
    assert client.get(reverse("product-detail", args=[product.pk])).status_code in [401, 403]


def test_public_catalog_query_count_constant(product, django_assert_max_num_queries):
    for index in range(5):
        Product.objects.create(name=f"Item {index}", stock=1, price=1, color=product.color, size=product.size)
    # count + selected products + two prefetched M2Ms (no per-product relation queries).
    with django_assert_max_num_queries(4):
        response = APIClient().get(reverse("product-public-catalog"))
    assert response.status_code == 200


def test_low_stock_invalid_threshold_is_400(admin_client):
    for value in ["bad", "1.5", "0", "-1"]:
        assert admin_client.get(reverse("product-low-stock"), {"threshold": value}).status_code == 400


def test_protected_product_delete_and_total_orders(admin_client, product, django_user_model):
    from apps.geo.models import City, Country, Province
    from apps.order.models import DetailOrder, Order
    from apps.person.models import Person

    country = Country.objects.create(name="Prueba")
    province = Province.objects.create(name="Prueba", country=country)
    city = City.objects.create(name="Prueba", province=province)
    person = Person.objects.create(
        user=django_user_model.objects.create_user(username="catalog-buyer"),
        name="Comprador", last_name="Prueba", dni="12345678", city=city,
    )
    assert product.get_total_orders() == 0
    for _ in range(2):
        DetailOrder.objects.create(
            order=Order.objects.create(person=person), product=product,
            quantity=2, price_at_purchase=product.price,
        )
    assert product.get_total_orders() == 2
    response = admin_client.delete(reverse("product-detail", args=[product.pk]))
    assert response.status_code == 409
    assert Product.objects.filter(pk=product.pk).exists()


def test_public_facets_only_include_sellable_options_and_catalog_combines_filters(product):
    category = Category.objects.create(name="Textil")
    product.categories.add(category)
    Product.objects.create(
        name="Otro producto", stock=5, price=10, color=product.color, size=product.size,
    )
    hidden_color = Color.objects.create(title="Oculto")
    hidden_size = Size.objects.create(title="Oculto")
    for fields in [{"stock": 0}, {"is_active": False}, {"is_active": False, "price": 0}]:
        values = {"stock": 5, "price": 10, **fields}
        Product.objects.create(name="Excluido", color=hidden_color, size=hidden_size, **values)

    client = APIClient()
    facets = client.get("/api/product/public_facets/")
    assert facets.status_code == 200
    assert facets.json() == {
        "colors": [{"id": product.color_id, "title": product.color.title}],
        "sizes": [{"id": product.size_id, "title": product.size.title}],
    }
    catalog = client.get("/api/product/public_catalog/", {
        "color": product.color_id, "size": product.size_id, "categories": category.pk,
        "search": "prueba", "page": 1, "page_size": 1,
    })
    assert catalog.status_code == 200
    assert catalog.json()["count"] == 1
    assert catalog.json()["results"][0]["id"] == product.pk


def test_public_facets_return_empty_arrays_for_an_empty_catalog():
    response = APIClient().get("/api/product/public_facets/")
    assert response.status_code == 200
    assert response.json() == {"colors": [], "sizes": []}

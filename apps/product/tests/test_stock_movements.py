from unittest.mock import patch

import pytest
from django.db import IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.db.models import F, Sum
from django.db.models.deletion import ProtectedError
from django.urls import include, path, reverse
from drf_spectacular.generators import SchemaGenerator
from drf_spectacular.validation import validate_schema
from rest_framework.test import APIClient

from apps.color.models import Color
from apps.geo.models import City, Country, Province
from apps.order.models import Order
from apps.person.models import Person
from apps.product.models import Product, StockMovement
from apps.product.serializers import ProductCreateUpdateSerializer
from apps.product.services import ProductService
from apps.size.models import Size

pytestmark = pytest.mark.django_db


@pytest.fixture
def product():
    return Product.objects.create(
        name="Auditable", stock=10, price="10.00",
        color=Color.objects.create(title="Prueba"), size=Size.objects.create(title="Prueba"),
    )


@pytest.fixture
def actor(django_user_model):
    return django_user_model.objects.create_user(username="stock-actor")


@pytest.fixture
def order(actor):
    country = Country.objects.create(name="Prueba")
    province = Province.objects.create(name="Prueba", country=country)
    city = City.objects.create(name="Prueba", province=province)
    person = Person.objects.create(user=actor, name="Prueba", last_name="Prueba", dni="12345678", city=city)
    return Order.objects.create(person=person)


def test_model_creation_records_initial_once_and_edits_do_not(product):
    movement = product.stock_movements.get()
    assert (movement.quantity_change, movement.stock_after, movement.reason) == (10, 10, "initial")
    assert movement.actor_id is None and movement.order_id is None
    assert movement.created_at
    product.name = "Otro nombre"
    product.save(update_fields=["name", "update_date"])
    product.deactivate()
    serializer = ProductCreateUpdateSerializer(product, data={"name": "Editado"}, partial=True)
    assert serializer.is_valid(), serializer.errors
    serializer.save()
    assert product.stock_movements.count() == 1


@pytest.mark.parametrize("stock", [0, 4])
def test_serializer_creation_records_only_nonzero_initial_stock(product, stock):
    serializer = ProductCreateUpdateSerializer(data={
        "name": "Nuevo auditable", "stock": stock, "price": "12.50",
        "color": product.color_id, "size": product.size_id,
    })
    assert serializer.is_valid(), serializer.errors
    created = serializer.save()
    assert created.stock_movements.count() == (1 if stock else 0)
    if stock:
        movement = created.stock_movements.get()
        assert (movement.reason, movement.quantity_change, movement.stock_after) == ("initial", stock, stock)


def test_initial_audit_failure_rolls_back_product_creation(product):
    with patch.object(StockMovement, "save", side_effect=RuntimeError("audit unavailable")):
        with pytest.raises(RuntimeError, match="audit unavailable"):
            Product.objects.create(
                name="Alta fallida", stock=2, price=1, color=product.color, size=product.size,
            )
    assert not Product.objects.filter(name="Alta fallida").exists()
    assert StockMovement.objects.count() == 1


@pytest.mark.parametrize("method,quantity,delta,after", [("add_stock", 3, 3, 13), ("reduce_stock", 4, -4, 6)])
def test_adjustment_records_exactly_one_movement(product, actor, method, quantity, delta, after):
    result = getattr(product, method)(quantity, actor=actor)
    assert result == after
    movements = list(product.stock_movements.all())
    assert len(movements) == 2
    movement = movements[-1]
    assert (movement.quantity_change, movement.stock_after, movement.reason, movement.actor_id) == (delta, after, "adjustment", actor.pk)
    assert movement.order_id is None
    assert sum(row.quantity_change for row in movements) == product.stock


@pytest.mark.parametrize("action,delta,after", [("add", 2, 12), ("reduce", -2, 8)])
def test_service_forwards_actor_without_duplicate_movement(product, actor, action, delta, after):
    _, previous, current = ProductService.update_stock(product, action, 2, user=actor)
    assert (previous, current) == (10, after)
    assert product.stock_movements.count() == 2
    movement = product.stock_movements.last()
    assert (movement.actor_id, movement.quantity_change, movement.stock_after) == (actor.pk, delta, after)


@pytest.mark.parametrize("method", ["add_stock", "reduce_stock"])
def test_audit_failure_rolls_back_stock_update(product, method):
    with patch.object(StockMovement, "save", side_effect=RuntimeError("audit unavailable")):
        with pytest.raises(RuntimeError, match="audit unavailable"):
            getattr(product, method)(2)
    assert product.stock == 10
    product.refresh_from_db()
    assert product.stock == 10
    assert product.stock_movements.count() == 1


def test_insufficient_stock_and_invalid_reason_leave_no_audit(product):
    with pytest.raises(ValueError, match="suficiente"):
        product.reduce_stock(11)
    for method in [product.add_stock, product.reduce_stock]:
        with pytest.raises(ValueError, match="Motivo"):
            method(1, reason="invalid")
    product.refresh_from_db()
    assert product.stock == 10
    assert product.stock_movements.count() == 1


def test_outer_transaction_rolls_back_nested_adjustments_and_movements(product):
    with pytest.raises(RuntimeError), transaction.atomic():
        product.add_stock(2)
        product.reduce_stock(3)
        assert product.stock_movements.count() == 3
        raise RuntimeError("rollback")
    product.refresh_from_db()
    assert product.stock == 10
    assert product.stock_movements.count() == 1


def test_reasons_and_manual_checkout_movement_contract(product, order, actor):
    product.reduce_stock(2, actor=actor, reason="reservation")
    product.add_stock(2, actor=actor, reason="release")
    with transaction.atomic():
        locked = Product.objects.select_for_update().get(pk=product.pk)
        Product.objects.filter(pk=locked.pk).update(stock=F("stock") - 3)
        reservation = StockMovement.objects.create(
            product=locked, order=order, actor=actor,
            quantity_change=-3, stock_after=locked.stock - 3, reason="reservation",
        )
    with transaction.atomic():
        locked = Product.objects.select_for_update().get(pk=product.pk)
        Product.objects.filter(pk=locked.pk).update(stock=F("stock") + 3)
        release = StockMovement.objects.create(
            product=locked, order=order, actor=actor,
            quantity_change=3, stock_after=locked.stock + 3, reason="release",
        )
    assert product.stock_movements.count() == 5
    assert list(order.stock_movements.all()) == [reservation, release]
    assert set(product.stock_movements.values_list("reason", flat=True)) == {"initial", "reservation", "release"}


@pytest.mark.parametrize("fields", [{"quantity_change": 0}, {"stock_after": -1}, {"reason": "invalid"}])
def test_movement_database_constraints(product, fields):
    data = {"product": product, "quantity_change": 1, "stock_after": 11, "reason": "adjustment", **fields}
    with pytest.raises(IntegrityError), transaction.atomic():
        StockMovement.objects.create(**data)


def test_product_and_order_references_protected(product, order):
    StockMovement.objects.create(product=product, order=order, quantity_change=-1, stock_after=9, reason="reservation")
    for referenced in [product, order]:
        with pytest.raises(ProtectedError):
            referenced.delete()


def test_actor_deletion_preserves_movement(product, actor):
    product.add_stock(1, actor=actor)
    movement = product.stock_movements.last()
    actor.delete()
    movement.refresh_from_db()
    assert movement.actor_id is None
    assert movement.quantity_change == 1


def test_historical_models_do_not_execute_runtime_audit_hook(product):
    state = MigrationExecutor(connection).loader.project_state()
    HistoricalProduct = state.apps.get_model("product", "Product")
    historical = HistoricalProduct.objects.create(
        name="Migración histórica", stock=5, price=1, color_id=product.color_id, size_id=product.size_id,
    )
    assert not StockMovement.objects.filter(product_id=historical.pk).exists()


def test_bulk_creation_does_not_claim_complete_history(product):
    legacy = Product(name="Carga masiva", stock=7, price=1, color=product.color, size=product.size)
    Product.objects.bulk_create([legacy])
    assert not legacy.stock_movements.exists()
    legacy.add_stock(2)
    movement = legacy.stock_movements.get()
    assert (movement.quantity_change, movement.stock_after, movement.reason) == (2, 9, "adjustment")
    assert legacy.stock_movements.aggregate(total=Sum("quantity_change"))["total"] != legacy.stock


def test_stock_api_records_authenticated_actor(product, actor):
    from django.contrib.auth.models import Group

    group, _ = Group.objects.get_or_create(name="Administrador")
    actor.groups.add(group)
    client = APIClient()
    client.force_authenticate(actor)
    response = client.patch(reverse("product-update-stock", args=[product.pk]), {"action": "add", "quantity": 2}, format="json")
    assert response.status_code == 200, response.data
    assert product.stock_movements.count() == 2
    movement = product.stock_movements.last()
    assert (movement.actor_id, movement.quantity_change, movement.stock_after) == (actor.pk, 2, 12)


def test_update_stock_schema_uses_serializer_and_validates():
    schema = SchemaGenerator(patterns=[path("products/", include("apps.product.urls"))]).get_schema(request=None, public=True)
    validate_schema(schema)
    operation = next(value["patch"] for url, value in schema["paths"].items() if url.endswith("/update_stock/"))
    reference = operation["requestBody"]["content"]["application/json"]["schema"]["$ref"]
    request_schema = schema["components"]["schemas"][reference.rsplit("/", 1)[-1]]
    # COMPONENT_SPLIT_PATCH intentionally omits required, but keeps both input fields.
    assert set(request_schema["properties"]) == {"action", "quantity"}
    assert request_schema["properties"]["quantity"]["type"] == "integer"
    assert request_schema["properties"]["quantity"]["minimum"] == 1

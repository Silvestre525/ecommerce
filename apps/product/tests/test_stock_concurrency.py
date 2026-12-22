"""Run in mandatory PostgreSQL CI; SQLite cannot establish row-lock correctness."""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.db import close_old_connections, connection, transaction
from django.db.models import F, Sum
from rest_framework.test import APIClient

from apps.color.models import Color
from apps.product.models import Product, StockMovement
from apps.product.serializers import ProductCreateUpdateSerializer
from apps.size.models import Size

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture
def product():
    if connection.vendor != "postgresql":
        pytest.skip("PostgreSQL required: select_for_update concurrency contract")
    return Product.objects.create(
        name="Concurrente", stock=10, price=10,
        color=Color.objects.create(title="Prueba"), size=Size.objects.create(title="Prueba"),
    )


def race(product_id, operations):
    barrier = Barrier(len(operations))

    def run(operation):
        close_old_connections()
        try:
            instance = Product.objects.get(pk=product_id)
            barrier.wait(timeout=10)
            return operation(instance)
        finally:
            close_old_connections()

    with ThreadPoolExecutor(max_workers=len(operations)) as executor:
        futures = [executor.submit(run, operation) for operation in operations]
        return [future.result(timeout=20) for future in futures]


def test_concurrent_additions_do_not_lose_units(product):
    race(product.pk, [lambda p: p.add_stock(2), lambda p: p.add_stock(3)])
    product.refresh_from_db()
    assert product.stock == 15
    assert product.stock_movements.count() == 3
    assert product.stock_movements.aggregate(total=Sum("quantity_change"))["total"] == 15
    assert product.stock_movements.last().stock_after == 15


def test_concurrent_reductions_never_oversell(product):
    def reduce(instance):
        try:
            instance.reduce_stock(7)
            return "ok"
        except ValueError:
            return "insufficient"

    assert sorted(race(product.pk, [reduce, reduce])) == ["insufficient", "ok"]
    product.refresh_from_db()
    assert product.stock == 3
    assert product.stock_movements.count() == 2
    assert product.stock_movements.last().quantity_change == -7
    assert product.stock_movements.last().stock_after == 3


def test_generic_edit_racing_checkout_does_not_restore_stock(product):
    def checkout(instance):
        with transaction.atomic():
            locked = Product.objects.select_for_update().get(pk=instance.pk)
            assert locked.stock >= 3
            Product.objects.filter(pk=locked.pk).update(stock=F("stock") - 3)
            StockMovement.objects.create(
                product=locked, quantity_change=-3, stock_after=locked.stock - 3,
                reason="reservation",
            )

    def edit(instance):
        serializer = ProductCreateUpdateSerializer(instance, data={"name": "Editado"}, partial=True)
        assert serializer.is_valid(), serializer.errors
        serializer.save()

    race(product.pk, [checkout, edit, lambda p: p.add_stock(2)])
    product.refresh_from_db()
    assert product.stock == 9
    assert product.name == "Editado"
    assert product.stock_movements.count() == 3
    assert product.stock_movements.aggregate(total=Sum("quantity_change"))["total"] == 9
    assert product.stock_movements.last().stock_after == 9


@pytest.mark.parametrize(("action", "payload"), [
    ("update_stock", {"action": "add", "quantity": 2}),
    ("toggle_status", {}),
])
def test_concurrent_product_mutation_replays_once(product, action, payload):
    admin = get_user_model().objects.create_user(username="mutation-admin")
    admin.groups.add(Group.objects.get_or_create(name="Administrador")[0])
    initial_active = product.is_active

    def mutate(instance, body=payload, key="same-key"):
        client = APIClient()
        client.force_authenticate(admin)
        return client.patch(
            f"/api/product/{instance.pk}/{action}/", body, format="json",
            HTTP_IDEMPOTENCY_KEY=key,
        )

    first, second = race(product.pk, [mutate, mutate])
    assert first.status_code == second.status_code == 200
    assert first.json() == second.json()
    assert sorted([first["Idempotency-Replayed"], second["Idempotency-Replayed"]]) == [
        "false", "true",
    ]
    product.refresh_from_db()
    if action == "update_stock":
        assert product.stock == 12
        assert product.stock_movements.count() == 2
        assert mutate(product, {"action": "add", "quantity": 3}).status_code == 409
    else:
        assert product.is_active is not initial_active

    assert mutate(product, key="invalid key").status_code == 400
    assert mutate(product, key="new-operation").status_code == 200
    assert mutate(product).json() == first.json()

"""Checkout contracts exercised against isolated test databases, never demo data."""

from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser, Group
from django.core.cache import cache
from django.db import IntegrityError, connection, transaction
from django.db.models.deletion import ProtectedError
from django.test import TransactionTestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.test import APIClient

from apps.color.models import Color
from apps.geo.models import City, Country, Province
from apps.person.models import Person
from apps.product.models import Product, StockMovement
from apps.size.models import Size

from .models import DetailOrder, NotificationOutbox, Order, OrderEvent, Payment
from .services import OrderConflict, OrderService
from .tasks import (
    deliver_confirmation,
    deliver_order_confirmation,
    expire_pending_orders,
    process_order_outbox,
    send_mails_confirm,
)


def make_checkout_data():
    """Explicit FKs also make these fixtures safe after TransactionTestCase flushes."""
    country = Country.objects.create(name="Argentina test")
    province = Province.objects.create(name="Buenos Aires test", country=country)
    city = City.objects.create(name="La Plata test", province=province)
    visitor, _ = Group.objects.get_or_create(name="Visitante")
    administrator, _ = Group.objects.get_or_create(name="Administrador")
    users = {}
    for username, group in (("buyer", visitor), ("other", visitor), ("admin", administrator)):
        user = get_user_model().objects.create_user(
            username=f"order_{username}", email=f"{username}@example.invalid", password="test-only-password",
        )
        user.groups.add(group)
        Person.objects.create(user=user, name=username.title(), last_name="Test", dni=username, city=city)
        users[username] = user
    color = Color.objects.create(title="Azul test")
    size = Size.objects.create(title="M test")
    product = Product.objects.create(
        name="Producto original", stock=20, price=Decimal("12.35"), color=color, size=size,
    )
    client = APIClient()
    client.force_authenticate(users["buyer"])
    return SimpleNamespace(
        **users, person=users["buyer"].person, product=product, color=color, size=size, client=client,
        address={
            "recipient": "Buyer Test", "line1": "Calle 123", "city": "La Plata",
            "province": "Buenos Aires", "postal_code": "1900", "country": "AR",
        },
    )


@pytest.fixture
def checkout(db, settings):
    settings.ORDER_RESERVATION_MINUTES = 30
    settings.EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
    cache.clear()
    yield make_checkout_data()
    cache.clear()


def new_product(data, **overrides):
    return Product.objects.create(**{
        "name": "Otro producto", "stock": 20, "price": Decimal("0.10"),
        "color": data.color, "size": data.size, **overrides,
    })


def create_order(data, *, key="checkout-1", user=None, items=None, **kwargs):
    return OrderService.create_order(
        user=user or data.buyer, idempotency_key=key,
        items=items if items is not None else [{"product": data.product.pk, "quantity": 2}], **kwargs,
    )[0]


def post_checkout(data, *, payload=None, key="checkout-1"):
    headers = {} if key is None else {"HTTP_IDEMPOTENCY_KEY": key}
    return data.client.post(
        reverse("order_list_create"),
        payload if payload is not None else {"items": [{"product": data.product.pk, "quantity": 2}]},
        format="json", **headers,
    )


def order_url(order, action="detail"):
    return reverse(f"order_{action}", kwargs={"pk": order.pk})


def response_rows(response):
    return response.data["results"] if isinstance(response.data, dict) else response.data


def assert_no_checkout(data):
    assert not Order.objects.exists()
    assert not DetailOrder.objects.exists()
    assert not OrderEvent.objects.exists()
    assert not NotificationOutbox.objects.exists()
    assert not StockMovement.objects.filter(reason__in=["reservation", "release"]).exists()
    data.product.refresh_from_db()
    assert data.product.stock == 20


def pay(data, order, reference="manual:test-1"):
    return OrderService.record_manual_payment(
        order.pk, actor=data.admin, reference=reference, amount=order.total, currency="ARS",
    )


def test_http_checkout_aggregates_duplicates_and_reserves_server_total(checkout):
    second = new_product(checkout)
    before = timezone.now()
    response = post_checkout(checkout, payload={
        "items": [
            {"product": checkout.product.pk, "quantity": 2},
            {"product": second.pk, "quantity": 3},
            {"product": checkout.product.pk, "quantity": 1},
        ], "shipping_address": {**checkout.address, "country": "ar"},
    })
    assert response.status_code == 201, response.data
    order = Order.objects.get()
    assert response["Idempotency-Replayed"] == "false"
    assert response["Location"] == order_url(order)
    assert response.data["total"] == "37.35"
    assert order.total == Decimal("37.35")
    assert order.currency == "ARS"
    assert order.status == "PENDING"
    assert order.person == checkout.person
    assert order.created_by == checkout.buyer
    assert not order.legacy_incomplete
    assert before + timedelta(minutes=30) <= order.expires_at <= timezone.now() + timedelta(minutes=30)
    assert order.inventory_released_at is None
    assert order.shipping_address == checkout.address
    assert order.customer_snapshot == {
        "name": "Buyer", "last_name": "Test", "dni": "buyer", "email": checkout.buyer.email,
    }
    assert order.details.count() == 2
    line = order.details.get(product=checkout.product)
    assert line.quantity == 3
    assert line.price_at_purchase == Decimal("12.35")
    assert line.subtotal == Decimal("37.05")
    assert line.product_name_at_purchase == "Producto original"
    assert line.product_snapshot == {
        "id": checkout.product.pk, "name": "Producto original",
        "color_id": checkout.color.pk, "size_id": checkout.size.pk,
    }
    checkout.product.refresh_from_db()
    second.refresh_from_db()
    assert (checkout.product.stock, second.stock) == (17, 17)
    event = order.events.get()
    assert (event.from_status, event.to_status, event.actor_id) == ("", "PENDING", checkout.buyer.pk)
    assert order.confirmation.recipient == checkout.buyer.email


@pytest.mark.parametrize("field,value", [
    ("status", "PAID"), ("total", "0.01"), ("currency", "USD"), ("created_by", 1),
    ("customer_snapshot", {}), ("expires_at", None), ("inventory_released_at", None),
    ("legacy_incomplete", True), ("idempotency_key", "body-key"), ("request_fingerprint", "forged"),
])
def test_http_rejects_server_owned_fields(checkout, field, value):
    response = post_checkout(checkout, payload={
        "items": [{"product": checkout.product.pk, "quantity": 1}], field: value,
    })
    assert response.status_code == 400, response.data
    assert field in response.data
    assert_no_checkout(checkout)


@pytest.mark.parametrize("extra", [{"price_at_purchase": "0.01"}, {"subtotal": "0.01"}, {"product_name": "Fake"}])
def test_http_rejects_forged_line_snapshots(checkout, extra):
    response = post_checkout(checkout, payload={
        "items": [{"product": checkout.product.pk, "quantity": 1, **extra}],
    })
    assert response.status_code == 400
    assert_no_checkout(checkout)


@pytest.mark.parametrize("key", [None, "", "two words", "tab\tkey", "no-ascii-é", "a" * 129])
def test_http_requires_valid_idempotency_header(checkout, key):
    response = post_checkout(checkout, key=key)
    assert response.status_code == 400, response.data
    assert "Idempotency-Key" in response.data
    assert_no_checkout(checkout)


@pytest.mark.parametrize("key", ["a", "a" * 128])
def test_http_accepts_idempotency_key_length_boundaries(checkout, key):
    assert post_checkout(checkout, key=key).status_code == 201


@pytest.mark.parametrize("field", ["product", "quantity"])
@pytest.mark.parametrize("value", [True, False, 1.0, 1.5, "1.0", "bad", "", None, 0, -1])
def test_http_item_integers_are_strict(checkout, field, value):
    item = {"product": checkout.product.pk, "quantity": 1, field: value}
    response = post_checkout(checkout, payload={"items": [item]})
    assert response.status_code == 400, response.data
    assert_no_checkout(checkout)


@pytest.mark.parametrize("items", [None, [], {}, [{}], [{"quantity": 1}], [{"product": 1}]])
def test_http_rejects_malformed_or_empty_items(checkout, items):
    assert post_checkout(checkout, payload={"items": items}).status_code == 400
    assert_no_checkout(checkout)


def test_http_missing_items_and_unknown_product_are_rejected(checkout):
    assert post_checkout(checkout, payload={}).status_code == 400
    assert post_checkout(checkout, payload={"items": [{"product": checkout.product.pk + 100000, "quantity": 1}]}).status_code == 400
    assert_no_checkout(checkout)


@pytest.mark.parametrize("quantities", [[10001], [5000, 5001]])
def test_http_rejects_quantity_above_per_product_limit(checkout, quantities):
    response = post_checkout(checkout, payload={
        "items": [{"product": checkout.product.pk, "quantity": q} for q in quantities],
    })
    assert response.status_code == 400
    assert_no_checkout(checkout)


@pytest.mark.parametrize("quantity", [1, 10000])
def test_http_quantity_boundaries(checkout, quantity):
    Product.objects.filter(pk=checkout.product.pk).update(stock=10000)
    response = post_checkout(checkout, payload={"items": [{"product": checkout.product.pk, "quantity": quantity}]})
    assert response.status_code == 201, response.data
    assert Order.objects.get().details.get().quantity == quantity
    checkout.product.refresh_from_db()
    assert checkout.product.stock == 10000 - quantity


@pytest.mark.parametrize("count,expected", [(100, 201), (101, 400)])
def test_http_input_line_limit_applies_before_aggregation(checkout, count, expected):
    Product.objects.filter(pk=checkout.product.pk).update(stock=200)
    response = post_checkout(checkout, payload={
        "items": [{"product": checkout.product.pk, "quantity": 1}] * count,
    })
    assert response.status_code == expected, response.data
    checkout.product.refresh_from_db()
    assert checkout.product.stock == (200 - count if expected == 201 else 200)
    assert Order.objects.count() == (1 if expected == 201 else 0)


@pytest.mark.parametrize("attributes", [{"is_active": False}, {"is_active": False, "price": 0}, {"stock": 1}])
def test_http_unavailable_products_conflict_without_partial_reservation(checkout, attributes):
    unavailable = new_product(checkout, **attributes)
    response = post_checkout(checkout, payload={"items": [
        {"product": checkout.product.pk, "quantity": 2}, {"product": unavailable.pk, "quantity": 2},
    ]})
    assert response.status_code == 409, response.data
    assert_no_checkout(checkout)
    unavailable.refresh_from_db()
    assert unavailable.stock == attributes.get("stock", 20)


@pytest.mark.parametrize("overflow", [False, True])
def test_http_total_decimal_capacity_exact_boundary_and_overflow(checkout, overflow):
    Product.objects.filter(pk=checkout.product.pk).update(stock=10000, price=Decimal("99999999.99"))
    remainder = new_product(checkout, price=Decimal("99.99"))
    items = [{"product": checkout.product.pk, "quantity": 10000}, {"product": remainder.pk, "quantity": 1}]
    penny = None
    if overflow:
        penny = new_product(checkout, name="Un centavo", price=Decimal("0.01"))
        items.append({"product": penny.pk, "quantity": 1})
    response = post_checkout(checkout, payload={"items": items})
    assert response.status_code == (400 if overflow else 201), response.data
    checkout.product.refresh_from_db()
    remainder.refresh_from_db()
    if overflow:
        assert not Order.objects.exists()
        assert not NotificationOutbox.objects.exists()
        assert (checkout.product.stock, remainder.stock) == (10000, 20)
        assert penny is not None
        penny.refresh_from_db()
        assert penny.stock == 20
    else:
        assert response.data["total"] == "999999999999.99"
        assert Order.objects.get().total == OrderService.MAX_TOTAL
        assert (checkout.product.stock, remainder.stock) == (0, 19)


def test_http_cannot_checkout_for_another_person(checkout):
    response = post_checkout(checkout, payload={
        "person": checkout.other.person.pk, "items": [{"product": checkout.product.pk, "quantity": 1}],
    })
    assert response.status_code == 403
    assert_no_checkout(checkout)


def test_http_can_explicitly_select_own_person(checkout):
    response = post_checkout(checkout, payload={
        "person": checkout.person.pk, "items": [{"product": checkout.product.pk, "quantity": 1}],
    })
    assert response.status_code == 201, response.data
    assert Order.objects.get().person == checkout.person


def test_http_administrator_checkout_records_actor_and_actual_customer(checkout):
    checkout.client.force_authenticate(checkout.admin)
    response = post_checkout(checkout, payload={
        "person": checkout.person.pk, "items": [{"product": checkout.product.pk, "quantity": 1}],
    })
    assert response.status_code == 201, response.data
    order = Order.objects.get()
    assert order.created_by == checkout.admin
    assert order.person == checkout.person
    assert order.confirmation.recipient == checkout.buyer.email


def test_http_anonymous_cannot_read_or_write_orders(checkout):
    order = create_order(checkout)
    checkout.client.force_authenticate(None)
    for url in [reverse("order_list_create"), reverse("order_my_orders"), order_url(order)]:
        assert checkout.client.get(url).status_code == 401
    assert post_checkout(checkout, key="anonymous").status_code == 401
    assert checkout.client.post(order_url(order, "cancel"), {}, format="json").status_code == 401
    assert Order.objects.count() == 1


def test_http_roleless_user_and_profileless_customer_cannot_checkout(checkout):
    user = get_user_model().objects.create_user(username="no_profile")
    checkout.client.force_authenticate(user)
    assert post_checkout(checkout).status_code == 403
    user.groups.add(Group.objects.get(name="Visitante"))
    assert post_checkout(checkout).status_code == 400
    assert_no_checkout(checkout)


def test_http_orders_are_scoped_and_admin_can_audit(checkout):
    own = create_order(checkout)
    foreign = create_order(checkout, user=checkout.other, key="foreign")
    for url in [reverse("order_list_create"), reverse("order_my_orders")]:
        response = checkout.client.get(url)
        assert response.status_code == 200
        assert [row["id"] for row in response_rows(response)] == [own.pk]
    assert checkout.client.get(order_url(foreign)).status_code == 404
    assert checkout.client.post(order_url(foreign, "cancel"), {}, format="json").status_code == 404
    checkout.client.force_authenticate(checkout.admin)
    assert checkout.client.get(order_url(foreign)).status_code == 200
    assert {row["id"] for row in response_rows(checkout.client.get(reverse("order_list_create")))} == {own.pk, foreign.pk}
    assert response_rows(checkout.client.get(reverse("order_my_orders"))) == []


@pytest.mark.parametrize("role", ["buyer", "admin"])
@pytest.mark.parametrize("method", ["patch", "put", "delete"])
def test_http_generic_order_mutations_are_405_even_for_admin(checkout, role, method):
    order = create_order(checkout)
    checkout.client.force_authenticate(getattr(checkout, role))
    for url in [reverse("order_list_create"), order_url(order)]:
        response = getattr(checkout.client, method)(url, {"status": "PAID", "total": "0.01"}, format="json")
        assert response.status_code == 405, response.data
    order.refresh_from_db()
    checkout.product.refresh_from_db()
    assert (order.status, order.total, checkout.product.stock) == ("PENDING", Decimal("24.70"), 18)


def test_http_replay_uses_canonical_grouped_items_and_does_not_reserve_twice(checkout):
    first = post_checkout(checkout)
    replay = post_checkout(checkout, payload={"items": [
        {"product": checkout.product.pk, "quantity": 1}, {"product": checkout.product.pk, "quantity": 1},
    ]})
    assert first.status_code == 201
    assert replay.status_code == 200, replay.data
    assert replay["Idempotency-Replayed"] == "true"
    assert replay.data == first.data
    assert (Order.objects.count(), DetailOrder.objects.count(), OrderEvent.objects.count(), NotificationOutbox.objects.count()) == (1, 1, 1, 1)
    checkout.product.refresh_from_db()
    assert checkout.product.stock == 18


def test_http_replay_canonicalizes_product_and_address_key_order(checkout):
    second = new_product(checkout)
    payload = {"items": [
        {"product": checkout.product.pk, "quantity": 2}, {"product": second.pk, "quantity": 1},
    ], "shipping_address": checkout.address}
    first = post_checkout(checkout, payload=payload)
    replay = post_checkout(checkout, payload={
        "items": list(reversed(payload["items"])),
        "shipping_address": dict(reversed(list(checkout.address.items()))),
    })
    assert first.status_code == 201
    assert replay.status_code == 200, replay.data
    assert replay.data == first.data
    assert Order.objects.count() == 1
    assert NotificationOutbox.objects.count() == 1
    checkout.product.refresh_from_db()
    second.refresh_from_db()
    assert (checkout.product.stock, second.stock) == (18, 19)


@pytest.mark.parametrize("change", ["quantity", "shipping_address"])
def test_http_reusing_key_for_different_request_conflicts(checkout, change):
    assert post_checkout(checkout).status_code == 201
    payload = {"items": [{"product": checkout.product.pk, "quantity": 2}]}
    if change == "quantity":
        payload["items"][0]["quantity"] = 3
    else:
        payload["shipping_address"] = checkout.address
    response = post_checkout(checkout, payload=payload)
    assert response.status_code == 409, response.data
    assert Order.objects.count() == 1
    checkout.product.refresh_from_db()
    assert checkout.product.stock == 18


def test_http_admin_cannot_reuse_key_for_a_different_customer(checkout):
    checkout.client.force_authenticate(checkout.admin)
    payload = {"person": checkout.person.pk, "items": [{"product": checkout.product.pk, "quantity": 1}]}
    assert post_checkout(checkout, payload=payload).status_code == 201
    response = post_checkout(checkout, payload={**payload, "person": checkout.other.person.pk})
    assert response.status_code == 409, response.data
    assert Order.objects.count() == 1
    checkout.product.refresh_from_db()
    assert checkout.product.stock == 19


@pytest.mark.parametrize("changes", [
    {"recipient": ""}, {"line1": "x" * 201}, {"country": "123"}, {"country": "12"}, {"unknown": "field"},
])
def test_http_shipping_address_validation_does_not_reserve_inventory(checkout, changes):
    response = post_checkout(checkout, payload={
        "items": [{"product": checkout.product.pk, "quantity": 1}],
        "shipping_address": {**checkout.address, **changes},
    })
    assert response.status_code == 400, response.data
    assert_no_checkout(checkout)


def test_http_idempotency_is_actor_scoped(checkout):
    first = post_checkout(checkout)
    checkout.client.force_authenticate(checkout.other)
    second = post_checkout(checkout)
    assert (first.status_code, second.status_code) == (201, 201)
    assert first.data["id"] != second.data["id"]
    assert Order.objects.count() == 2
    checkout.product.refresh_from_db()
    assert checkout.product.stock == 16


def test_http_replay_remains_safe_after_catalog_change_and_cancellation(checkout):
    original = post_checkout(checkout)
    order = Order.objects.get()
    Product.objects.filter(pk=checkout.product.pk).update(stock=0, price=Decimal("99.00"), is_active=False)
    replay = post_checkout(checkout)
    assert replay.status_code == 200
    assert replay.data == original.data
    assert checkout.client.post(order_url(order, "cancel"), {}, format="json").status_code == 200
    replay = post_checkout(checkout)
    assert replay.status_code == 200
    assert replay.data["status"] == "CANCELLED"
    checkout.product.refresh_from_db()
    assert checkout.product.stock == 2
    assert Order.objects.count() == 1


def test_http_cancel_is_post_only_and_restores_stock_once(checkout):
    order = create_order(checkout)
    url = order_url(order, "cancel")
    for method in ["get", "patch", "put", "delete"]:
        assert getattr(checkout.client, method)(url).status_code == 405
    first = checkout.client.post(url, {"reason": "Cambio de planes"}, format="json")
    second = checkout.client.post(url, {"reason": "Reintento"}, format="json")
    assert (first.status_code, second.status_code) == (200, 200)
    assert first.data["inventory_released_at"] == second.data["inventory_released_at"]
    order.refresh_from_db()
    checkout.product.refresh_from_db()
    assert (order.status, checkout.product.stock) == ("CANCELLED", 20)
    assert order.inventory_released_at is not None
    event = order.events.get(to_status="CANCELLED")
    assert (event.actor_id, event.from_status, event.reason) == (checkout.buyer.pk, "PENDING", "Cambio de planes")


@pytest.mark.parametrize("role", ["buyer", "other", "staff"])
def test_http_only_group_administrator_can_record_payment_or_transition(checkout, role):
    order = create_order(checkout)
    actor = checkout.buyer if role == "staff" else getattr(checkout, role)
    if role == "staff":
        actor.is_staff = True
        actor.is_superuser = True
        actor.save()
    checkout.client.force_authenticate(actor)
    response = checkout.client.post(order_url(order, "record_payment"), {
        "reference": "not-authorized", "amount": "24.70", "currency": "ARS",
    }, format="json")
    assert response.status_code == 403
    assert checkout.client.post(order_url(order, "transition"), {"status": "SHIPPED"}, format="json").status_code == 403
    order.refresh_from_db()
    assert order.status == "PENDING"
    assert not Payment.objects.exists()


@pytest.mark.parametrize("changes", [
    {"reference": ""}, {"reference": "spaces not allowed"}, {"reference": "r" * 129},
    {"amount": "24.69"}, {"amount": "24.71"}, {"amount": "0.00"}, {"amount": "-1.00"},
    {"amount": "24.701"}, {"currency": "USD"}, {"card_number": "not-a-real-card"},
    {"provider": "browser"}, {"status": "PAID"},
])
def test_http_manual_payment_validation_is_atomic(checkout, changes):
    order = create_order(checkout)
    checkout.client.force_authenticate(checkout.admin)
    response = checkout.client.post(order_url(order, "record_payment"), {
        "reference": "manual:valid", "amount": "24.70", "currency": "ARS", **changes,
    }, format="json")
    assert response.status_code == 400, response.data
    order.refresh_from_db()
    assert order.status == "PENDING"
    assert not Payment.objects.exists()
    assert order.events.count() == 1


def test_http_manual_payment_replay_and_admin_fulfillment_lifecycle(checkout):
    order = create_order(checkout)
    checkout.client.force_authenticate(checkout.admin)
    body = {"reference": "manual:verified-1", "amount": "24.70", "currency": "ARS"}
    for _ in range(2):
        response = checkout.client.post(order_url(order, "record_payment"), body, format="json")
        assert response.status_code == 200, response.data
        assert response.data["status"] == "PAID"
        assert response.data["payment"]["provider"] == "manual"
    payment = Payment.objects.get()
    assert (payment.recorded_by_id, payment.amount, payment.currency) == (checkout.admin.pk, order.total, "ARS")
    assert checkout.client.post(order_url(order, "cancel"), {}, format="json").status_code == 409
    assert checkout.client.post(order_url(order, "transition"), {"status": "DELIVERED"}, format="json").status_code == 409
    for target in ["SHIPPED", "DELIVERED"]:
        for _ in range(2):
            response = checkout.client.post(order_url(order, "transition"), {
                "status": target, "reason": f"Confirmado {target}",
            }, format="json")
            assert response.status_code == 200, response.data
            assert response.data["status"] == target
    assert list(order.events.values_list("from_status", "to_status")) == [
        ("", "PENDING"), ("PENDING", "PAID"), ("PAID", "SHIPPED"), ("SHIPPED", "DELIVERED"),
    ]
    assert checkout.client.post(order_url(order, "transition"), {"status": "SHIPPED"}, format="json").status_code == 409
    checkout.product.refresh_from_db()
    assert checkout.product.stock == 18


def test_http_payment_reference_cannot_be_reused_for_another_order(checkout):
    first = create_order(checkout)
    second = create_order(checkout, key="second")
    checkout.client.force_authenticate(checkout.admin)
    body = {"reference": "manual:unique", "amount": "24.70", "currency": "ARS"}
    assert checkout.client.post(order_url(first, "record_payment"), body, format="json").status_code == 200
    assert checkout.client.post(order_url(second, "record_payment"), body, format="json").status_code == 409
    assert checkout.client.post(order_url(first, "record_payment"), {**body, "reference": "manual:second"}, format="json").status_code == 409
    assert checkout.client.post(order_url(first, "record_payment"), {**body, "amount": "24.71"}, format="json").status_code == 409
    second.refresh_from_db()
    assert second.status == "PENDING"
    assert Payment.objects.count() == 1


@pytest.mark.parametrize("target,expected", [("SHIPPED", 409), ("DELIVERED", 409), ("PAID", 400), ("CANCELLED", 400)])
def test_http_pending_order_cannot_skip_payment(checkout, target, expected):
    order = create_order(checkout)
    checkout.client.force_authenticate(checkout.admin)
    response = checkout.client.post(order_url(order, "transition"), {"status": target}, format="json")
    assert response.status_code == expected, response.data
    order.refresh_from_db()
    assert order.status == "PENDING"
    assert order.events.count() == 1


def test_http_snapshots_survive_product_and_customer_edits(checkout):
    order = create_order(checkout, shipping_address=checkout.address)
    original = checkout.client.get(order_url(order)).data
    checkout.client.force_authenticate(checkout.admin)
    response = checkout.client.patch(reverse("product-detail", kwargs={"pk": checkout.product.pk}), {
        "name": "Nombre nuevo", "price": "99.99",
    }, format="json")
    assert response.status_code == 200, response.data
    Person.objects.filter(pk=checkout.person.pk).update(name="Nueva", last_name="Persona", dni="nuevo-dni")
    get_user_model().objects.filter(pk=checkout.buyer.pk).update(email="changed@example.invalid")
    checkout.client.force_authenticate(checkout.buyer)
    response = checkout.client.get(order_url(order))
    assert response.status_code == 200
    for field in ["details", "customer_snapshot", "shipping_address", "total", "currency"]:
        assert response.data[field] == original[field]
    assert order.confirmation.recipient == "buyer@example.invalid"


def test_http_detail_query_budget_does_not_grow_with_line_count(checkout):
    small = create_order(checkout)
    products = [new_product(checkout, name=f"Producto {index}") for index in range(15)]
    large = create_order(checkout, key="many-lines", items=[{"product": p.pk, "quantity": 1} for p in products])
    checkout.client.get(order_url(small))  # Resolve URL/middleware lazy initialization outside the budget.
    with CaptureQueriesContext(connection) as small_queries:
        first = checkout.client.get(order_url(small))
    with CaptureQueriesContext(connection) as large_queries:
        response = checkout.client.get(order_url(large))
    assert first.status_code == response.status_code == 200
    assert len(response.data["details"]) == 15
    assert len(large_queries) <= 8, [q["sql"] for q in large_queries]
    assert len(large_queries) <= len(small_queries) + 1


@pytest.mark.parametrize("route", ["order_list_create", "order_my_orders"])
def test_http_list_query_budget_does_not_grow_with_orders(checkout, route):
    create_order(checkout)
    checkout.client.get(reverse(route))
    with CaptureQueriesContext(connection) as small_queries:
        first = checkout.client.get(reverse(route))
    for index in range(9):
        create_order(checkout, key=f"list-{index}", items=[{"product": checkout.product.pk, "quantity": 1}])
    with CaptureQueriesContext(connection) as large_queries:
        response = checkout.client.get(reverse(route))
    assert first.status_code == response.status_code == 200
    assert len(response_rows(response)) == 10
    assert len(large_queries) <= 6, [q["sql"] for q in large_queries]
    assert len(large_queries) <= len(small_queries) + 1


@pytest.mark.parametrize("quantity", [True, False, 1.0, "1", None, 0, -1, 10001])
def test_domain_rejects_noninteger_or_out_of_range_quantity(checkout, quantity):
    with pytest.raises(ValidationError):
        create_order(checkout, items=[{"product": checkout.product.pk, "quantity": quantity}])
    assert_no_checkout(checkout)


@pytest.mark.parametrize("kind", ["boolean", "float"])
def test_domain_rejects_noninteger_product_identifiers(checkout, kind):
    if kind == "boolean" and checkout.product.pk != 1:
        # True aliases PK 1 in Python/SQL; do not depend on the DB sequence state.
        checkout.product = new_product(checkout, pk=1)
    product_id = True if kind == "boolean" else float(checkout.product.pk)
    with pytest.raises(ValidationError):
        create_order(checkout, items=[{"product": product_id, "quantity": 1}])
    assert_no_checkout(checkout)


def test_domain_accepts_product_instance_and_canonical_replay(checkout):
    order = create_order(checkout, items=[{"product": checkout.product, "quantity": 2}])
    replay, created = OrderService.create_order(
        user=checkout.buyer, idempotency_key="checkout-1",
        items=[{"product": checkout.product.pk, "quantity": 2}],
    )
    assert replay.pk == order.pk
    assert not created


@pytest.mark.parametrize("actor", ["anonymous", "inactive", "other"])
def test_domain_authorization_cannot_be_bypassed_by_calling_service(checkout, actor):
    order = create_order(checkout)
    user = checkout.other
    if actor == "anonymous":
        user = AnonymousUser()
    elif actor == "inactive":
        user = checkout.buyer
        user.is_active = False
        user.save()
    with pytest.raises(PermissionDenied):
        OrderService.cancel_order(order.pk, actor=user)
    with pytest.raises(PermissionDenied):
        OrderService.record_manual_payment(order.pk, actor=user, reference="forged", amount=order.total, currency="ARS")
    with pytest.raises(PermissionDenied):
        OrderService.transition(order.pk, actor=user, target="SHIPPED")
    order.refresh_from_db()
    checkout.product.refresh_from_db()
    assert order.status == "PENDING"
    assert order.inventory_released_at is None
    assert checkout.product.stock == 18
    assert order.events.count() == 1
    assert not Payment.objects.exists()


@pytest.mark.parametrize("target", [
    "apps.order.services.DetailOrder.objects.bulk_create",
    "apps.order.services.StockMovement.objects.create",
    "apps.order.services.OrderEvent.objects.create",
    "apps.order.services.NotificationOutbox.objects.create",
])
def test_checkout_rolls_back_inventory_and_every_artifact_after_late_failure(checkout, target, django_capture_on_commit_callbacks):
    second = new_product(checkout)
    with django_capture_on_commit_callbacks(execute=True) as callbacks:
        with patch(target, side_effect=IntegrityError("injected persistence failure")):
            with pytest.raises(IntegrityError):
                create_order(checkout, items=[
                    {"product": checkout.product.pk, "quantity": 2}, {"product": second.pk, "quantity": 3},
                ])
    assert callbacks == []
    assert_no_checkout(checkout)
    second.refresh_from_db()
    assert second.stock == 20


def test_outer_rollback_discards_outbox_and_on_commit_callback(checkout, django_capture_on_commit_callbacks):
    with patch("apps.order.tasks.deliver_order_confirmation.delay") as enqueue:
        with django_capture_on_commit_callbacks(execute=True) as callbacks:
            with pytest.raises(RuntimeError, match="abort checkout"):
                with transaction.atomic():
                    create_order(checkout)
                    assert NotificationOutbox.objects.count() == 1
                    enqueue.assert_not_called()
                    raise RuntimeError("abort checkout")
        enqueue.assert_not_called()
    assert callbacks == []
    assert_no_checkout(checkout)


@pytest.mark.parametrize("operation", ["cancel", "payment", "transition"])
def test_state_change_and_stock_roll_back_if_audit_event_fails(checkout, operation):
    order = create_order(checkout)
    expected_status = "PENDING"
    if operation == "transition":
        pay(checkout, order)
        expected_status = "PAID"
    events_before = order.events.count()
    movements_before = list(StockMovement.objects.order_by("pk").values())
    with patch("apps.order.services.OrderEvent.objects.create", side_effect=IntegrityError("audit unavailable")):
        with pytest.raises(IntegrityError):
            if operation == "cancel":
                OrderService.cancel_order(order.pk, actor=checkout.buyer)
            elif operation == "payment":
                pay(checkout, order)
            else:
                OrderService.transition(order.pk, actor=checkout.admin, target="SHIPPED")
    order.refresh_from_db()
    checkout.product.refresh_from_db()
    assert (order.status, checkout.product.stock, order.inventory_released_at) == (expected_status, 18, None)
    assert order.events.count() == events_before
    assert list(StockMovement.objects.order_by("pk").values()) == movements_before
    assert Payment.objects.count() == (1 if operation == "transition" else 0)


def test_cancel_stock_overflow_requires_review_without_partial_changes(checkout):
    order = create_order(checkout)
    Product.objects.filter(pk=checkout.product.pk).update(stock=2147483647)
    with pytest.raises(OrderConflict):
        OrderService.cancel_order(order.pk, actor=checkout.buyer)
    order.refresh_from_db()
    checkout.product.refresh_from_db()
    assert order.status == "PENDING"
    assert order.inventory_released_at is None
    assert checkout.product.stock == 2147483647
    assert order.events.count() == 1


def test_expiration_releases_once_and_excludes_legacy_paid_future_and_undated(checkout):
    expired = create_order(checkout, key="expired")
    future = create_order(checkout, key="future")
    paid = create_order(checkout, key="paid")
    pay(checkout, paid)
    past = timezone.now() - timedelta(seconds=1)
    Order.objects.filter(pk__in=[expired.pk, paid.pk]).update(expires_at=past)
    # Direct ORM fixtures are not migration-era orders unless explicitly flagged.
    legacy = Order.objects.create(person=checkout.person, expires_at=past, legacy_incomplete=True)
    undated = Order.objects.create(person=checkout.person)
    assert not undated.legacy_incomplete
    assert expire_pending_orders.run() == 1
    assert expire_pending_orders.run() == 0
    expired.refresh_from_db()
    assert expired.status == "CANCELLED"
    assert expired.inventory_released_at is not None
    assert expired.events.get(to_status="CANCELLED").reason == "Reserva vencida"
    for order, expected in [(future, "PENDING"), (paid, "PAID"), (legacy, "PENDING"), (undated, "PENDING")]:
        order.refresh_from_db()
        assert order.status == expected
        assert order.inventory_released_at is None
    checkout.product.refresh_from_db()
    assert checkout.product.stock == 16


def test_expiration_continues_after_reservation_requiring_review(checkout):
    past = timezone.now() - timedelta(minutes=1)
    incomplete = Order.objects.create(person=checkout.person, expires_at=past)
    valid = create_order(checkout)
    Order.objects.filter(pk=valid.pk).update(expires_at=past + timedelta(seconds=1))
    assert expire_pending_orders.run() == 1
    incomplete.refresh_from_db()
    valid.refresh_from_db()
    checkout.product.refresh_from_db()
    assert incomplete.status == "PENDING"
    assert incomplete.inventory_released_at is None
    assert valid.status == "CANCELLED"
    assert checkout.product.stock == 20


def test_expired_payment_is_rejected_and_expiration_batches_are_limited(checkout):
    orders = [create_order(checkout, key=f"expired-{index}") for index in range(2)]
    Order.objects.filter(pk__in=[o.pk for o in orders]).update(expires_at=timezone.now() - timedelta(minutes=1))
    with pytest.raises(OrderConflict):
        pay(checkout, orders[0])
    assert not Payment.objects.exists()
    assert expire_pending_orders.run(limit=1) == 1
    assert Order.objects.filter(status="PENDING").count() == 1
    assert expire_pending_orders.run(limit=1) == 1
    checkout.product.refresh_from_db()
    assert checkout.product.stock == 20


def test_legacy_orders_are_not_cancelled_paid_or_transitioned(checkout):
    order = create_order(checkout)
    Order.objects.filter(pk=order.pk).update(legacy_incomplete=True)
    with pytest.raises(OrderConflict):
        OrderService.cancel_order(order.pk, actor=checkout.buyer)
    with pytest.raises(OrderConflict):
        pay(checkout, order)
    with pytest.raises(OrderConflict):
        OrderService.transition(order.pk, actor=checkout.admin, target="SHIPPED")
    checkout.product.refresh_from_db()
    assert checkout.product.stock == 18


@pytest.mark.parametrize("fields", [{"total": Decimal("-0.01")}, {"status": "NOT_A_STATE"}])
def test_database_order_constraints(checkout, fields):
    order = create_order(checkout)
    with pytest.raises(IntegrityError), transaction.atomic():
        Order.objects.filter(pk=order.pk).update(**fields)
    order.refresh_from_db()
    assert (order.total, order.status) == (Decimal("24.70"), "PENDING")


@pytest.mark.parametrize("fields", [{"quantity": 0}, {"quantity": -1}, {"price_at_purchase": Decimal("-0.01")}])
def test_database_line_constraints(checkout, fields):
    line = create_order(checkout).details.get()
    with pytest.raises(IntegrityError), transaction.atomic():
        DetailOrder.objects.filter(pk=line.pk).update(**fields)
    line.refresh_from_db()
    assert (line.quantity, line.price_at_purchase) == (2, Decimal("12.35"))


def test_database_idempotency_uniqueness_allows_unkeyed_legacy_fixtures(checkout):
    create_order(checkout)
    with pytest.raises(IntegrityError), transaction.atomic():
        Order.objects.create(person=checkout.person, created_by=checkout.buyer, idempotency_key="checkout-1")
    for _ in range(2):
        order = Order.objects.create(person=checkout.person)
        assert not order.legacy_incomplete
        assert order.customer_snapshot == {}
    assert Order.objects.count() == 3


def test_database_payment_constraints_and_reference_uniqueness(checkout):
    first = create_order(checkout)
    second = create_order(checkout, key="second")
    payment_data = {"provider": "manual", "reference": "unique", "amount": first.total, "currency": "ARS"}
    Payment.objects.create(order=first, **payment_data)
    for data in [payment_data, {**payment_data, "reference": "zero", "amount": Decimal("0.00")}]:
        with pytest.raises(IntegrityError), transaction.atomic():
            Payment.objects.create(order=second, **data)
    with pytest.raises(IntegrityError), transaction.atomic():
        Payment.objects.create(order=first, **{**payment_data, "reference": "another"})
    assert Payment.objects.count() == 1


@pytest.mark.parametrize("relation", ["product", "person", "order"])
def test_commercial_records_are_protected_from_deletion(checkout, relation):
    order = create_order(checkout)
    instance = {"product": checkout.product, "person": checkout.person, "order": order}[relation]
    with pytest.raises(ProtectedError), transaction.atomic():
        instance.delete()
    assert Order.objects.count() == DetailOrder.objects.count() == 1


def test_confirmation_sends_real_locmem_mail_once_to_snapshot_recipient(checkout, mailoutbox):
    order = create_order(checkout)
    get_user_model().objects.filter(pk=checkout.buyer.pk).update(email="changed@example.invalid")
    assert deliver_order_confirmation.run(order.confirmation.pk) is True
    assert deliver_confirmation(order.confirmation.pk) is False
    assert len(mailoutbox) == 1
    message = mailoutbox[0]
    assert message.to == ["buyer@example.invalid"]
    assert str(order.pk) in message.subject
    assert "24.70 ARS" in message.body
    assert "no constituye un comprobante de pago ni una factura fiscal" in message.body
    outbox = NotificationOutbox.objects.get(order=order)
    assert outbox.attempts == 1
    assert outbox.delivered_at is not None
    assert outbox.next_attempt_at is None


def test_confirmation_failure_persists_capped_exponential_backoff_and_retries(checkout, mailoutbox):
    message = create_order(checkout).confirmation
    now = timezone.now()
    for attempt, minutes in enumerate([2, 4, 8, 16, 32, 60, 60], start=1):
        with patch("apps.order.tasks.timezone.now", return_value=now):
            with patch("apps.order.tasks.send_mail", side_effect=OSError("SMTP unavailable")) as send:
                assert deliver_confirmation(message.pk) is False
                send.assert_called_once()
                assert deliver_confirmation(message.pk) is False
                send.assert_called_once()  # A future retry must not consume another attempt.
        message.refresh_from_db()
        assert message.attempts == attempt
        assert message.delivered_at is None
        assert message.next_attempt_at == now + timedelta(minutes=minutes)
        now = message.next_attempt_at
    assert mailoutbox == []
    with patch("apps.order.tasks.timezone.now", return_value=now):
        assert deliver_confirmation(message.pk) is True
    message.refresh_from_db()
    assert message.attempts == 8
    assert message.next_attempt_at is None
    assert len(mailoutbox) == 1


def test_confirmation_zero_sent_is_not_delivery_and_can_retry(checkout, mailoutbox):
    message = create_order(checkout).confirmation
    now = timezone.now()
    with patch("apps.order.tasks.timezone.now", return_value=now):
        with patch("apps.order.tasks.send_mail", return_value=0) as send:
            delivered = deliver_confirmation(message.pk)
            assert delivered is False
            assert deliver_confirmation(message.pk) is False
            send.assert_called_once()
    message.refresh_from_db()
    assert message.attempts == 1
    assert message.delivered_at is None
    assert message.next_attempt_at == now + timedelta(minutes=2)
    assert mailoutbox == []
    with patch("apps.order.tasks.timezone.now", return_value=message.next_attempt_at):
        assert deliver_confirmation(message.pk) is True
    message.refresh_from_db()
    assert message.attempts == 2
    assert message.delivered_at is not None
    assert message.next_attempt_at is None
    assert len(mailoutbox) == 1


def test_outbox_processor_only_delivers_due_rows_and_honors_limit(checkout, mailoutbox):
    messages = [create_order(checkout, key=f"message-{index}").confirmation for index in range(4)]
    NotificationOutbox.objects.filter(pk=messages[0].pk).update(next_attempt_at=timezone.now() + timedelta(hours=1))
    NotificationOutbox.objects.filter(pk=messages[1].pk).update(delivered_at=timezone.now())
    assert process_order_outbox.run(limit=1) == 1
    assert process_order_outbox.run(limit=1) == 1
    assert process_order_outbox.run() == 0
    assert len(mailoutbox) == 2
    messages[0].refresh_from_db()
    assert messages[0].attempts == 0
    assert messages[0].delivered_at is None


def test_compatibility_mail_task_cannot_redirect_or_invent_confirmation(checkout, mailoutbox):
    order = create_order(checkout)
    assert send_mails_confirm.run(order.pk, "attacker@example.invalid") is True
    assert mailoutbox[0].to == [checkout.buyer.email]
    legacy = Order.objects.create(person=checkout.person, legacy_incomplete=True)
    assert send_mails_confirm.run(legacy.pk, "attacker@example.invalid") is False
    assert len(mailoutbox) == 1


def test_customer_without_email_has_no_outbox_or_callback(checkout, django_capture_on_commit_callbacks):
    checkout.buyer.email = ""
    checkout.buyer.save()
    with django_capture_on_commit_callbacks(execute=True) as callbacks:
        order = create_order(checkout)
    assert order.customer_snapshot["email"] == ""
    assert not NotificationOutbox.objects.exists()
    assert callbacks == []


@pytest.mark.parametrize("role", ["buyer", "admin"])
def test_stock_movements_reservation_records_grouped_delta_actor_and_stock_after(checkout, role):
    second = new_product(checkout)
    actor = getattr(checkout, role)
    items = [
        {"product": checkout.product.pk, "quantity": 1},
        {"product": second.pk, "quantity": 2},
        {"product": checkout.product.pk, "quantity": 2},
    ]
    order = create_order(checkout, user=actor, person=checkout.person, items=items)
    movements = StockMovement.objects.filter(order=order).order_by("product_id")
    assert list(movements.values_list(
        "product_id", "actor_id", "quantity_change", "stock_after", "reason",
    )) == [
        (checkout.product.pk, actor.pk, -3, 17, "reservation"),
        (second.pk, actor.pk, -2, 18, "reservation"),
    ]
    assert StockMovement.objects.filter(reason="initial").count() == 2
    before = list(StockMovement.objects.order_by("pk").values())
    replay = create_order(checkout, user=actor, person=checkout.person, items=items)
    assert replay.pk == order.pk
    assert list(StockMovement.objects.order_by("pk").values()) == before
    checkout.product.refresh_from_db()
    second.refresh_from_db()
    assert (checkout.product.stock, second.stock) == (17, 18)


@pytest.mark.parametrize("mode", ["owner", "admin", "expire"])
def test_stock_movements_release_uses_current_balance_and_is_recorded_once(checkout, mode):
    second = new_product(checkout)
    order = create_order(checkout, items=[
        {"product": checkout.product.pk, "quantity": 3}, {"product": second.pk, "quantity": 2},
    ])
    checkout.product.add_stock(5, actor=checkout.admin)
    actor = {"owner": checkout.buyer, "admin": checkout.admin, "expire": None}[mode]
    if mode == "expire":
        Order.objects.filter(pk=order.pk).update(expires_at=timezone.now() - timedelta(seconds=1))
    options = {"actor": actor, "expire": mode == "expire"}
    first = OrderService.cancel_order(order.pk, **options)
    second_attempt = OrderService.cancel_order(order.pk, **options)
    assert first.inventory_released_at == second_attempt.inventory_released_at
    assert list(StockMovement.objects.filter(order=order, reason="release").order_by("product_id").values_list(
        "product_id", "actor_id", "quantity_change", "stock_after",
    )) == [
        (checkout.product.pk, actor.pk if actor else None, 3, 25),
        (second.pk, actor.pk if actor else None, 2, 20),
    ]
    assert StockMovement.objects.filter(order=order, reason="reservation", actor=checkout.buyer).count() == 2
    assert StockMovement.objects.filter(order=order).count() == 4
    assert order.events.filter(to_status="CANCELLED").count() == 1
    checkout.product.refresh_from_db()
    second.refresh_from_db()
    assert (checkout.product.stock, second.stock) == (25, 20)


@pytest.mark.parametrize("operation", ["checkout", "cancel"])
def test_stock_movements_second_audit_insert_failure_rolls_back_all_products(checkout, operation):
    second = new_product(checkout)
    items = [{"product": checkout.product.pk, "quantity": 3}, {"product": second.pk, "quantity": 2}]
    order = create_order(checkout, items=items) if operation == "cancel" else None
    before = list(StockMovement.objects.order_by("pk").values())
    original_create = StockMovement.objects.create

    def fail_second_product(**kwargs):
        if kwargs["product"].pk == second.pk:
            raise IntegrityError("second stock audit insert failed")
        return original_create(**kwargs)

    with patch("apps.order.services.StockMovement.objects.create", side_effect=fail_second_product) as insert:
        with pytest.raises(IntegrityError, match="second stock audit insert failed"):
            if order is None:
                create_order(checkout, items=items)
            else:
                OrderService.cancel_order(order.pk, actor=checkout.buyer)
        assert insert.call_count == 2
    assert list(StockMovement.objects.order_by("pk").values()) == before
    checkout.product.refresh_from_db()
    second.refresh_from_db()
    if order is None:
        assert_no_checkout(checkout)
        assert second.stock == 20
    else:
        order.refresh_from_db()
        assert order.status == "PENDING"
        assert order.inventory_released_at is None
        assert order.events.count() == 1
        assert (checkout.product.stock, second.stock) == (17, 18)


@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
class OrderOnCommitTests(TransactionTestCase):
    """Actual commits, not eager callbacks inside Django TestCase's rollback wrapper."""

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.data = make_checkout_data()

    def test_broker_failure_after_commit_keeps_checkout_and_recoverable_outbox(self):
        with patch("apps.order.tasks.deliver_order_confirmation.delay", side_effect=ConnectionError("broker unavailable")) as enqueue:
            with self.assertLogs("apps.order.services", level="WARNING") as logs:
                with transaction.atomic():
                    order = create_order(self.data)
                    message = NotificationOutbox.objects.get(order=order)
                    enqueue.assert_not_called()
                enqueue.assert_called_once_with(message.pk)
        self.assertNotIn(self.data.buyer.email, " ".join(logs.output))
        self.assertTrue(Order.objects.filter(pk=order.pk).exists())
        self.data.product.refresh_from_db()
        self.assertEqual(self.data.product.stock, 18)
        message.refresh_from_db()
        self.assertIsNone(message.delivered_at)
        self.assertEqual(message.attempts, 0)
        from django.core import mail

        self.assertEqual(process_order_outbox.run(), 1)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, [self.data.buyer.email])

    def test_unexpected_on_commit_failure_is_robust_and_does_not_skip_later_callbacks(self):
        completed = []
        with patch.object(OrderService, "_enqueue_confirmation", side_effect=RuntimeError("unexpected callback failure")):
            with self.assertLogs("django.db.backends.base", level="ERROR"):
                with transaction.atomic():
                    order = create_order(self.data)
                    transaction.on_commit(lambda: completed.append(True))
        self.assertEqual(completed, [True])
        self.assertTrue(NotificationOutbox.objects.filter(order=order, delivered_at__isnull=True).exists())
        self.assertEqual(Order.objects.count(), 1)

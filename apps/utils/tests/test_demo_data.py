from io import StringIO

import pytest
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.management import call_command
from django.core.management.base import CommandError
from rest_framework.authtoken.models import Token
from rest_framework.test import APIClient

from apps.category.models import Category
from apps.color.models import Color
from apps.geo.models import City, Country, Province
from apps.order.models import DetailOrder, Order
from apps.order.services import OrderService
from apps.person.models import Person
from apps.product.models import Product, StockMovement
from apps.size.models import Size
from apps.suppliers.models import Suppliers
from apps.utils.demo_data import read_seed

User = get_user_model()
pytestmark = pytest.mark.django_db


@pytest.fixture
def demo_settings(settings):
    settings.APP_ENV = "test"
    settings.DEBUG = False
    settings.ALLOW_DEMO_DATA = True
    cache.clear()
    yield settings
    cache.clear()


def run(command="load_sample_data", **options):
    output = StringIO()
    call_command(command, stdout=output, **options)
    return output.getvalue()


@pytest.mark.parametrize("command", ["load_sample_data", "create_test_users"])
@pytest.mark.parametrize("environment,debug,opt_in", [
    ("production", True, True), ("production", False, True), ("prod", True, True),
    ("staging", True, True), ("", True, True), ("test", False, False),
    ("development", True, False), ("test", True, False),
    ("local", True, True), ("dev", True, True), ("testing", True, True),
])
def test_demo_commands_fail_closed(command, environment, debug, opt_in, settings, django_assert_num_queries):
    settings.APP_ENV = environment
    settings.DEBUG = debug
    settings.ALLOW_DEMO_DATA = opt_in
    with django_assert_num_queries(0):
        with pytest.raises(CommandError):
            run(command, reset=True)


@pytest.mark.parametrize("command", ["load_sample_data", "create_test_users"])
@pytest.mark.parametrize("debug,opt_in", [(True, True), (False, True)])
def test_demo_commands_work_only_with_development_opt_in(command, debug, opt_in, settings):
    settings.APP_ENV = "development"
    settings.DEBUG = debug
    settings.ALLOW_DEMO_DATA = opt_in
    run(command)
    assert User.objects.filter(username="demo_admin").exists()


def test_domain_loader_rejects_debug_without_opt_in(settings, django_assert_num_queries):
    from apps.utils.demo_data import load_demo_data

    settings.APP_ENV = "development"
    settings.DEBUG = True
    settings.ALLOW_DEMO_DATA = False
    with django_assert_num_queries(0):
        with pytest.raises(CommandError, match="ALLOW_DEMO_DATA"):
            load_demo_data(users_only=True, stdout=StringIO())
    assert not User.objects.filter(username="demo_admin").exists()


def test_clear_is_rejected_without_deleting_anything(demo_settings):
    user = User.objects.create_user(username="unrelated")
    with pytest.raises(CommandError, match="--clear"):
        run(clear=True)
    assert User.objects.filter(pk=user.pk).exists()
    assert not User.objects.filter(username__startswith="demo_").exists()


def test_seeds_are_deterministic_idempotent_and_use_natural_relationships(demo_settings):
    output = run()
    first = list(Product.objects.values_list("pk", "name", "stock", "price", "color_id", "size_id"))
    counts = (User.objects.count(), Person.objects.count(), Category.objects.count(), Suppliers.objects.count())
    output += run()
    assert first == list(Product.objects.values_list("pk", "name", "stock", "price", "color_id", "size_id"))
    assert counts == (User.objects.count(), Person.objects.count(), Category.objects.count(), Suppliers.objects.count())
    assert Product.objects.filter(stock=0).exists()
    assert Product.objects.filter(stock__gt=0, stock__lt=5).exists()
    assert not Product.objects.filter(price__lte=0).exists()
    for user in User.objects.filter(username__startswith="demo_"):
        assert user.person.city.name == "CABA"
        assert user.person.city.province.name == "Buenos Aires"
        assert not user.is_superuser and not user.is_staff
    assert not Token.objects.exists()
    assert read_seed("users")["development_only_password"] not in output


def test_non_reset_preserves_demo_password_stock_and_tokens(demo_settings):
    run()
    user = User.objects.get(username="demo_visitante")
    user.set_password("Changed-Password!")
    user.save()
    token = Token.objects.create(user=user)
    Product.objects.filter(name="DEMO - Stock bajo").update(stock=1)
    output = run()
    user.refresh_from_db()
    assert user.check_password("Changed-Password!")
    assert Product.objects.get(name="DEMO - Stock bajo").stock == 1
    assert Token.objects.filter(key=token.key).exists()
    assert token.key not in output


def test_reset_only_restores_owned_demo_data(demo_settings):
    run()
    other = User.objects.create_user(username="real_customer", password="Real-Password!")
    other_token = Token.objects.create(user=other)
    real_product = Product.objects.create(
        name="Real product", stock=7, price="50.00", color=Color.objects.first(), size=Size.objects.first()
    )
    demo_user = User.objects.get(username="demo_visitante")
    demo_token = Token.objects.create(user=demo_user)
    demo_user.set_password("Changed-Password!")
    demo_user.save()
    Product.objects.filter(name="DEMO - Stock bajo").update(stock=1)
    run(reset=True)
    demo_user.refresh_from_db()
    other.refresh_from_db()
    real_product.refresh_from_db()
    assert demo_user.check_password(read_seed("users")["development_only_password"])
    assert Product.objects.get(name="DEMO - Stock bajo").stock == 3
    assert not Token.objects.filter(key=demo_token.key).exists()
    assert other.check_password("Real-Password!")
    assert Token.objects.filter(key=other_token.key).exists()
    assert real_product.stock == 7


@pytest.mark.parametrize("name,current_stock,target_stock", [
    ("DEMO - Stock bajo", 1, 3),
    ("DEMO - Stock bajo", 5, 3),
    ("DEMO - Stock bajo", 3, 3),
    ("DEMO - Agotado", 4, 0),
])
def test_reset_audits_only_stock_delta(demo_settings, name, current_stock, target_stock):
    run()
    product = Product.objects.get(name=name)
    difference = current_stock - product.stock
    if difference > 0:
        product.add_stock(difference)
    elif difference < 0:
        product.reduce_stock(-difference)
    product.price = "50.00"
    product.save(update_fields=["price", "update_date"])
    before_ids = list(product.stock_movements.values_list("pk", flat=True))
    run(reset=True)
    product.refresh_from_db()
    assert product.stock == target_stock
    entry = next(item for item in read_seed("catalog")["products"] if item["name"] == name)
    assert str(product.price) == entry["price"]
    adjustments = product.stock_movements.exclude(pk__in=before_ids)
    if current_stock == target_stock:
        assert not adjustments.exists()
    else:
        movement = adjustments.get()
        assert movement.quantity_change == target_stock - current_stock
        assert movement.stock_after == target_stock
        assert movement.reason == StockMovement.Reason.ADJUSTMENT
        assert movement.order_id is None
        assert movement.actor_id is None
    assert sum(product.stock_movements.values_list("quantity_change", flat=True)) == product.stock
    count = StockMovement.objects.count()
    run(reset=True)
    assert StockMovement.objects.count() == count


@pytest.mark.parametrize("status", ["PENDING", "PAID", "SHIPPED", "DELIVERED", "CANCELLED"])
def test_reset_rejects_any_order_detail_even_without_stock_delta(demo_settings, status):
    run()
    user = User.objects.get(username="demo_visitante")
    product = Product.objects.get(name="DEMO - Stock bajo")
    order = Order.objects.create(person=user.person, created_by=user, status=status)
    detail = DetailOrder.objects.create(
        order=order, product=product, quantity=1, price_at_purchase=product.price,
    )
    before_movements = list(StockMovement.objects.values())
    with pytest.raises(CommandError, match="pedidos, reservas o historial"):
        run(reset=True)
    product.refresh_from_db()
    assert product.stock == 3
    assert DetailOrder.objects.filter(pk=detail.pk).exists()
    assert list(StockMovement.objects.values()) == before_movements


@pytest.mark.parametrize("reason,linked_order", [
    (StockMovement.Reason.ADJUSTMENT, True),
    (StockMovement.Reason.RESERVATION, False),
    (StockMovement.Reason.RELEASE, False),
])
def test_reset_rejects_order_or_reservation_movement_without_order_details(demo_settings, reason, linked_order):
    run()
    product = Product.objects.get(name="DEMO - Stock bajo")
    if reason == StockMovement.Reason.RELEASE:
        product.add_stock(1, reason=reason)
    else:
        product.reduce_stock(1, reason=reason)
    if linked_order:
        user = User.objects.get(username="demo_visitante")
        order = Order.objects.create(person=user.person, created_by=user)
        # Legacy evidence can refer to an order even if no detail line remains.
        movement = product.stock_movements.latest("pk")
        movement.order = order
        movement.save(update_fields=["order"])
    before_stock = product.stock
    before_movements = list(StockMovement.objects.values())
    assert not product.order_details.exists()
    with pytest.raises(CommandError, match="pedidos, reservas o historial"):
        run(reset=True)
    product.refresh_from_db()
    assert product.stock == before_stock
    assert list(StockMovement.objects.values()) == before_movements


def test_reserved_catalog_is_unchanged_without_reset_and_rolls_back_failed_reset(demo_settings):
    run()
    user = User.objects.get(username="demo_visitante")
    user.set_password("Keep-This-Password!")
    user.save()
    token = Token.objects.create(user=user)
    first = Product.objects.get(name="DEMO - Camiseta")
    first.reduce_stock(2)
    first.price = "100.00"
    first.save(update_fields=["price", "update_date"])
    reserved = Product.objects.get(name="DEMO - Stock bajo")
    order, created = OrderService.create_order(
        user=user, items=[{"product": reserved, "quantity": 1}], idempotency_key="demo-reset-reservation",
    )
    assert created
    before_products = list(Product.objects.values())
    before_movements = list(StockMovement.objects.values())
    before_details = list(DetailOrder.objects.values())
    before_order = Order.objects.values().get(pk=order.pk)
    run()
    assert list(Product.objects.values()) == before_products
    assert list(StockMovement.objects.values()) == before_movements
    with pytest.raises(CommandError, match="pedidos, reservas o historial"):
        run(reset=True)
    # The first product and demo accounts were reset before encountering the reservation.
    assert list(Product.objects.values()) == before_products
    assert list(StockMovement.objects.values()) == before_movements
    assert list(DetailOrder.objects.values()) == before_details
    assert Order.objects.values().get(pk=order.pk) == before_order
    user.refresh_from_db()
    assert user.check_password("Keep-This-Password!")
    assert Token.objects.filter(key=token.key).exists()


@pytest.mark.parametrize("reset", [False, True])
def test_never_overwrites_foreign_account_even_with_demo_username(demo_settings, reset):
    other = User.objects.create_user(username="demo_admin", email="real@example.invalid", password="Real-Password!")
    with pytest.raises(CommandError, match="no pertenece"):
        run(reset=reset)
    other.refresh_from_db()
    assert other.check_password("Real-Password!")
    assert not other.groups.exists()
    assert not Person.objects.filter(user=other).exists()


def test_staff_is_explicit_and_never_superuser(demo_settings):
    run(staff=True)
    admin = User.objects.get(username="demo_admin")
    assert admin.is_staff
    assert not admin.is_superuser
    assert admin.groups.filter(name="Administrador").exists()
    assert not User.objects.get(username="demo_visitante").is_staff


def test_create_test_users_does_not_create_catalog_or_print_tokens(demo_settings):
    output = run("create_test_users")
    assert User.objects.filter(username__startswith="demo_").count() == 2
    assert not Product.objects.exists()
    assert not Token.objects.exists()
    assert read_seed("users")["development_only_password"] not in output


def test_demo_roles_really_authenticate_and_enforce_admin_permissions(demo_settings):
    run()
    client = APIClient()
    for username, expected in (("demo_admin", 200), ("demo_visitante", 403)):
        login = client.post(
            "/api/login/", {"username": username, "password": read_seed("users")["development_only_password"]},
            format="json",
        )
        assert login.status_code == 200
        response = client.get("/api/product/low_stock/", HTTP_AUTHORIZATION=f"Bearer {login.data['token']}")
        assert response.status_code == expected


def test_location_lookup_does_not_assume_id_one(demo_settings):
    # The geo migration already occupies low IDs with other cities.
    run("create_test_users")
    city = User.objects.get(username="demo_visitante").person.city
    assert city.name == "CABA"
    assert city.pk != 1


def test_duplicate_natural_key_fails_without_partial_writes(demo_settings):
    data = read_seed("location")
    Country.objects.create(name=data["country"])
    with pytest.raises(CommandError, match="Clave natural duplicada"):
        run()
    assert not User.objects.filter(username__startswith="demo_").exists()


def test_foreign_product_collision_rolls_back_seed(demo_settings):
    country = Country.objects.create(name="Other country")
    province = Province.objects.create(name="Other province", country=country)
    City.objects.create(name="Other city", province=province)
    color = Color.objects.create(title="Real color")
    size = Size.objects.create(title="Real size")
    product = Product.objects.create(name="DEMO - Camiseta", stock=42, price="75.00", color=color, size=size)
    with pytest.raises(CommandError, match="colisiona"):
        run(reset=True)
    product.refresh_from_db()
    assert product.stock == 42
    assert not User.objects.filter(username__startswith="demo_").exists()

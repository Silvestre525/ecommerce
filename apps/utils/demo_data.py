import json
from decimal import Decimal
from pathlib import Path

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.exceptions import MultipleObjectsReturned
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import transaction
from django.db.models import Q
from rest_framework.authtoken.models import Token

from apps.category.models import Category
from apps.color.models import Color
from apps.geo.models import City, Country, Province
from apps.person.models import Person
from apps.product.models import Product, StockMovement
from apps.size.models import Size
from apps.suppliers.models import Suppliers


SEEDS_DIR = Path(__file__).resolve().parents[2] / "seeds"


def ensure_demo_environment():
    if (
        getattr(settings, "APP_ENV", None) not in {"development", "test"}
        or not getattr(settings, "ALLOW_DEMO_DATA", False)
    ):
        raise CommandError(
            "Datos demo requieren APP_ENV=development/test y ALLOW_DEMO_DATA=True explícito."
        )


def read_seed(name):
    with (SEEDS_DIR / f"{name}.json").open(encoding="utf-8") as source:
        return json.load(source)


def natural_get_or_create(model, defaults=None, **key):
    try:
        return model.objects.get_or_create(defaults=defaults or {}, **key)
    except MultipleObjectsReturned:
        raise CommandError(f"Clave natural duplicada para {model.__name__}: {key}. No se modificaron datos.")


def load_location():
    data = read_seed("location")
    country, _ = natural_get_or_create(Country, name=data["country"])
    province, _ = natural_get_or_create(Province, name=data["province"], country=country)
    city, _ = natural_get_or_create(City, name=data["city"], province=province)
    return city


def load_users(city, *, reset=False, staff=False):
    User = get_user_model()
    data = read_seed("users")
    for entry in data["users"]:
        if not entry["username"].startswith("demo_"):
            raise CommandError("Los usuarios seed deben usar el prefijo demo_.")
        user, created = natural_get_or_create(
            User,
            username=entry["username"],
            defaults={"email": entry["email"]},
        )
        if not created:
            owned = (
                not user.is_superuser
                and user.email == entry["email"]
                and Person.objects.filter(user=user, dni=entry["person"]["dni"]).exists()
            )
            if not owned:
                raise CommandError(f"La cuenta {entry['username']} no pertenece al seed; no se modificará.")
            if not reset:
                continue
        user.set_password(data["development_only_password"])
        user.is_superuser = False
        user.is_staff = staff and entry["group"] == "Administrador"
        user.is_active = True
        user.save()
        user.groups.set([Group.objects.get(name=entry["group"])])
        Person.objects.update_or_create(
            user=user, defaults={**entry["person"], "city": city}
        )
        if reset:
            Token.objects.filter(user=user).delete()


def load_catalog(city, *, reset=False):
    data = read_seed("catalog")
    colors = {title: natural_get_or_create(Color, title=title)[0] for title in data["colors"]}
    sizes = {title: natural_get_or_create(Size, title=title)[0] for title in data["sizes"]}
    categories = {}
    for entry in data["categories"]:
        category, _ = natural_get_or_create(
            Category, name=entry["name"], defaults={"description": entry["description"]}
        )
        categories[entry["name"]] = category
    suppliers = {}
    for entry in data["suppliers"]:
        supplier, _ = natural_get_or_create(
            Suppliers,
            company_name=entry["company_name"],
            defaults={**{key: value for key, value in entry.items() if key != "company_name"}, "city": city},
        )
        if supplier.contact_email != entry["contact_email"]:
            raise CommandError("El proveedor demo colisiona con un proveedor ajeno.")
        suppliers[entry["company_name"]] = supplier
    for entry in data["products"]:
        if Decimal(entry["price"]) <= 0 or entry["stock"] < 0:
            raise CommandError("Precio o stock seed inválido.")
        values = {
            "price": Decimal(entry["price"]),
            "stock": entry["stock"],
            "is_active": entry["is_active"],
            "color": colors[entry["color"]],
            "size": sizes[entry["size"]],
        }
        product, created = natural_get_or_create(Product, name=entry["name"], defaults=values)
        if not created:
            if reset:
                product = Product.objects.select_for_update().get(pk=product.pk)
            owned = (
                product.color_id == colors[entry["color"]].pk
                and product.size_id == sizes[entry["size"]].pk
                and product.suppliers.filter(pk__in=[suppliers[name].pk for name in entry["suppliers"]]).exists()
            )
            if not owned:
                raise CommandError(f"El producto {entry['name']} colisiona con datos ajenos.")
            if not reset:
                continue
            if product.order_details.exists() or product.stock_movements.filter(
                Q(order__isnull=False)
                | Q(reason__in=[StockMovement.Reason.RESERVATION, StockMovement.Reason.RELEASE])
            ).exists():
                raise CommandError(
                    f"No se puede resetear {entry['name']}: tiene pedidos, reservas o historial asociado."
                )
            delta = entry["stock"] - product.stock
            if delta > 0:
                product.add_stock(delta)
            elif delta < 0:
                product.reduce_stock(-delta)
            update_fields = [key for key in values if key != "stock"]
            for key in update_fields:
                setattr(product, key, values[key])
            product.save(update_fields=[*update_fields, "update_date"])
        product.categories.set([categories[name] for name in entry["categories"]])
        product.suppliers.set([suppliers[name] for name in entry["suppliers"]])


def load_demo_data(*, reset=False, staff=False, users_only=False, stdout=None):
    ensure_demo_environment()
    with transaction.atomic():
        call_command("init_groups", stdout=stdout)
        city = load_location()
        load_users(city, reset=reset, staff=staff)
        if not users_only:
            load_catalog(city, reset=reset)

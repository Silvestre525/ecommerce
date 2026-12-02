import pytest
from django.contrib import admin
from django.contrib.auth.models import Group, Permission
from django.core.exceptions import PermissionDenied
from django.test import RequestFactory
from django.urls import reverse
from rest_framework.test import APIClient

from apps.color.models import Color
from apps.product.models import Product, StockMovement
from apps.size.models import Size

pytestmark = pytest.mark.django_db


@pytest.fixture
def product():
    return Product.objects.create(
        name="Solo lectura", stock=10, price="12.50",
        color=Color.objects.create(title="Prueba"), size=Size.objects.create(title="Prueba"),
    )


@pytest.mark.parametrize("model", [Product, StockMovement])
def test_admin_is_read_only_even_for_superusers(admin_user, product, model):
    model_admin = admin.site.get_model_admin(model)
    obj = product if model is Product else product.stock_movements.get()
    request = RequestFactory().get("/admin/")
    request.user = admin_user
    assert model_admin.has_view_permission(request, obj)
    assert not model_admin.has_add_permission(request)
    assert not model_admin.has_change_permission(request, obj)
    assert not model_admin.has_delete_permission(request, obj)
    assert not model_admin.get_actions(request)
    expected = {field.name for field in (*model._meta.fields, *model._meta.many_to_many)}
    assert set(model_admin.get_readonly_fields(request, obj)) == expected


@pytest.mark.parametrize("model", [Product, StockMovement])
def test_admin_displays_existing_objects_without_editable_fields(admin_client, product, model):
    obj = product if model is Product else product.stock_movements.get()
    response = admin_client.get(reverse(f"admin:product_{model._meta.model_name}_change", args=[obj.pk]))
    assert response.status_code == 200
    assert not response.context["adminform"].form.fields
    assert not response.context["has_change_permission"]
    assert not response.context["has_delete_permission"]
    assert not response.context["has_add_permission"]


@pytest.mark.parametrize("model", [Product, StockMovement])
@pytest.mark.parametrize("operation", ["add", "change", "delete"])
def test_admin_rejects_direct_write_posts(admin_client, product, model, operation):
    obj = product if model is Product else product.stock_movements.get()
    name = f"admin:product_{model._meta.model_name}_{operation}"
    url = reverse(name) if operation == "add" else reverse(name, args=[obj.pk])
    response = admin_client.post(url, {
        "name": "Intento de edición", "stock": 999, "quantity_change": 999,
        "stock_after": 999, "reason": "adjustment", "post": "yes", "_save": "Guardar",
    })
    assert response.status_code == 403
    product.refresh_from_db()
    assert (product.name, product.stock) == ("Solo lectura", 10)
    assert product.stock_movements.count() == 1
    movement = product.stock_movements.get()
    assert (movement.quantity_change, movement.stock_after, movement.reason) == (10, 10, "initial")


@pytest.mark.parametrize("model", [Product, StockMovement])
def test_admin_has_no_bulk_delete_action(admin_client, product, model):
    obj = product if model is Product else product.stock_movements.get()
    response = admin_client.post(reverse(f"admin:product_{model._meta.model_name}_changelist"), {
        "action": "delete_selected", "_selected_action": [obj.pk], "post": "yes",
    })
    assert response.status_code == 200
    assert model.objects.filter(pk=obj.pk).exists()
    assert not response.context["action_form"]


@pytest.mark.parametrize("model", [Product, StockMovement])
@pytest.mark.parametrize("permission", [None, "view", "change"])
def test_read_access_uses_standard_django_permissions(client, django_user_model, product, model, permission):
    user = django_user_model.objects.create_user(username="catalog-staff", is_staff=True)
    if permission:
        user.user_permissions.add(Permission.objects.get(
            content_type__app_label="product", codename=f"{permission}_{model._meta.model_name}",
        ))
    client.force_login(user)
    obj = product if model is Product else product.stock_movements.get()
    response = client.get(reverse(f"admin:product_{model._meta.model_name}_change", args=[obj.pk]))
    assert response.status_code == (200 if permission else 403)


def test_admin_hooks_cannot_restore_stale_stock_or_edit_audit(admin_user, product):
    request = RequestFactory().post("/admin/")
    request.user = admin_user
    stale = Product.objects.get(pk=product.pk)
    product.reduce_stock(3)
    for obj in [stale, product.stock_movements.last()]:
        model_admin = admin.site.get_model_admin(type(obj))
        for change in [False, True]:
            with pytest.raises(PermissionDenied):
                model_admin.save_model(request, obj, form=None, change=change)
        with pytest.raises(PermissionDenied):
            model_admin.delete_model(request, obj)
        with pytest.raises(PermissionDenied):
            model_admin.delete_queryset(request, type(obj).objects.filter(pk=obj.pk))
    product.refresh_from_db()
    assert product.stock == 7
    assert product.stock_movements.count() == 2
    assert product.stock_movements.last().stock_after == 7


def test_product_writes_remain_available_via_audited_api(admin_user, product):
    group, _ = Group.objects.get_or_create(name="Administrador")
    admin_user.groups.add(group)
    client = APIClient()
    client.force_authenticate(admin_user)
    response = client.post(reverse("product-list"), {
        "name": "Alta por API", "stock": 4, "price": "9.50",
        "color": product.color_id, "size": product.size_id,
    }, format="json")
    assert response.status_code == 201, response.data
    created = Product.objects.get(pk=response.data["id"])
    assert created.stock_movements.get().reason == "initial"
    rejected = client.patch(reverse("product-detail", args=[created.pk]), {"stock": 100}, format="json")
    assert rejected.status_code == 400
    adjusted = client.patch(reverse("product-update-stock", args=[created.pk]), {"action": "reduce", "quantity": 2}, format="json")
    assert adjusted.status_code == 200, adjusted.data
    created.refresh_from_db()
    assert created.stock == 2
    assert created.stock_movements.count() == 2
    movement = created.stock_movements.last()
    assert (movement.quantity_change, movement.stock_after, movement.actor_id) == (-2, 2, admin_user.pk)

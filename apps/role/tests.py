import importlib
from io import StringIO

import pytest
from django.apps import apps
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.core.management import call_command
from django.db import connection


@pytest.mark.django_db
def test_init_groups_removes_legacy_private_model_permissions_and_is_idempotent():
    visitor, _ = Group.objects.get_or_create(name="Visitante")
    person_permission = Permission.objects.get(content_type__app_label="person", codename="view_person")
    supplier_permission = Permission.objects.get(content_type__app_label="suppliers", codename="view_suppliers")
    visitor.permissions.add(person_permission, supplier_permission)
    user = get_user_model().objects.create_user(username="visitor_permissions")
    user.groups.add(visitor)
    for _ in range(2):
        call_command("init_groups", stdout=StringIO())
    assert not visitor.permissions.filter(pk=person_permission.pk).exists()
    assert not user.has_perm("person.view_person")
    assert not visitor.permissions.filter(pk=supplier_permission.pk).exists()
    assert not user.has_perm("suppliers.view_suppliers")
    assert user.has_perm("product.view_product")
    assert user.has_perm("category.view_category")
    admin = Group.objects.get(name="Administrador")
    assert admin.permissions.filter(pk=person_permission.pk).exists()
    assert set(admin.permissions.filter(content_type__app_label="suppliers").values_list("codename", flat=True)) == {
        "add_suppliers", "change_suppliers", "delete_suppliers", "view_suppliers",
    }
    assert user.groups.filter(pk=visitor.pk).exists()


@pytest.mark.django_db(transaction=True)
def test_data_migration_removes_existing_permission():
    visitor, _ = Group.objects.get_or_create(name="Visitante")
    permission = Permission.objects.get(content_type__app_label="person", codename="view_person")
    visitor.permissions.add(permission)
    migration = importlib.import_module("apps.role.migrations.0003_remove_visitor_person_permission")
    with connection.schema_editor() as editor:
        migration.remove_person_permission(apps, editor)
    assert not visitor.permissions.filter(pk=permission.pk).exists()


@pytest.mark.django_db(transaction=True)
def test_supplier_data_migration_removes_only_visitor_permission_and_is_idempotent():
    visitor, _ = Group.objects.get_or_create(name="Visitante")
    admin, _ = Group.objects.get_or_create(name="Administrador")
    supplier_permission = Permission.objects.get(content_type__app_label="suppliers", codename="view_suppliers")
    product_permission = Permission.objects.get(content_type__app_label="product", codename="view_product")
    category_permission = Permission.objects.get(content_type__app_label="category", codename="view_category")
    visitor.permissions.add(supplier_permission, product_permission, category_permission)
    admin.permissions.add(supplier_permission)
    user = get_user_model().objects.create_user(username="supplier_visitor_permissions")
    user.groups.add(visitor)
    migration = importlib.import_module("apps.role.migrations.0004_remove_visitor_supplier_permission")
    with connection.schema_editor() as editor:
        for _ in range(2):
            migration.remove_supplier_permission(apps, editor)
    assert not visitor.permissions.filter(pk=supplier_permission.pk).exists()
    assert not user.has_perm("suppliers.view_suppliers")
    assert user.has_perm("product.view_product")
    assert user.has_perm("category.view_category")
    assert admin.permissions.filter(pk=supplier_permission.pk).exists()
    assert user.groups.filter(pk=visitor.pk).exists()

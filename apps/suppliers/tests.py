import pytest
from django.db.models.deletion import ProtectedError

from apps.geo.models import City, Country, Province
from .models import Suppliers
from .serializers import suppliersSerializer

pytestmark = pytest.mark.django_db


def test_supplier_timestamps_active_manager_and_city_protection():
    country = Country.objects.create(name="Prueba")
    province = Province.objects.create(name="Prueba", country=country)
    city = City.objects.create(name="Prueba", province=province)
    supplier = Suppliers.objects.create(
        company_name="Proveedor", contact_person="Contacto", contact_email="contacto@example.com",
        adress="Calle 123", city=city,
    )
    assert supplier.creation_date and supplier.update_date
    assert Suppliers.objects.active().filter(pk=supplier.pk).exists()
    data = suppliersSerializer(supplier).data
    assert data["creation_date"] and data["update_date"]
    supplier.is_active = False
    supplier.save(update_fields=["is_active", "update_date"])
    assert not Suppliers.objects.active().filter(pk=supplier.pk).exists()
    with pytest.raises(ProtectedError):
        city.delete()


@pytest.mark.parametrize("role,status_code", [("Administrador", 200), ("Visitante", 403), (None, 403)])
@pytest.mark.parametrize("detail", [False, True])
def test_supplier_contact_data_is_admin_only(django_user_model, role, status_code, detail):
    from django.contrib.auth.models import Group
    from django.urls import reverse
    from rest_framework.test import APIClient

    country = Country.objects.create(name="Prueba")
    province = Province.objects.create(name="Prueba", country=country)
    city = City.objects.create(name="Prueba", province=province)
    supplier = Suppliers.objects.create(
        company_name="Privado", contact_person="Contacto privado",
        contact_email="privado@example.com", adress="Dirección privada", city=city,
    )
    client = APIClient()
    if role:
        user = django_user_model.objects.create_user(username=role)
        group, _ = Group.objects.get_or_create(name=role)
        user.groups.add(group)
        client.force_authenticate(user)
    url = reverse("suppliers_detail", args=[supplier.pk]) if detail else reverse("suppliers_list_create")
    response = client.get(url)
    if role is None:
        assert response.status_code in [401, 403]
    else:
        assert response.status_code == status_code, response.data
    if response.status_code == 200:
        data = response.data if detail else response.data["results"][0]
        assert data["contact_email"] == "privado@example.com"
    else:
        assert "privado@example.com" not in str(response.data)
        assert "Dirección privada" not in str(response.data)

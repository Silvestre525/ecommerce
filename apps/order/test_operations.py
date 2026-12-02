import json
from io import StringIO

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError

from .models import Order
from .tests import create_order, make_checkout_data


@pytest.mark.django_db
def test_legacy_audit_is_readonly_and_excludes_new_orders():
    data = make_checkout_data()
    new = create_order(data)
    legacy = Order.objects.create(person=data.person, total="12.00", legacy_incomplete=True)
    before = list(Order.objects.order_by("pk").values())
    output = StringIO()
    call_command("audit_legacy_orders", stdout=output)
    report = json.loads(output.getvalue())
    assert report["legacy_orders"] == 1
    assert report["sample"][0]["pk"] == legacy.pk
    assert report["sample"][0]["line_count"] == 0
    assert new.pk not in [row["pk"] for row in report["sample"]]
    assert list(Order.objects.order_by("pk").values()) == before
    with pytest.raises(CommandError, match="pendientes de auditoría"):
        call_command("audit_legacy_orders", fail_on_legacy=True, stdout=StringIO())
    assert list(Order.objects.order_by("pk").values()) == before


@pytest.mark.django_db
def test_legacy_audit_succeeds_when_database_has_no_legacy():
    output = StringIO()
    call_command("audit_legacy_orders", fail_on_legacy=True, stdout=output)
    assert json.loads(output.getvalue())["legacy_orders"] == 0


@pytest.mark.django_db
@pytest.mark.parametrize("limit", [0, -1, 1001])
def test_legacy_audit_rejects_unbounded_samples(limit):
    with pytest.raises(CommandError, match="--limit"):
        call_command("audit_legacy_orders", limit=limit, stdout=StringIO())

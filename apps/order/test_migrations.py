"""Historical backups and audit migrations, exclusively in the runner's test DB."""

import json
import os
import stat
from contextlib import contextmanager
from decimal import Decimal
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory

from django.conf import settings
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.db.migrations.loader import MigrationLoader
from django.test import TransactionTestCase

from apps.product.models import Product, StockMovement

from . import tests as fixtures
from .models import DetailOrder, NotificationOutbox, Order, OrderEvent, Payment


class LegacyOrderLinksExportTests(TransactionTestCase):
    def setUp(self):
        self.data = fixtures.make_checkout_data()
        temporary = TemporaryDirectory(prefix="legacy-order-export-")
        self.addCleanup(temporary.cleanup)
        self.output = Path(temporary.name) / "links.json"
        historical = MigrationLoader(connection).project_state([("product", "0007_alter_product_img")])
        product = historical.apps.get_model("product", "Product")
        self.through = product._meta.get_field("order").remote_field.through

    @contextmanager
    def historical_source(self):
        # Only restore the removed join table, not historical Product/Order models.
        # TransactionTestCase permits SQLite schema_editor's FK checks to be disabled.
        self.assertNotIn(self.through._meta.db_table, connection.introspection.table_names())
        with connection.schema_editor() as editor:
            editor.create_model(self.through)
        try:
            yield self.through
        finally:
            with connection.schema_editor() as editor:
                editor.delete_model(self.through)

    def export(self):
        stdout = StringIO()
        call_command("export_legacy_order_links", output=str(self.output), stdout=stdout)
        return stdout.getvalue()

    def test_exports_actual_historical_links_without_inventing_financial_data(self):
        second_product = fixtures.new_product(self.data)
        first_order = Order.objects.create(person=self.data.person, total=Decimal("123.45"))
        second_order = Order.objects.create(person=self.data.person, total=Decimal("0.00"))
        unlinked_order = Order.objects.create(person=self.data.person)
        unlinked_product = fixtures.new_product(self.data, name="Sin asociaciones")
        expected = sorted([
            (second_order.pk, second_product.pk),
            (first_order.pk, second_product.pk),
            (second_order.pk, self.data.product.pk),
        ])
        stocks_before = list(Product.objects.order_by("pk").values_list("pk", "stock", "price"))
        movements_before = list(StockMovement.objects.order_by("pk").values())
        with self.historical_source() as through:
            # Deliberately insert in a different order from the required export ordering.
            for order_id, product_id in reversed(expected):
                through.objects.create(order_id=order_id, product_id=product_id)
            stdout = self.export()
            document = json.loads(self.output.read_text(encoding="utf-8"))
            self.assertEqual(through.objects.count(), 3)
        self.assertEqual(set(document), {"schema", "source_table", "warning", "links"})
        self.assertEqual(document["schema"], "legacy-order-product-links-v1")
        self.assertEqual(document["source_table"], self.through._meta.db_table)
        self.assertEqual(document["links"], [
            {"order_id": order_id, "product_id": product_id} for order_id, product_id in expected
        ])
        for link in document["links"]:
            self.assertEqual(set(link), {"order_id", "product_id"})
            self.assertNotEqual(link["order_id"], unlinked_order.pk)
            self.assertNotEqual(link["product_id"], unlinked_product.pk)
        self.assertIn("cantidad", document["warning"])
        self.assertIn("precio", document["warning"])
        self.assertIn("Asociaciones exportadas: 3", stdout)
        self.assertEqual(list(Product.objects.order_by("pk").values_list("pk", "stock", "price")), stocks_before)
        self.assertEqual(list(StockMovement.objects.order_by("pk").values()), movements_before)
        self.assertEqual(Order.objects.get(pk=first_order.pk).total, Decimal("123.45"))
        self.assertEqual(Order.objects.get(pk=second_order.pk).total, Decimal("0.00"))
        for model in (DetailOrder, Payment, OrderEvent, NotificationOutbox):
            self.assertFalse(model.objects.exists())

    def test_missing_historical_table_refuses_to_fabricate_an_export(self):
        self.assertNotIn(self.through._meta.db_table, connection.introspection.table_names())
        with self.assertRaisesMessage(CommandError, "tabla M2M histórica ya no existe"):
            self.export()
        self.assertFalse(self.output.exists())

    def test_existing_destination_is_never_overwritten(self):
        original = b"irreplaceable backup\x00\xff\n"
        self.output.write_bytes(original)
        self.output.chmod(0o640)
        before = self.output.stat()
        order = Order.objects.create(person=self.data.person)
        with self.historical_source() as through:
            through.objects.create(order_id=order.pk, product_id=self.data.product.pk)
            with self.assertRaisesMessage(CommandError, "No se pudo crear el archivo de exportación"):
                self.export()
            self.assertEqual(through.objects.count(), 1)
        after = self.output.stat()
        self.assertEqual(self.output.read_bytes(), original)
        self.assertEqual(after.st_ino, before.st_ino)
        self.assertEqual(after.st_mtime_ns, before.st_mtime_ns)
        self.assertEqual(stat.S_IMODE(after.st_mode), 0o640)

    def test_new_backup_is_private_even_with_permissive_umask(self):
        with self.historical_source():
            previous_umask = os.umask(0)
            try:
                self.export()
            finally:
                os.umask(previous_umask)
        self.assertEqual(stat.S_IMODE(self.output.stat().st_mode), 0o600)
        self.assertEqual(json.loads(self.output.read_text(encoding="utf-8"))["links"], [])


class CheckoutIntegrityMigrationTests(TransactionTestCase):
    def test_0005_flags_all_existing_orders_but_not_new_orders_without_fabricating_audit(self):
        executor = MigrationExecutor(connection)
        latest = executor.loader.graph.leaf_nodes()
        before = [
            ("order", "0004_order_status_detailorder"),
            ("product", "0009_product_integrity_constraints"),
        ]
        after = [("order", "0005_checkout_integrity")]
        try:
            # This also unapplies dependent billing/StockMovement migrations before
            # touching Order's schema. Never use current model save/delete methods here.
            executor.migrate(before)
            old = executor.loader.project_state(before).apps
            auth_app, auth_model = settings.AUTH_USER_MODEL.split(".", 1)
            user = old.get_model(auth_app, auth_model).objects.create(username="legacy_checkout_user")
            country = old.get_model("geo", "Country").objects.create(name="Legacy country")
            province = old.get_model("geo", "Province").objects.create(name="Legacy province", country=country)
            city = old.get_model("geo", "City").objects.create(name="Legacy city", province=province)
            person = old.get_model("person", "Person").objects.create(
                user=user, name="Legacy", last_name="Customer", dni="LEGACY-TEST", city=city,
            )
            color = old.get_model("color", "Color").objects.create(title="Legacy color")
            size = old.get_model("size", "Size").objects.create(title="Legacy size")
            product = old.get_model("product", "Product").objects.create(
                name="Legacy product", stock=17, price=Decimal("88.00"), color=color, size=size,
            )
            old_order = old.get_model("order", "Order")
            orders = [old_order.objects.create(person=person, status=status, total=Decimal("28.50"))
                      for status in ("PENDING", "PAID", "SHIPPED", "DELIVERED", "CANCELLED")]
            old.get_model("order", "DetailOrder").objects.create(
                order=orders[0], product=product, quantity=2, price_at_purchase=Decimal("14.25"),
            )
            values_before = list(old_order.objects.order_by("pk").values_list(
                "pk", "person_id", "status", "total", "creation_date",
            ))

            executor = MigrationExecutor(connection)
            executor.migrate(after)
            migrated = executor.loader.project_state(after).apps
            migrated_order = migrated.get_model("order", "Order")
            self.assertEqual(list(migrated_order.objects.order_by("pk").values_list(
                "pk", "person_id", "status", "total", "creation_date",
            )), values_before)
            self.assertEqual(migrated_order.objects.filter(legacy_incomplete=True).count(), 5)
            for order in migrated_order.objects.all():
                self.assertTrue(order.legacy_incomplete)
                self.assertEqual(order.currency, "ARS")
                self.assertIsNone(order.created_by_id)
                self.assertEqual(order.idempotency_key, "")
                self.assertEqual(order.request_fingerprint, "")
                self.assertEqual(order.customer_snapshot, {})
                self.assertEqual(order.shipping_address, {})
                self.assertIsNone(order.expires_at)
                self.assertIsNone(order.inventory_released_at)
            line = migrated.get_model("order", "DetailOrder").objects.get()
            self.assertEqual(line.quantity, 2)
            self.assertEqual(line.price_at_purchase, Decimal("14.25"))
            self.assertEqual(line.product_name_at_purchase, "")
            self.assertEqual(line.product_snapshot, {})
            self.assertEqual(migrated.get_model("product", "Product").objects.get(pk=product.pk).stock, 17)
            for name in ("Payment", "OrderEvent", "NotificationOutbox"):
                self.assertFalse(migrated.get_model("order", name).objects.exists())
            new = migrated_order.objects.create(person_id=person.pk)
            self.assertFalse(new.legacy_incomplete)
            new_id = new.pk
        finally:
            # Restore every latest leaf, including product.0010, even on failed assertions.
            MigrationExecutor(connection).migrate(latest)

        self.assertFalse(MigrationExecutor(connection).migration_plan(latest))
        self.assertFalse(Order.objects.get(pk=new_id).legacy_incomplete)
        self.assertEqual(Order.objects.filter(legacy_incomplete=True).count(), 5)
        self.assertFalse(StockMovement.objects.exists())

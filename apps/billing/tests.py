import json
from dataclasses import replace
from datetime import date
from decimal import Decimal
from io import StringIO
from types import SimpleNamespace
from unittest.mock import Mock, patch

from django.contrib import admin
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.exceptions import PermissionDenied
from django.core.management import call_command
from django.db import IntegrityError, close_old_connections, transaction
from django.db.models.deletion import ProtectedError
from django.test import SimpleTestCase, TransactionTestCase, override_settings, skipUnlessDBFeature

from apps.geo.models import City, Country, Province
from apps.order.models import Order
from apps.person.models import Person

from .gateways import AfipGateway, AuthorizedVoucher, DefinitiveRejection
from .models import FiscalSequence, Invoice
from .serializers import InvoiceSerializer
from .services import (
    BillingDisabled, BillingError, ReconciliationRequired, SequenceBlocked,
    emitir_factura_para_orden, reconciliar_factura,
)


class FakeGateway:
    def __init__(self):
        self.last = 0
        self.sent = []
        self.lookups = []
        self.vouchers = {}
        self.error = None
        self.last_error = None
        self.mutate = lambda voucher: voucher

    def check_ready(self):
        pass

    def get_last_voucher(self, point_of_sale, voucher_type):
        if self.last_error:
            raise self.last_error
        return self.last

    def issue(self, request):
        self.sent.append(request)
        if self.error:
            raise self.error
        voucher = self.authorized(request)
        self.vouchers[request.number] = voucher
        self.last = request.number
        return self.mutate(voucher)

    def get_voucher_info(self, point_of_sale, voucher_type, number):
        self.lookups.append(number)
        return self.vouchers.get(number)

    @staticmethod
    def authorized(request):
        return AuthorizedVoucher(
            issuer_cuit=request.issuer_cuit, environment=request.environment,
            point_of_sale=request.point_of_sale, voucher_type=request.voucher_type,
            number=request.number, document_type=request.document_type,
            document_number=request.document_number, total=request.total,
            currency=request.currency, cae="12345678901234",
            cae_expiration=date(2030, 1, 1),
        )


class ConfigurationTests(SimpleTestCase):
    def setUp(self):
        self.actor = self.make_actor()

    def make_actor(
        self, *, is_authenticated=True, is_active=True, is_staff=True,
        is_superuser=False, administrator=True,
    ):
        groups = Mock()
        groups.filter.return_value.exists.return_value = administrator
        return SimpleNamespace(
            is_authenticated=is_authenticated, is_active=is_active,
            is_staff=is_staff, is_superuser=is_superuser, groups=groups,
        )

    def assert_billing_denied(self, actor):
        gateway = Mock()
        for operation in (emitir_factura_para_orden, reconciliar_factura):
            with self.subTest(operation=operation.__name__), self.assertRaises(PermissionDenied):
                operation(1, actor=actor, gateway=gateway)
        self.assertEqual(gateway.mock_calls, [])

    @override_settings(AFIP_ENABLED=False)
    def test_disabled_without_sdk_or_database_access(self):
        gateway = Mock()
        with self.assertRaises(BillingDisabled):
            emitir_factura_para_orden(1, actor=self.actor, gateway=gateway)
        gateway.check_ready.assert_not_called()
        gateway.issue.assert_not_called()
        self.actor.groups.filter.assert_called_once_with(name="Administrador")

    @override_settings(AFIP_ENABLED="false")
    def test_string_is_not_an_enable_flag(self):
        with self.assertRaises(BillingDisabled):
            emitir_factura_para_orden(1, actor=self.actor)

    @override_settings(AFIP_ENABLED=True, APP_ENV="production", AFIP_PRODUCTION=False)
    def test_production_requires_extra_gates(self):
        with self.assertRaises(BillingDisabled):
            emitir_factura_para_orden(1, actor=self.actor)

    @override_settings(AFIP_ENABLED=True, APP_ENV="test", AFIP_PRODUCTION=True, AFIP_PRODUCTION_ENABLED=True)
    def test_production_gateway_cannot_run_in_test_environment(self):
        with self.assertRaises(BillingDisabled):
            emitir_factura_para_orden(1, actor=self.actor)

    def test_no_anonymous_or_non_staff_emission(self):
        for actor in (
            None, self.make_actor(is_authenticated=False),
            self.make_actor(is_staff=False, administrator=False),
        ):
            with self.subTest(actor=actor):
                self.assert_billing_denied(actor)

    def test_staff_without_administrator_group_is_denied(self):
        self.assert_billing_denied(self.make_actor(administrator=False))

    def test_administrator_or_superuser_without_staff_is_denied(self):
        for is_superuser in (False, True):
            with self.subTest(is_superuser=is_superuser):
                self.assert_billing_denied(self.make_actor(is_staff=False, is_superuser=is_superuser))

    def test_inactive_administrator_or_superuser_has_no_bypass(self):
        for is_superuser in (False, True):
            with self.subTest(is_superuser=is_superuser):
                self.assert_billing_denied(self.make_actor(is_active=False, is_superuser=is_superuser))

    @override_settings(AFIP_ENABLED=False)
    def test_active_staff_superuser_is_admitted_without_group(self):
        actor = self.make_actor(is_superuser=True, administrator=False)
        for operation in (emitir_factura_para_orden, reconciliar_factura):
            with self.subTest(operation=operation.__name__), self.assertRaises(BillingDisabled):
                operation(1, actor=actor)
        actor.groups.filter.assert_not_called()

    def test_real_adapter_fails_explicitly_without_importing_sdk(self):
        with self.assertRaises(NotImplementedError):
            AfipGateway().check_ready()

    def test_compatibility_imports_and_no_task_retry(self):
        from .service import emitir_factura_para_orden as legacy_service
        from .task import procesar_factura_afip as legacy_task
        from .tasks import procesar_factura_afip

        self.assertIs(legacy_service, emitir_factura_para_orden)
        self.assertIs(legacy_task, procesar_factura_afip)
        self.assertEqual(procesar_factura_afip.max_retries, 0)
        with patch.object(procesar_factura_afip, "retry") as retry:
            with self.assertRaises(PermissionDenied):
                procesar_factura_afip.run(1)
            retry.assert_not_called()


class BillingFixtures:
    def setUp(self):
        self.actor = get_user_model().objects.create_user(
            username="billing-admin", email="ana@example.test", is_staff=True, is_superuser=False,
        )
        self.actor.groups.add(Group.objects.get_or_create(name="Administrador")[0])
        country = Country.objects.create(name="Argentina")
        province = Province.objects.create(name="Buenos Aires", country=country)
        city = City.objects.create(name="La Plata", province=province)
        self.person = Person.objects.create(
            user=self.actor, name="Ana", last_name="Prueba", dni="30123456", city=city,
        )
        self.order = self.new_order()
        self.gateway = FakeGateway()

    def new_order(self):
        return Order.objects.create(
            person=self.person, total=Decimal("1250.50"), currency="ARS", status="PAID",
            legacy_incomplete=False,
            customer_snapshot={
                "name": self.person.name, "last_name": self.person.last_name,
                "dni": self.person.dni, "email": self.person.user.email,
            },
        )

    def emit(self, order=None):
        return emitir_factura_para_orden(order or self.order, actor=self.actor, gateway=self.gateway)

    def reconcile(self, invoice):
        return reconciliar_factura(
            invoice.pk, actor=self.actor, gateway=self.gateway, note="Consulta manual comprobante reservado",
        )


ENABLED_SETTINGS = dict(
    AFIP_ENABLED=True, APP_ENV="test", AFIP_PRODUCTION=False,
    AFIPSDK_CUIT="20123456786", AFIPSDK_POS=1, AFIPSDK_TYPE=11,
)


@override_settings(**ENABLED_SETTINGS)
class BillingServiceTests(BillingFixtures, TransactionTestCase):
    def test_snapshots_and_duplicate_call_are_idempotent(self):
        invoice = self.emit()
        self.assertEqual(invoice.status, Invoice.Status.ISSUED)
        self.assertEqual(invoice.numero_factura, 1)
        self.assertEqual(invoice.document_number, "30123456")
        self.assertEqual(invoice.recipient_name, "Ana Prueba")
        self.assertEqual(invoice.total, Decimal("1250.50"))
        self.assertEqual(invoice.order_created_at, self.order.creation_date)
        self.assertEqual(self.gateway.sent[0].concept, 1)
        self.person.dni = "40123456"
        self.person.save()
        Order.objects.filter(pk=self.order.pk).update(total=Decimal("9999.00"))
        duplicate = self.emit()
        self.assertEqual(duplicate.pk, invoice.pk)
        self.assertEqual(duplicate.document_number, "30123456")
        self.assertEqual(duplicate.total, Decimal("1250.50"))
        self.assertEqual(len(self.gateway.sent), 1)
        self.assertIsNone(FiscalSequence.objects.get().active_invoice_id)

    def test_emission_uses_order_snapshot_after_profile_changes(self):
        original_snapshot = dict(self.order.customer_snapshot)
        self.person.name = "Otra"
        self.person.last_name = "Identidad"
        self.person.dni = "40123456"
        self.person.save()
        self.actor.email = "otro@example.test"
        self.actor.save(update_fields=["email"])

        invoice = self.emit()
        invoice.refresh_from_db()
        self.order.refresh_from_db()
        self.assertEqual(self.order.customer_snapshot, original_snapshot)
        self.assertEqual(invoice.recipient_name, "Ana Prueba")
        self.assertEqual(invoice.document_number, "30123456")
        self.assertEqual(self.gateway.sent[0].document_number, "30123456")

    def test_missing_or_invalid_snapshot_is_rejected_without_profile_fallback(self):
        original_snapshot = self.order.customer_snapshot
        invalid_snapshots = (
            {}, [], "not-a-snapshot",
            {"name": "Ana", "last_name": "Prueba"},
            {**original_snapshot, "name": "   "},
            {**original_snapshot, "last_name": None},
            {**original_snapshot, "name": "A" * 151},
            {**original_snapshot, "dni": 30123456},
            {**original_snapshot, "dni": "invalid"},
        )
        self.gateway = Mock()
        for snapshot in invalid_snapshots:
            with self.subTest(snapshot=snapshot):
                Order.objects.filter(pk=self.order.pk).update(customer_snapshot=snapshot)
                with self.assertRaises(BillingError):
                    self.emit()
        self.assertFalse(Invoice.objects.exists())
        self.assertFalse(FiscalSequence.objects.exists())
        self.assertEqual(self.gateway.mock_calls, [])

    def test_paid_legacy_incomplete_orders_cannot_be_invoiced(self):
        self.gateway = Mock()
        for status in ("PAID", "SHIPPED", "DELIVERED"):
            with self.subTest(status=status):
                Order.objects.filter(pk=self.order.pk).update(status=status, legacy_incomplete=True)
                with self.assertRaisesMessage(BillingError, "histórica incompleta"):
                    self.emit()
        self.assertFalse(Invoice.objects.exists())
        self.assertFalse(FiscalSequence.objects.exists())
        self.assertEqual(self.gateway.mock_calls, [])

    def test_total_supports_order_precision_of_fourteen_digits(self):
        total = Decimal("999999999999.99")
        Order.objects.filter(pk=self.order.pk).update(total=total)
        invoice = self.emit()
        invoice.refresh_from_db()
        self.assertEqual(invoice.total, total)
        self.assertEqual(self.gateway.sent[0].total, total)
        self.assertEqual(InvoiceSerializer(invoice).data["total"], str(total))

    def test_no_automatic_invoice_on_paid_order_creation(self):
        self.assertFalse(Invoice.objects.exists())
        self.assertEqual(self.gateway.sent, [])

    def test_disabled_creates_nothing(self):
        with override_settings(AFIP_ENABLED=False), self.assertRaises(BillingDisabled):
            self.emit()
        self.assertFalse(Invoice.objects.exists())
        self.assertFalse(FiscalSequence.objects.exists())

    def test_paid_shipped_delivered_are_supported_as_strings(self):
        for status in ("PAID", "SHIPPED", "DELIVERED"):
            order = self.new_order()
            order.status = status
            order.save()
            self.emit(order)
        self.assertEqual(len(self.gateway.sent), 3)

    def test_unpaid_or_unsupported_currency_rejected_before_gateway(self):
        for values in ({"status": "PENDING"}, {"status": "CANCELLED"}, {"currency": "USD"}):
            order = self.new_order()
            for key, value in values.items():
                setattr(order, key, value)
            order.save()
            with self.subTest(values=values), self.assertRaises(BillingError):
                self.emit(order)
        self.assertFalse(Invoice.objects.exists())
        self.assertEqual(self.gateway.sent, [])

    def test_real_adapter_does_not_leave_a_reservation(self):
        with self.assertRaises(NotImplementedError):
            emitir_factura_para_orden(self.order, actor=self.actor)
        self.assertFalse(Invoice.objects.exists())
        self.assertFalse(FiscalSequence.objects.exists())

    def test_outer_transaction_is_forbidden_before_side_effects(self):
        with transaction.atomic(), self.assertRaises(BillingError):
            self.emit()
        self.assertEqual(self.gateway.sent, [])

    def test_timeout_is_unknown_and_blocks_same_order_and_series(self):
        self.gateway.error = TimeoutError("uncertain")
        with self.assertRaises(ReconciliationRequired):
            self.emit()
        invoice = Invoice.objects.get(order=self.order)
        self.assertEqual(invoice.status, Invoice.Status.UNKNOWN)
        self.assertEqual(invoice.requested_number, 1)
        self.assertIsNone(invoice.numero_factura)
        self.assertEqual(FiscalSequence.objects.get().active_invoice_id, invoice.pk)
        with self.assertRaises(ReconciliationRequired):
            self.emit()
        with self.assertRaises(SequenceBlocked):
            self.emit(self.new_order())
        self.assertEqual(len(self.gateway.sent), 1)

    def test_arbitrary_send_error_is_also_unknown(self):
        self.gateway.error = RuntimeError("no safe retry")
        with self.assertRaises(ReconciliationRequired):
            self.emit()
        self.assertEqual(Invoice.objects.get().status, Invoice.Status.UNKNOWN)

    def test_explicit_rejection_fails_and_releases_series_but_does_not_retry_order(self):
        self.gateway.error = DefinitiveRejection()
        with self.assertRaises(DefinitiveRejection):
            self.emit()
        failed = Invoice.objects.get()
        self.assertEqual(failed.status, Invoice.Status.FAILED)
        self.assertIsNone(failed.numero_factura)
        self.assertIsNone(FiscalSequence.objects.get().active_invoice_id)
        with self.assertRaises(ReconciliationRequired):
            self.emit()
        self.gateway.error = None
        self.assertEqual(self.emit(self.new_order()).numero_factura, 1)

    def test_lookup_failure_before_send_is_failed_not_unknown(self):
        self.gateway.last_error = TimeoutError()
        with self.assertRaises(TimeoutError):
            self.emit()
        self.assertEqual(Invoice.objects.get().status, Invoice.Status.FAILED)
        self.assertIsNone(FiscalSequence.objects.get().active_invoice_id)
        self.assertEqual(self.gateway.sent, [])

    def test_stale_remote_counter_never_reuses_local_confirmed_number(self):
        self.emit()
        self.gateway.last = 0
        with self.assertRaises(BillingError):
            self.emit(self.new_order())
        self.assertEqual(len(self.gateway.sent), 1)

    def test_malformed_or_mismatching_authorization_is_unknown(self):
        mutations = (
            {"total": Decimal("1.00")}, {"document_number": "40123456"},
            {"currency": "USD"}, {"number": 999}, {"cae": "bad"},
            {"total": 1250.50}, {"cae_expiration": "20300101"},
        )
        for changes in mutations:
            with self.subTest(changes=changes):
                # Isolate each series so an earlier UNKNOWN cannot mask this test.
                pos = 1 + len(self.gateway.sent)
                self.gateway.mutate = lambda voucher, changes=changes: replace(voucher, **changes)
                with override_settings(AFIPSDK_POS=pos), self.assertRaises(ReconciliationRequired):
                    self.emit(self.new_order())
        self.assertEqual(Invoice.objects.filter(status=Invoice.Status.UNKNOWN).count(), len(mutations))

    def test_timeout_reconciliation_validates_then_releases_without_issue(self):
        self.gateway.error = TimeoutError()
        with self.assertRaises(ReconciliationRequired):
            self.emit()
        invoice = Invoice.objects.get()
        self.gateway.vouchers[1] = self.gateway.authorized(self.gateway.sent[0])
        result = self.reconcile(invoice)
        self.assertEqual(result.status, Invoice.Status.ISSUED)
        self.assertEqual(result.numero_factura, 1)
        self.assertIn(f"admin={self.actor.pk}", result.reconciliation_note)
        self.assertIsNone(FiscalSequence.objects.get().active_invoice_id)
        self.assertEqual(self.gateway.lookups, [1])
        self.assertEqual(len(self.gateway.sent), 1)

    def test_missing_or_mismatching_remote_voucher_never_unlocks(self):
        self.gateway.error = TimeoutError()
        with self.assertRaises(ReconciliationRequired):
            self.emit()
        invoice = Invoice.objects.get()
        for voucher in (None, replace(self.gateway.authorized(self.gateway.sent[0]), document_number="40123456")):
            self.gateway.vouchers[1] = voucher
            with self.assertRaises(ReconciliationRequired):
                self.reconcile(invoice)
            self.assertEqual(FiscalSequence.objects.get().active_invoice_id, invoice.pk)
        self.assertEqual(len(self.gateway.sent), 1)

    def test_worker_death_leaves_processing_and_can_be_reconciled(self):
        self.gateway.error = SystemExit("worker died")
        with self.assertRaises(SystemExit):
            self.emit()
        invoice = Invoice.objects.get()
        self.assertEqual(invoice.status, Invoice.Status.PROCESSING)
        with self.assertRaises(ReconciliationRequired):
            self.emit()
        self.gateway.vouchers[1] = self.gateway.authorized(self.gateway.sent[0])
        self.assertEqual(self.reconcile(invoice).status, Invoice.Status.ISSUED)
        self.assertEqual(len(self.gateway.sent), 1)

    def test_unreserved_worker_death_remains_blocked(self):
        self.gateway.last_error = SystemExit()
        with self.assertRaises(SystemExit):
            self.emit()
        invoice = Invoice.objects.get()
        self.assertIsNone(invoice.requested_number)
        with self.assertRaises(ReconciliationRequired):
            self.reconcile(invoice)
        self.assertEqual(FiscalSequence.objects.get().active_invoice_id, invoice.pk)

    def test_legal_number_unique_only_when_known_and_order_protected(self):
        invoice = self.emit()
        data = {
            field.name: getattr(invoice, field.name)
            for field in Invoice._meta.fields
            if field.name not in {"id", "order", "created_at", "updated_at"}
        }
        with transaction.atomic(), self.assertRaises(IntegrityError):
            Invoice.objects.create(order=self.new_order(), **data)
        data.update(status=Invoice.Status.DRAFT, numero_factura=None, cae="", vto_cae=None)
        Invoice.objects.create(order=self.new_order(), **data)
        Invoice.objects.create(order=self.new_order(), **data)
        with self.assertRaises(ProtectedError):
            self.order.delete()

    def test_admin_serializer_and_command_are_read_only(self):
        invoice = self.emit()
        model_admin = admin.site._registry[Invoice]
        request = SimpleNamespace(user=self.actor)
        self.assertFalse(model_admin.has_add_permission(request))
        self.assertFalse(model_admin.has_change_permission(request, invoice))
        self.assertFalse(model_admin.has_delete_permission(request, invoice))
        self.assertIn("total", model_admin.get_readonly_fields(request, invoice))
        serializer = InvoiceSerializer(invoice, data={"total": "1.00", "cae": "bad"}, partial=True)
        self.assertTrue(serializer.is_valid())
        self.assertEqual(serializer.validated_data, {})
        output = StringIO()
        call_command("billing_inspect", invoice.pk, stdout=output)
        state = json.loads(output.getvalue())
        self.assertEqual(state["status"], Invoice.Status.ISSUED)
        self.assertFalse(state["sequence_blocked"])
        self.assertNotIn("document_number", state)
        self.assertEqual(len(self.gateway.sent), 1)


@override_settings(**ENABLED_SETTINGS)
class BillingConcurrencyTests(BillingFixtures, TransactionTestCase):
    """Real row-lock tests; intentionally skipped on SQLite."""

    def run_overlapping(self, second_order, expected_error):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Event

        entered, release = Event(), Event()
        original_issue = self.gateway.issue

        def blocking_issue(request):
            entered.set()
            if not release.wait(timeout=10):
                raise TimeoutError("test coordination")
            return original_issue(request)

        self.gateway.issue = blocking_issue

        def first():
            close_old_connections()
            try:
                actor = get_user_model().objects.get(pk=self.actor.pk)
                return emitir_factura_para_orden(self.order.pk, actor=actor, gateway=self.gateway)
            finally:
                close_old_connections()

        with ThreadPoolExecutor(max_workers=1) as executor:
            pending = executor.submit(first)
            try:
                self.assertTrue(entered.wait(timeout=10))
                with self.assertRaises(expected_error):
                    self.emit(second_order)
            finally:
                release.set()
            self.assertEqual(pending.result(timeout=15).status, Invoice.Status.ISSUED)
        self.assertEqual(len(self.gateway.sent), 1)

    @skipUnlessDBFeature("has_select_for_update")
    def test_concurrent_same_order_does_not_emit_twice(self):
        self.run_overlapping(self.order, ReconciliationRequired)

    @skipUnlessDBFeature("has_select_for_update")
    def test_concurrent_same_series_blocks_second_order(self):
        self.run_overlapping(self.new_order(), SequenceBlocked)

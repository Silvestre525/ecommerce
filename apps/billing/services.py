from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from django.conf import settings
from django.core.exceptions import PermissionDenied
from django.db import connection, transaction

from apps.order.models import Order

from .gateways import AfipGateway, AuthorizedVoucher, DefinitiveRejection, VoucherRequest
from .models import FiscalSequence, Invoice


class BillingError(Exception):
    pass


class BillingDisabled(BillingError):
    pass


class SequenceBlocked(BillingError):
    pass


class ReconciliationRequired(BillingError):
    pass


@dataclass(frozen=True)
class FiscalConfig:
    issuer_cuit: str
    environment: str
    punto_venta: int
    tipo_comprobante: int

    def filters(self):
        return vars(self).copy()


def _authorize(actor):
    if (
        not actor
        or not actor.is_authenticated
        or not actor.is_active
        or not actor.is_staff
        or not (actor.is_superuser or actor.groups.filter(name="Administrador").exists())
    ):
        raise PermissionDenied(
            "La facturación requiere usuario autenticado, activo, staff "
            "y superusuario o miembro del grupo Administrador."
        )


def _config():
    if getattr(settings, "AFIP_ENABLED", False) is not True:
        raise BillingDisabled("AFIP_ENABLED no está explícitamente habilitado.")
    production = getattr(settings, "AFIP_PRODUCTION", False)
    app_env = getattr(settings, "APP_ENV", "")
    if production is not False and production is not True:
        raise BillingDisabled("AFIP_PRODUCTION debe ser booleano.")
    if production or app_env == "production":
        if not (
            production is True
            and app_env == "production"
            and getattr(settings, "AFIP_PRODUCTION_ENABLED", False) is True
        ):
            raise BillingDisabled("Producción requiere entorno y doble habilitación explícitos.")
    elif app_env not in {"test", "development", "local", "staging"}:
        raise BillingDisabled("Entorno de ejecución no reconocido para facturación.")
    cuit = str(getattr(settings, "AFIPSDK_CUIT", ""))
    pos = getattr(settings, "AFIPSDK_POS", None)
    kind = getattr(settings, "AFIPSDK_TYPE", None)
    if not (len(cuit) == 11 and cuit.isascii() and cuit.isdecimal()):
        raise BillingError("Configurar AFIPSDK_CUIT con 11 dígitos.")
    if type(pos) is not int or not 1 <= pos <= 99999:
        raise BillingError("Configurar AFIPSDK_POS con un entero entre 1 y 99999.")
    if type(kind) is not int or not 1 <= kind <= 999:
        raise BillingError("Configurar AFIPSDK_TYPE con un tipo fiscal válido.")
    return FiscalConfig(cuit, "production" if production else "homologation", pos, kind)


def _require_durable_boundary():
    # A surrounding atomic block could roll back the reservation after AFIP accepted it.
    if connection.in_atomic_block:
        raise BillingError("Invocar facturación fuera de transaction.atomic/ATOMIC_REQUESTS.")
    if not connection.features.has_select_for_update and getattr(settings, "APP_ENV", "") != "test":
        raise BillingError("La emisión requiere una base con bloqueo de filas (PostgreSQL).")


def _snapshot(order, config):
    if order.legacy_incomplete is not False:
        raise BillingError("La orden histórica incompleta requiere auditoría antes de facturar.")
    paid_statuses = {getattr(Order, name, name) for name in ("PAID", "SHIPPED", "DELIVERED")}
    if order.status not in paid_statuses:
        raise BillingError("Sólo se facturan órdenes pagadas, enviadas o entregadas.")
    if order.currency != "ARS" or order.total <= 0:
        raise BillingError("Este scaffold sólo admite órdenes ARS con total positivo.")
    customer = order.customer_snapshot
    if not isinstance(customer, dict):
        raise BillingError("La orden requiere customer_snapshot con nombre, apellido y DNI.")
    names = [customer.get(field) for field in ("name", "last_name")]
    if any(not isinstance(value, str) or not value.strip() or len(value) > 150 for value in names):
        raise BillingError("El snapshot de la orden requiere nombre y apellido válidos.")
    dni = customer.get("dni")
    if not isinstance(dni, str):
        raise BillingError("El snapshot de la orden requiere DNI como texto.")
    dni = dni.strip()
    if not (dni.isascii() and dni.isdecimal() and len(dni) in (7, 8)):
        raise BillingError("Se requiere DNI válido de 7 u 8 dígitos; otros documentos requieren mapeo fiscal.")
    return {
        "recipient_name": " ".join(value.strip() for value in names),
        "document_type": 96,
        "document_number": dni,
        "currency": order.currency,
        "total": order.total,
        "order_created_at": order.creation_date,
        **config.filters(),
    }


def _sequence_for_update(filters):
    # UniqueConstraint makes concurrent creation safe; then lock the shared series row.
    sequence, _ = FiscalSequence.objects.get_or_create(**filters)
    return FiscalSequence.objects.select_for_update().get(pk=sequence.pk)


def _request(invoice):
    return VoucherRequest(
        issuer_cuit=invoice.issuer_cuit,
        environment=invoice.environment,
        point_of_sale=invoice.punto_venta,
        voucher_type=invoice.tipo_comprobante,
        number=invoice.requested_number,
        document_type=invoice.document_type,
        document_number=invoice.document_number,
        total=invoice.total,
        currency=invoice.currency,
    )


def _validate_voucher(invoice, voucher):
    request = _request(invoice)
    if not isinstance(voucher, AuthorizedVoucher):
        raise BillingError("Respuesta no normalizada del adaptador.")
    expected = (
        request.issuer_cuit, request.environment, request.point_of_sale,
        request.voucher_type, request.number, request.document_type,
        request.document_number, request.total, request.currency,
    )
    actual = (
        voucher.issuer_cuit, voucher.environment, voucher.point_of_sale,
        voucher.voucher_type, voucher.number, voucher.document_type,
        voucher.document_number, voucher.total, voucher.currency,
    )
    if actual != expected or not isinstance(voucher.total, Decimal):
        raise BillingError("El comprobante no coincide con emisor/serie/número/DNI/total/moneda reservados.")
    if not (
        isinstance(voucher.cae, str) and len(voucher.cae) == 14
        and voucher.cae.isascii() and voucher.cae.isdecimal()
        and type(voucher.cae_expiration) is date
    ):
        raise BillingError("Autorización CAE o vencimiento inválidos.")


def _finish(invoice_id, *, status, error="", voucher=None, note="", reconcile=False):
    with transaction.atomic():
        invoice = Invoice.objects.select_for_update().get(pk=invoice_id)
        sequence = FiscalSequence.objects.select_for_update().get(active_invoice=invoice)
        if reconcile:
            if invoice.status not in {Invoice.Status.UNKNOWN, Invoice.Status.PROCESSING}:
                raise BillingError("La factura ya no requiere reconciliación.")
        elif invoice.status != Invoice.Status.PROCESSING:
            # A manual reconciliation may have completed while the network call was running.
            raise ReconciliationRequired("El estado cambió durante la emisión; inspeccionar sin reemitir.")
        if voucher is not None:
            _validate_voucher(invoice, voucher)
            invoice.numero_factura = voucher.number
            invoice.cae = voucher.cae
            invoice.vto_cae = voucher.cae_expiration
            sequence.last_confirmed_number = max(sequence.last_confirmed_number, voucher.number)
        invoice.status = status
        invoice.last_error = error
        if note:
            invoice.reconciliation_note = note
        invoice.save()
        if status in {Invoice.Status.ISSUED, Invoice.Status.FAILED}:
            sequence.active_invoice = None
        sequence.save()
    return invoice


def emitir_factura_para_orden(order, *, actor=None, gateway=None):
    """Explicit admin operation. Never connect this to checkout or a model signal."""
    _authorize(actor)
    config = _config()
    _require_durable_boundary()
    order_id = order.pk if isinstance(order, Order) else order
    with transaction.atomic():
        locked_order = Order.objects.select_for_update().get(pk=order_id)
        existing = Invoice.objects.filter(order=locked_order).first()
        if existing:
            if existing.status == Invoice.Status.ISSUED:
                return existing
            raise ReconciliationRequired(
                f"Orden con factura {existing.status}; no se reemite automáticamente."
            )
        snapshot = _snapshot(locked_order, config)
        sequence = _sequence_for_update(config.filters())
        if sequence.active_invoice_id:
            raise SequenceBlocked(
                f"Serie bloqueada por factura {sequence.active_invoice_id}; reconciliar primero."
            )
        gateway = gateway if gateway is not None else AfipGateway()
        gateway.check_ready()
        invoice = Invoice.objects.create(
            order=locked_order, status=Invoice.Status.PROCESSING, **snapshot
        )
        sequence.active_invoice = invoice
        sequence.save(update_fields=["active_invoice"])

    # The durable reservation survives worker death. Never clear stale locks by age.
    try:
        last = gateway.get_last_voucher(invoice.punto_venta, invoice.tipo_comprobante)
        if type(last) is not int or last < sequence.last_confirmed_number:
            raise BillingError("Último número remoto inválido o menor al confirmado localmente.")
        with transaction.atomic():
            reserved = Invoice.objects.select_for_update().get(pk=invoice.pk)
            if reserved.status != Invoice.Status.PROCESSING:
                raise ReconciliationRequired("La reserva cambió antes del envío.")
            reserved.requested_number = last + 1
            reserved.save(update_fields=["requested_number", "updated_at"])
            invoice = reserved
    except Exception as exc:
        # No issue() call occurred, so this failure is known not to have authorized a voucher.
        _finish(invoice.pk, status=Invoice.Status.FAILED, error=type(exc).__name__)
        raise

    try:
        voucher = gateway.issue(_request(invoice))
        _validate_voucher(invoice, voucher)
    except DefinitiveRejection:
        _finish(invoice.pk, status=Invoice.Status.FAILED, error="DefinitiveRejection")
        raise
    except Exception as exc:
        _finish(invoice.pk, status=Invoice.Status.UNKNOWN, error=type(exc).__name__)
        raise ReconciliationRequired(
            "Resultado de emisión incierto; serie bloqueada, consultar comprobante sin reemitir."
        ) from exc
    # If this DB commit fails, PROCESSING remains a durable fence requiring reconciliation.
    return _finish(invoice.pk, status=Invoice.Status.ISSUED, voucher=voucher)


def reconciliar_factura(invoice_id, *, actor=None, gateway=None, note=""):
    """Read remote voucher by its reserved number; never calls issue().

    A missing voucher does NOT prove that a timed-out operation cannot still finish.
    Only an exact authorized match releases the series in this scaffold.
    """
    _authorize(actor)
    config = _config()
    _require_durable_boundary()
    if not note.strip():
        raise BillingError("Registrar motivo/evidencia de la reconciliación manual.")
    with transaction.atomic():
        invoice = Invoice.objects.select_for_update().get(pk=invoice_id)
        identity = {key: getattr(invoice, key) for key in config.filters()}
        if identity != config.filters():
            raise BillingError("La configuración actual no corresponde a la serie a reconciliar.")
        if invoice.status not in {Invoice.Status.UNKNOWN, Invoice.Status.PROCESSING}:
            raise BillingError("Sólo se reconcilian facturas UNKNOWN/PROCESSING.")
        FiscalSequence.objects.select_for_update().get(active_invoice=invoice)
        invoice.status = Invoice.Status.UNKNOWN
        invoice.reconciliation_note = f"admin={actor.pk}: {note.strip()}"
        invoice.save(update_fields=["status", "reconciliation_note", "updated_at"])
    if invoice.requested_number is None:
        raise ReconciliationRequired("Sin número reservado: investigar manualmente; no liberar la serie.")
    gateway = gateway if gateway is not None else AfipGateway()
    gateway.check_ready()
    try:
        voucher = gateway.get_voucher_info(
            invoice.punto_venta, invoice.tipo_comprobante, invoice.requested_number
        )
        _validate_voucher(invoice, voucher)
    except Exception as exc:
        _finish(
            invoice.pk, status=Invoice.Status.UNKNOWN,
            error=type(exc).__name__, reconcile=True,
        )
        raise ReconciliationRequired("No se pudo confirmar el comprobante; la serie sigue bloqueada.") from exc
    return _finish(
        invoice.pk, status=Invoice.Status.ISSUED, voucher=voucher, reconcile=True,
    )

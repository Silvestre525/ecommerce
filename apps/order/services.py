import hashlib
import json
import logging
from collections import defaultdict
from datetime import timedelta
from decimal import Decimal

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction
from django.db.models import F
from django.utils import timezone
from rest_framework.exceptions import APIException, PermissionDenied, ValidationError

from apps.person.models import Person
from apps.product.models import Product, StockMovement

from .models import DetailOrder, NotificationOutbox, Order, OrderEvent, Payment

logger = logging.getLogger(__name__)


class OrderConflict(APIException):
    status_code = 409
    default_detail = "La operación entra en conflicto con el estado actual del pedido."
    default_code = "order_conflict"


def is_administrator(user):
    return user.is_authenticated and user.is_active and user.groups.filter(name="Administrador").exists()


class OrderService:
    MAX_LINES = 100
    MAX_QUANTITY = 10000
    MAX_TOTAL = Decimal("999999999999.99")

    @staticmethod
    def _person(user, requested_person=None):
        if not user.is_authenticated or not user.is_active:
            raise PermissionDenied()
        if requested_person is not None:
            if not is_administrator(user) and requested_person.user_id != user.pk:
                raise PermissionDenied("No puedes comprar en nombre de otra persona.")
            return requested_person
        try:
            return Person.objects.select_related("user").get(user=user)
        except Person.DoesNotExist:
            raise ValidationError({"person": "El usuario debe tener un perfil de persona."})

    @classmethod
    def create_order(cls, *, user, items, idempotency_key, person=None, shipping_address=None):
        person = cls._person(user, person)
        if not isinstance(idempotency_key, str) or not 1 <= len(idempotency_key) <= 128 or any(
            ord(char) < 33 or ord(char) > 126 for char in idempotency_key
        ):
            raise ValidationError({"Idempotency-Key": "Envía una clave ASCII de 1 a 128 caracteres sin espacios."})
        if not items or len(items) > cls.MAX_LINES:
            raise ValidationError({"items": "Envía entre 1 y 100 líneas."})
        quantities = defaultdict(int)
        for item in items:
            quantity = item["quantity"]
            if isinstance(quantity, bool) or not isinstance(quantity, int) or not 1 <= quantity <= cls.MAX_QUANTITY:
                raise ValidationError({"items": "Cada cantidad debe ser un entero entre 1 y 10000."})
            product_id = item["product"].pk if isinstance(item["product"], Product) else item["product"]
            if isinstance(product_id, bool) or not isinstance(product_id, int) or product_id < 1:
                raise ValidationError({"items": "Cada producto debe identificarse con un entero positivo."})
            quantities[product_id] += quantity
            if quantities[product_id] > cls.MAX_QUANTITY:
                raise ValidationError({"items": "La cantidad acumulada por producto supera 10000."})
        shipping_address = shipping_address or {}
        fingerprint = hashlib.sha256(json.dumps({
            "person": person.pk,
            "items": sorted(quantities.items()),
            "shipping_address": shipping_address,
        }, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        with transaction.atomic():
            # Serializes idempotent requests for this actor; the DB constraint is a second guard.
            get_user_model().objects.select_for_update().get(pk=user.pk)
            previous = Order.objects.filter(created_by=user, idempotency_key=idempotency_key).first()
            if previous:
                if previous.request_fingerprint != fingerprint:
                    raise OrderConflict("La clave de idempotencia ya se utilizó con otros datos.")
                return previous, False
            products = list(Product.objects.select_for_update().filter(pk__in=quantities).order_by("pk"))
            if len(products) != len(quantities):
                raise ValidationError({"items": "Uno o más productos no existen."})
            total = Decimal("0.00")
            for product in products:
                quantity = quantities[product.pk]
                if not product.is_active or product.price <= 0:
                    raise OrderConflict(f"El producto {product.pk} no está disponible para la venta.")
                if product.stock < quantity:
                    raise OrderConflict(f"Stock insuficiente para el producto {product.pk}.")
                total += product.price * quantity
            if total <= 0 or total > cls.MAX_TOTAL:
                raise ValidationError({"items": "El total excede los límites admitidos."})
            now = timezone.now()
            order = Order.objects.create(
                person=person, created_by=user, total=total, currency="ARS", status="PENDING",
                idempotency_key=idempotency_key, request_fingerprint=fingerprint,
                customer_snapshot={
                    "name": person.name, "last_name": person.last_name, "dni": person.dni,
                    "email": person.user.email,
                },
                shipping_address=shipping_address,
                expires_at=now + timedelta(minutes=getattr(settings, "ORDER_RESERVATION_MINUTES", 30)),
            )
            lines = []
            for product in products:
                quantity = quantities[product.pk]
                lines.append(DetailOrder(
                    order=order, product=product, quantity=quantity,
                    price_at_purchase=product.price, product_name_at_purchase=product.name,
                    product_snapshot={
                        "id": product.pk, "name": product.name,
                        "color_id": product.color_id, "size_id": product.size_id,
                    },
                ))
                if not Product.objects.filter(pk=product.pk, stock__gte=quantity).update(
                    stock=F("stock") - quantity, update_date=now,
                ):
                    raise OrderConflict("El inventario cambió durante la compra. Reintenta con la misma clave.")
                StockMovement.objects.create(
                    product=product, order=order, actor=user, quantity_change=-quantity,
                    stock_after=product.stock - quantity, reason="reservation",
                )
            DetailOrder.objects.bulk_create(lines)
            OrderEvent.objects.create(order=order, actor=user, to_status="PENDING", reason="Reserva de inventario")
            if person.user.email:
                message = NotificationOutbox.objects.create(order=order, recipient=person.user.email)
                transaction.on_commit(lambda: cls._enqueue_confirmation(message.pk), robust=True)
            return order, True

    @staticmethod
    def _enqueue_confirmation(message_id):
        from .tasks import deliver_order_confirmation
        try:
            deliver_order_confirmation.delay(message_id)
        except Exception as exc:
            # The durable row remains pending; do not log connection strings or recipient data.
            logger.warning("Confirmación pendiente de reenvío; outbox=%s error_type=%s", message_id, type(exc).__name__)

    @staticmethod
    def _authorize(order, actor):
        if actor is None or not actor.is_authenticated or not actor.is_active:
            raise PermissionDenied()
        if not is_administrator(actor) and order.person.user_id != actor.pk:
            raise PermissionDenied()

    @classmethod
    def cancel_order(cls, order_id, *, actor=None, reason="", expire=False):
        with transaction.atomic():
            order = Order.objects.select_for_update().get(pk=order_id)
            if not expire:
                cls._authorize(order, actor)
            now = timezone.now()
            if expire and (order.status != "PENDING" or not order.expires_at or order.expires_at > now):
                return order
            if order.status == "CANCELLED":
                return order
            if order.legacy_incomplete:
                raise OrderConflict("Pedido histórico pendiente de auditoría de inventario.")
            if order.status != "PENDING":
                raise OrderConflict("Solo se puede cancelar un pedido pendiente; los pagos requieren devolución explícita.")
            quantities = defaultdict(int)
            for line in order.details.all():
                quantities[line.product_id] += line.quantity
            if not quantities or order.inventory_released_at:
                raise OrderConflict("La reserva de inventario requiere revisión.")
            products = list(Product.objects.select_for_update().filter(pk__in=quantities).order_by("pk"))
            for product in products:
                if product.stock + quantities[product.pk] > 2147483647:
                    raise OrderConflict("La devolución excede el máximo de stock; requiere revisión.")
                Product.objects.filter(pk=product.pk).update(
                    stock=F("stock") + quantities[product.pk], update_date=now,
                )
                StockMovement.objects.create(
                    product=product, order=order, actor=actor,
                    quantity_change=quantities[product.pk],
                    stock_after=product.stock + quantities[product.pk], reason="release",
                )
            order.status = "CANCELLED"
            order.inventory_released_at = now
            order.save(update_fields=["status", "inventory_released_at"])
            OrderEvent.objects.create(
                order=order, actor=actor, from_status="PENDING", to_status="CANCELLED",
                reason="Reserva vencida" if expire else reason,
            )
            return order

    @classmethod
    def record_manual_payment(cls, order_id, *, actor, reference, amount, currency):
        if not is_administrator(actor):
            raise PermissionDenied("Solo un administrador puede registrar un pago verificado manualmente.")
        with transaction.atomic():
            order = Order.objects.select_for_update().get(pk=order_id)
            previous = Payment.objects.filter(provider="manual", reference=reference).first()
            if previous:
                if previous.order_id == order.pk and previous.amount == amount and previous.currency == currency:
                    return order
                raise OrderConflict("La referencia de pago ya está asociada a otra operación.")
            if order.status != "PENDING" or order.legacy_incomplete:
                raise OrderConflict("El pedido no admite un pago nuevo.")
            if order.expires_at and order.expires_at <= timezone.now():
                raise OrderConflict("La reserva venció; el pago requiere conciliación manual.")
            if amount != order.total or currency != order.currency:
                raise ValidationError({"amount": "Importe y moneda deben coincidir exactamente con el pedido."})
            try:
                with transaction.atomic():
                    Payment.objects.create(
                        order=order, provider="manual", reference=reference, amount=amount,
                        currency=currency, recorded_by=actor,
                    )
            except IntegrityError:
                raise OrderConflict("El pedido o la referencia ya tienen un pago confirmado.")
            order.status = "PAID"
            order.save(update_fields=["status"])
            OrderEvent.objects.create(
                order=order, actor=actor, from_status="PENDING", to_status="PAID",
                reason="Pago conciliado manualmente",
            )
            return order

    @classmethod
    def transition(cls, order_id, *, actor, target, reason=""):
        if not is_administrator(actor):
            raise PermissionDenied()
        with transaction.atomic():
            order = Order.objects.select_for_update().get(pk=order_id)
            if order.status == target:
                return order
            if order.legacy_incomplete or (order.status, target) not in {("PAID", "SHIPPED"), ("SHIPPED", "DELIVERED")}:
                raise OrderConflict("Transición no permitida.")
            previous = order.status
            order.status = target
            order.save(update_fields=["status"])
            OrderEvent.objects.create(order=order, actor=actor, from_status=previous, to_status=target, reason=reason)
            return order

    @staticmethod
    def get_user_orders(user):
        return Order.objects.with_details().filter(person__user=user)

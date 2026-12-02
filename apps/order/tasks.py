import logging
from datetime import timedelta

from celery import shared_task
from django.core.mail import send_mail
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from .models import NotificationOutbox, Order
from .services import OrderConflict, OrderService

logger = logging.getLogger(__name__)


def deliver_confirmation(message_id):
    # The lock prevents simultaneous workers sending the same row. SMTP delivery is
    # still at-least-once if a process dies after sending and before committing.
    with transaction.atomic():
        message = NotificationOutbox.objects.select_for_update().select_related("order").get(pk=message_id)
        now = timezone.now()
        if message.delivered_at or (message.next_attempt_at and message.next_attempt_at > now):
            return False
        message.attempts += 1
        order = message.order
        try:
            sent = send_mail(
                subject=f"Pedido #{order.pk} recibido",
                message=(f"Recibimos tu pedido #{order.pk}. Total: {order.total} {order.currency}. "
                         "Esta confirmación no constituye un comprobante de pago ni una factura fiscal."),
                from_email=None, recipient_list=[message.recipient], fail_silently=False,
            )
            if sent != 1:
                raise RuntimeError("El backend de correo no confirmó la entrega.")
        except Exception as exc:
            message.next_attempt_at = now + timedelta(minutes=min(60, 2 ** min(message.attempts, 6)))
            logger.warning("Envío pendiente; outbox=%s error_type=%s", message.pk, type(exc).__name__)
        else:
            message.delivered_at = now
            message.next_attempt_at = None
        message.save(update_fields=["attempts", "delivered_at", "next_attempt_at"])
        return message.delivered_at is not None


@shared_task(ignore_result=True)
def deliver_order_confirmation(message_id):
    return deliver_confirmation(message_id)


@shared_task(ignore_result=True)
def process_order_outbox(limit=100):
    limit = max(1, min(int(limit), 1000))
    pending = list(NotificationOutbox.objects.filter(delivered_at__isnull=True).filter(
        Q(next_attempt_at__isnull=True) | Q(next_attempt_at__lte=timezone.now()),
    ).order_by("pk").values_list("pk", flat=True)[:limit])
    return sum(deliver_confirmation(pk) for pk in pending)


@shared_task(ignore_result=True)
def expire_pending_orders(limit=100):
    limit = max(1, min(int(limit), 1000))
    pending = list(Order.objects.filter(
        status="PENDING", legacy_incomplete=False, expires_at__lte=timezone.now(),
    ).order_by("expires_at", "pk").values_list("pk", flat=True)[:limit])
    expired = 0
    for pk in pending:
        try:
            order = OrderService.cancel_order(pk, expire=True)
            expired += order.status == "CANCELLED"
        except OrderConflict:
            logger.warning("La reserva requiere revisión de inventario; order=%s", pk)
    return expired


@shared_task(ignore_result=True)
def send_mails_confirm(orden_id, email_usuario=None):
    """Compatibility task: never creates an unaudited message for an arbitrary email."""
    message = NotificationOutbox.objects.filter(order_id=orden_id).first()
    return deliver_confirmation(message.pk) if message else False

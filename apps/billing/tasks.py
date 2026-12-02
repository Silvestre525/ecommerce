import logging

from celery import shared_task
from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied

from .services import emitir_factura_para_orden

logger = logging.getLogger(__name__)


@shared_task(bind=True, max_retries=0)
def procesar_factura_afip(self, order_id, actor_id=None):
    """Explicit admin request only; no scheduling hooks and no automatic retries."""
    if actor_id is None:
        raise PermissionDenied("La tarea requiere el administrador solicitante.")
    actor = get_user_model().objects.get(pk=actor_id)
    try:
        invoice = emitir_factura_para_orden(order_id, actor=actor)
    except Exception:
        # Do not log DNI, credentials, provider payloads or arbitrary SDK errors.
        logger.warning("Facturación detenida para orden %s; inspeccionar estado persistido", order_id)
        raise
    return invoice.pk

import json

from django.core.management.base import BaseCommand, CommandError

from apps.billing.models import FiscalSequence, Invoice


class Command(BaseCommand):
    help = "Inspecciona una factura y su bloqueo de serie sin emitir ni consultar AFIP."

    def add_arguments(self, parser):
        parser.add_argument("invoice_id", type=int)

    def handle(self, *args, **options):
        try:
            invoice = Invoice.objects.get(pk=options["invoice_id"])
        except Invoice.DoesNotExist as exc:
            raise CommandError("Factura inexistente") from exc
        data = {
            "id": invoice.pk,
            "order_id": invoice.order_id,
            "status": invoice.status,
            "environment": invoice.environment,
            "punto_venta": invoice.punto_venta,
            "tipo_comprobante": invoice.tipo_comprobante,
            "requested_number": invoice.requested_number,
            "numero_factura": invoice.numero_factura,
            "total": str(invoice.total),
            "currency": invoice.currency,
            "sequence_blocked": FiscalSequence.objects.filter(active_invoice=invoice).exists(),
            "last_error": invoice.last_error,
        }
        self.stdout.write(json.dumps(data, ensure_ascii=False))

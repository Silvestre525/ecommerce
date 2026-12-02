from rest_framework import serializers

from .models import Invoice


class InvoiceSerializer(serializers.ModelSerializer):
    class Meta:
        model = Invoice
        fields = (
            "id", "order", "status", "recipient_name", "document_type",
            "document_number", "currency", "total", "order_created_at",
            "issuer_cuit", "environment", "punto_venta", "tipo_comprobante",
            "requested_number", "numero_factura", "cae", "vto_cae",
            "created_at", "updated_at",
        )
        read_only_fields = fields

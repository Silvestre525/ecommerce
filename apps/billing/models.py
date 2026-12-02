from django.db import models
from django.db.models import Q


class Invoice(models.Model):
    class Status(models.TextChoices):
        DRAFT = "DRAFT", "Borrador"
        PROCESSING = "PROCESSING", "Procesando"
        ISSUED = "ISSUED", "Emitida"
        FAILED = "FAILED", "Fallida sin autorización"
        UNKNOWN = "UNKNOWN", "Requiere reconciliación"

    order = models.OneToOneField(
        "order.Order", on_delete=models.PROTECT, related_name="invoice"
    )
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.DRAFT)
    recipient_name = models.CharField(max_length=301)
    document_type = models.PositiveSmallIntegerField(default=96)
    document_number = models.CharField(max_length=40)
    currency = models.CharField(max_length=3)
    total = models.DecimalField(max_digits=14, decimal_places=2)
    order_created_at = models.DateTimeField()
    issuer_cuit = models.CharField(max_length=11)
    environment = models.CharField(max_length=12, choices=[
        ("homologation", "Homologación"), ("production", "Producción")
    ])
    punto_venta = models.PositiveIntegerField()
    tipo_comprobante = models.PositiveIntegerField()
    # A reservation is not yet a legally authorized voucher number.
    requested_number = models.PositiveBigIntegerField(null=True, blank=True)
    numero_factura = models.PositiveBigIntegerField(null=True, blank=True)
    cae = models.CharField(max_length=14, blank=True)
    vto_cae = models.DateField(null=True, blank=True)
    last_error = models.TextField(blank=True)
    reconciliation_note = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["issuer_cuit", "environment", "punto_venta", "tipo_comprobante", "numero_factura"],
                condition=Q(numero_factura__isnull=False),
                name="billing_unique_legal_number",
            ),
            models.CheckConstraint(condition=Q(total__gt=0), name="billing_positive_total"),
            models.CheckConstraint(condition=Q(punto_venta__gt=0), name="billing_positive_pos"),
            models.CheckConstraint(condition=Q(tipo_comprobante__gt=0), name="billing_positive_type"),
            models.CheckConstraint(
                condition=Q(numero_factura__isnull=True) | Q(numero_factura__gt=0),
                name="billing_positive_number",
            ),
            models.CheckConstraint(
                condition=~Q(status="ISSUED") | (
                    Q(numero_factura__isnull=False, vto_cae__isnull=False) & ~Q(cae="")
                ),
                name="billing_issued_has_authorization",
            ),
        ]

    def __str__(self):
        return f"Factura orden {self.order_id} ({self.status})"


class FiscalSequence(models.Model):
    """Durable fence, held across network I/O without a long DB transaction."""

    issuer_cuit = models.CharField(max_length=11)
    environment = models.CharField(max_length=12)
    punto_venta = models.PositiveIntegerField()
    tipo_comprobante = models.PositiveIntegerField()
    last_confirmed_number = models.PositiveBigIntegerField(default=0)
    active_invoice = models.OneToOneField(
        Invoice, null=True, blank=True, on_delete=models.PROTECT,
        related_name="blocked_sequence",
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["issuer_cuit", "environment", "punto_venta", "tipo_comprobante"],
                name="billing_unique_fiscal_sequence",
            ),
        ]

    def __str__(self):
        return f"{self.issuer_cuit}/{self.environment}/{self.punto_venta}/{self.tipo_comprobante}"

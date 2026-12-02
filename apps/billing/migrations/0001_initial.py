import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    initial = True

    dependencies = [
        ("order", "0005_checkout_integrity"),
    ]

    operations = [
        migrations.CreateModel(
            name="Invoice",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("status", models.CharField(choices=[("DRAFT", "Borrador"), ("PROCESSING", "Procesando"), ("ISSUED", "Emitida"), ("FAILED", "Fallida sin autorización"), ("UNKNOWN", "Requiere reconciliación")], default="DRAFT", max_length=12)),
                ("recipient_name", models.CharField(max_length=301)),
                ("document_type", models.PositiveSmallIntegerField(default=96)),
                ("document_number", models.CharField(max_length=40)),
                ("currency", models.CharField(max_length=3)),
                ("total", models.DecimalField(decimal_places=2, max_digits=14)),
                ("order_created_at", models.DateTimeField()),
                ("issuer_cuit", models.CharField(max_length=11)),
                ("environment", models.CharField(choices=[("homologation", "Homologación"), ("production", "Producción")], max_length=12)),
                ("punto_venta", models.PositiveIntegerField()),
                ("tipo_comprobante", models.PositiveIntegerField()),
                ("requested_number", models.PositiveBigIntegerField(blank=True, null=True)),
                ("numero_factura", models.PositiveBigIntegerField(blank=True, null=True)),
                ("cae", models.CharField(blank=True, max_length=14)),
                ("vto_cae", models.DateField(blank=True, null=True)),
                ("last_error", models.TextField(blank=True)),
                ("reconciliation_note", models.TextField(blank=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("order", models.OneToOneField(on_delete=django.db.models.deletion.PROTECT, related_name="invoice", to="order.order")),
            ],
            options={
                "ordering": ["-created_at"],
                "constraints": [
                    models.UniqueConstraint(condition=models.Q(numero_factura__isnull=False), fields=("issuer_cuit", "environment", "punto_venta", "tipo_comprobante", "numero_factura"), name="billing_unique_legal_number"),
                    models.CheckConstraint(condition=models.Q(total__gt=0), name="billing_positive_total"),
                    models.CheckConstraint(condition=models.Q(punto_venta__gt=0), name="billing_positive_pos"),
                    models.CheckConstraint(condition=models.Q(tipo_comprobante__gt=0), name="billing_positive_type"),
                    models.CheckConstraint(condition=models.Q(numero_factura__isnull=True) | models.Q(numero_factura__gt=0), name="billing_positive_number"),
                    models.CheckConstraint(condition=~models.Q(status="ISSUED") | (models.Q(numero_factura__isnull=False, vto_cae__isnull=False) & ~models.Q(cae="")), name="billing_issued_has_authorization"),
                ],
            },
        ),
        migrations.CreateModel(
            name="FiscalSequence",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("issuer_cuit", models.CharField(max_length=11)),
                ("environment", models.CharField(max_length=12)),
                ("punto_venta", models.PositiveIntegerField()),
                ("tipo_comprobante", models.PositiveIntegerField()),
                ("last_confirmed_number", models.PositiveBigIntegerField(default=0)),
                ("active_invoice", models.OneToOneField(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name="blocked_sequence", to="billing.invoice")),
            ],
            options={
                "constraints": [
                    models.UniqueConstraint(fields=("issuer_cuit", "environment", "punto_venta", "tipo_comprobante"), name="billing_unique_fiscal_sequence"),
                ],
            },
        ),
    ]

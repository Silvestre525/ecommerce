from django.conf import settings
from django.db import models
from django.db.models import Q

from .managers import OrderManager


class Order(models.Model):
    STATUS_CHOICES = [
        ("PENDING", "Pendiente"),
        ("PAID", "Pagado"),
        ("SHIPPED", "Enviado"),
        ("DELIVERED", "Entregado"),
        ("CANCELLED", "Cancelado"),
    ]

    id = models.AutoField(primary_key=True, db_column="id_order")
    total = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    currency = models.CharField(max_length=3, default="ARS", editable=False)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default="PENDING")
    creation_date = models.DateTimeField(auto_now_add=True)
    person = models.ForeignKey("person.Person", on_delete=models.PROTECT, related_name="orders")
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, editable=False,
        related_name="placed_orders",
    )
    idempotency_key = models.CharField(max_length=128, blank=True, default="", editable=False)
    request_fingerprint = models.CharField(max_length=64, blank=True, default="", editable=False)
    customer_snapshot = models.JSONField(default=dict, editable=False)
    shipping_address = models.JSONField(default=dict, editable=False)
    expires_at = models.DateTimeField(null=True, blank=True, editable=False)
    inventory_released_at = models.DateTimeField(null=True, blank=True, editable=False)
    legacy_incomplete = models.BooleanField(default=False, editable=False)

    objects = OrderManager()

    class Meta:
        db_table = "Orders"
        ordering = ["-creation_date", "-pk"]
        indexes = [
            models.Index(fields=["person", "-creation_date"], name="order_person_created_idx"),
            models.Index(fields=["status", "expires_at"], name="order_expiry_idx"),
        ]
        constraints = [
            models.CheckConstraint(condition=Q(total__gte=0), name="order_total_nonnegative"),
            models.CheckConstraint(condition=Q(status__in=["PENDING", "PAID", "SHIPPED", "DELIVERED", "CANCELLED"]), name="order_status_valid"),
            models.UniqueConstraint(
                fields=["created_by", "idempotency_key"],
                condition=~Q(idempotency_key="") & Q(created_by__isnull=False),
                name="order_actor_idempotency_unique",
            ),
        ]

    def __str__(self):
        return f"Orden {self.pk} ({self.status})"


class DetailOrder(models.Model):
    id = models.AutoField(primary_key=True, db_column="id_detail_order")
    order = models.ForeignKey(Order, on_delete=models.PROTECT, related_name="details")
    product = models.ForeignKey("product.Product", on_delete=models.PROTECT, related_name="order_details")
    quantity = models.PositiveIntegerField(default=1)
    price_at_purchase = models.DecimalField(max_digits=10, decimal_places=2)
    product_name_at_purchase = models.CharField(max_length=100, blank=True, default="", editable=False)
    product_snapshot = models.JSONField(default=dict, editable=False)

    class Meta:
        db_table = "detail_order"
        verbose_name = "Detalle de Orden"
        verbose_name_plural = "Detalles de Órdenes"
        constraints = [
            models.CheckConstraint(condition=Q(quantity__gt=0), name="order_line_quantity_positive"),
            models.CheckConstraint(condition=Q(price_at_purchase__gte=0), name="order_line_price_nonnegative"),
        ]

    def __str__(self):
        return f"{self.quantity} x {self.product_name_at_purchase} (Orden {self.order_id})"

    @property
    def subtotal(self):
        return self.quantity * self.price_at_purchase


class OrderEvent(models.Model):
    order = models.ForeignKey(Order, on_delete=models.PROTECT, related_name="events")
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)
    from_status = models.CharField(max_length=20, blank=True)
    to_status = models.CharField(max_length=20)
    reason = models.CharField(max_length=500, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "pk"]


class Payment(models.Model):
    """Confirmed evidence, not a browser's claim of payment."""

    order = models.OneToOneField(Order, on_delete=models.PROTECT, related_name="payment")
    provider = models.CharField(max_length=30)
    reference = models.CharField(max_length=128)
    amount = models.DecimalField(max_digits=14, decimal_places=2)
    currency = models.CharField(max_length=3)
    recorded_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True)
    confirmed_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["provider", "reference"], name="payment_provider_reference_unique"),
            models.CheckConstraint(condition=Q(amount__gt=0), name="payment_amount_positive"),
        ]


class NotificationOutbox(models.Model):
    order = models.OneToOneField(Order, on_delete=models.PROTECT, related_name="confirmation")
    recipient = models.EmailField()
    attempts = models.PositiveIntegerField(default=0)
    delivered_at = models.DateTimeField(null=True, blank=True)
    next_attempt_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [models.Index(fields=["delivered_at", "next_attempt_at"], name="order_outbox_pending_idx")]

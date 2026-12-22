from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models, router, transaction
from django.db.models import F, Q
from django.utils import timezone

from ..BaseModel.models import BaseModel
from ..category.models import Category
from ..color.models import Color

from ..size.models import Size
from ..suppliers.models import Suppliers
from .managers import ProductManager


class Product(BaseModel):
    """
    Modelo de Producto mejorado con validaciones y constraints
    """

    id = models.AutoField(primary_key=True, db_column="id_product")
    name = models.CharField(
        "Nombre del producto",
        max_length=100,
        null=True,
        blank=False,
        help_text="Nombre del producto (máximo 100 caracteres)",
    )
    stock = models.IntegerField(
        "Stock disponible",
        help_text="Cantidad en stock (debe ser 0 o mayor)",
    )
    price = models.DecimalField(
        "Precio",
        max_digits=10,
        decimal_places=2,
        default=0.00,
        help_text="Precio unitario del producto",
    )
    img = models.ImageField(
        "Imagen del producto",
        upload_to="products/",
        null=True,
        blank=True,
        help_text="Imagen del producto",
    )

    # Relaciones
    categories = models.ManyToManyField(
        Category,
        related_name="products",
        blank=True,
        help_text="Categorías a las que pertenece el producto",
    )
    suppliers = models.ManyToManyField(
        Suppliers,
        related_name="products",
        blank=True,
        help_text="Proveedores del producto",
    )
    color = models.ForeignKey(
        Color,
        on_delete=models.PROTECT,
        default=1,
        help_text="Color del producto",
    )
    size = models.ForeignKey(
        Size,
        on_delete=models.PROTECT,
        default=1,
        help_text="Tamaño del producto",
    )

    # Campos adicionales útiles
    is_active = models.BooleanField(
        "Producto activo",
        default=True,
        help_text="Indica si el producto está disponible para la venta",
    )

    objects = ProductManager()

    class Meta:
        db_table = "Product"
        verbose_name = "Producto"
        verbose_name_plural = "Productos"
        ordering = ["name"]

        constraints = [
            models.CheckConstraint(condition=Q(stock__gte=0), name="product_stock_nonnegative"),
            models.CheckConstraint(condition=Q(price__gte=0), name="product_price_nonnegative"),
            models.CheckConstraint(
                condition=Q(is_active=False) | Q(price__gt=0),
                name="product_active_price_positive",
            ),
        ]

        # Índices para mejorar performance
        indexes = [
            models.Index(fields=["name"], name="product_name_idx"),
            models.Index(fields=["stock"], name="product_stock_idx"),
            models.Index(fields=["is_active"], name="product_active_idx"),
            models.Index(fields=["color"], name="product_color_idx"),
            models.Index(fields=["size"], name="product_size_idx"),
            models.Index(fields=["creation_date"], name="product_created_idx"),
        ]

    def __str__(self):
        """Representación string del producto"""
        color_title = (
            getattr(self.color, "title", "Sin color") if self.color else "Sin color"
        )
        return f"{self.name} - {color_title} ({self.stock} en stock)"

    def clean(self):
        """Validaciones adicionales a nivel de modelo"""
        super().clean()

        if self.name:
            name_stripped = str(self.name).strip()
            self.name = name_stripped
            if len(name_stripped) < 2:
                raise ValidationError(
                    {"name": "El nombre debe tener al menos 2 caracteres."}
                )

        if isinstance(self.stock, int) and self.stock < 0:
            raise ValidationError({"stock": "El stock no puede ser negativo."})
        if isinstance(self.price, Decimal) and (
            not self.price.is_finite() or self.price < 0 or (self.is_active and self.price == 0)
        ):
            raise ValidationError({"price": "El precio debe ser positivo para productos activos y no negativo para inactivos."})

    def save(self, *args, **kwargs):
        """Valida y audita el stock inicial de altas normales, no de bulk_create."""
        self.full_clean()
        if not self._state.adding:
            return super().save(*args, **kwargs)
        database = kwargs.get("using") or router.db_for_write(type(self), instance=self)
        with transaction.atomic(using=database):
            result = super().save(*args, **kwargs)
            if not self._state.adding and self.stock > 0:
                StockMovement.objects.using(database).create(
                    product=self,
                    quantity_change=self.stock,
                    stock_after=self.stock,
                    reason=StockMovement.Reason.INITIAL,
                )
        return result

    # Propiedades útiles
    @property
    def is_available(self) -> bool:
        """Indica si el producto está disponible para la venta"""
        return self.is_active and self.stock > 0 and self.price > 0

    @property
    def is_low_stock(self) -> bool:
        """Indica si el producto tiene stock bajo (menos de 10 unidades)"""
        return self.stock < 10

    @property
    def stock_status(self) -> str:
        """Devuelve el estado del stock como string"""
        if not self.is_active:
            return "Inactivo"
        elif self.stock == 0:
            return "Sin stock"
        elif self.stock < 5:
            return "Stock crítico"
        elif self.stock < 10:
            return "Stock bajo"
        elif self.stock < 50:
            return "Stock normal"
        else:
            return "Stock alto"

    @property
    def categories_list(self):
        """Devuelve una lista de nombres de categorías"""
        return [category.name for category in self.categories.all()]

    @property
    def suppliers_list(self):
        """Devuelve una lista de nombres de proveedores"""
        return [supplier.company_name for supplier in self.suppliers.all()]

    # Métodos de instancia útiles
    def _adjust_stock(self, quantity, *, reduce=False, actor=None, reason="adjustment"):
        if isinstance(quantity, bool) or not isinstance(quantity, int) or quantity <= 0:
            raise ValueError("La cantidad debe ser un entero mayor a 0")
        if self.pk is None:
            raise ValueError("El producto debe estar guardado")
        if reason not in StockMovement.Reason.values:
            raise ValueError("Motivo de movimiento de stock inválido")
        database = self._state.db or "default"
        with transaction.atomic(using=database):
            locked = type(self).objects.using(database).select_for_update().get(pk=self.pk)
            rows = type(self).objects.using(database).filter(pk=locked.pk)
            if reduce:
                rows = rows.filter(stock__gte=quantity)
            elif locked.stock + quantity > 2147483647:
                raise ValueError("El stock excede el máximo permitido")
            delta = -quantity if reduce else quantity
            if not rows.update(stock=F("stock") + delta, update_date=timezone.now()):
                raise ValueError("No hay suficiente stock disponible")
            locked.refresh_from_db(fields=["stock", "update_date"])
            StockMovement.objects.using(database).create(
                product=locked,
                actor=actor,
                quantity_change=delta,
                stock_after=locked.stock,
                reason=reason,
            )
            self.stock = locked.stock
            self.update_date = locked.update_date
        return self.stock

    def add_stock(self, quantity, *, actor=None, reason="adjustment"):
        """Añade y audita stock sin sobrescribir otros campos potencialmente obsoletos."""
        return self._adjust_stock(quantity, actor=actor, reason=reason)

    def reduce_stock(self, quantity, *, actor=None, reason="adjustment"):
        """Reduce y audita stock bajo bloqueo y con condición de saldo suficiente en SQL."""
        return self._adjust_stock(quantity, reduce=True, actor=actor, reason=reason)

    def get_total_orders(self):
        """Devuelve el número total de órdenes que incluyen este producto"""
        return self.order_details.values("order_id").distinct().count()

    def deactivate(self):
        """Desactiva el producto"""
        self._set_active(False)

    def activate(self):
        """Activa el producto"""
        self._set_active(True)

    def _set_active(self, active):
        database = self._state.db or "default"
        with transaction.atomic(using=database):
            locked = type(self).objects.using(database).select_for_update().get(pk=self.pk)
            locked.is_active = active
            locked.save(using=database, update_fields=["is_active", "update_date"])
            self.is_active = locked.is_active
            self.update_date = locked.update_date


class StockMovement(models.Model):
    """Evidencia de altas y operaciones explícitas; no reconstruye saldos históricos."""

    class Reason(models.TextChoices):
        INITIAL = "initial", "Stock inicial"
        RESERVATION = "reservation", "Reserva"
        RELEASE = "release", "Liberación"
        ADJUSTMENT = "adjustment", "Ajuste"

    product = models.ForeignKey(Product, on_delete=models.PROTECT, related_name="stock_movements")
    order = models.ForeignKey(
        "order.Order", on_delete=models.PROTECT, related_name="stock_movements",
        null=True, blank=True,
    )
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, related_name="stock_movements",
        null=True, blank=True,
    )
    quantity_change = models.IntegerField()
    stock_after = models.IntegerField()
    reason = models.CharField(max_length=20, choices=Reason.choices, default=Reason.ADJUSTMENT)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "pk"]
        constraints = [
            models.CheckConstraint(
                condition=~Q(quantity_change=0), name="stock_movement_quantity_nonzero",
            ),
            models.CheckConstraint(
                condition=Q(stock_after__gte=0), name="stock_movement_stock_nonnegative",
            ),
            models.CheckConstraint(
                condition=Q(reason__in=["initial", "reservation", "release", "adjustment"]),
                name="stock_movement_reason_valid",
            ),
        ]


class ProductMutationReplay(models.Model):
    """Committed result of a keyed administrative product action."""

    product = models.ForeignKey(Product, on_delete=models.CASCADE)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    action = models.CharField(max_length=20)
    key = models.CharField(max_length=128)
    payload = models.JSONField()
    response = models.JSONField()

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["product", "actor", "action", "key"],
                name="unique_product_mutation_key",
            ),
        ]

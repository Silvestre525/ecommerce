from decimal import Decimal

from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import transaction
from rest_framework import serializers

from ..color.serializers import ColorListSerializer, ColorSerializer
from ..size.serializers import SizeListSerializer, SizeSerializer
from .fields import SafeProductImageField, StrictIntegerField
from .models import Product


class PublicCatalogFacetsSerializer(serializers.Serializer):
    colors = ColorListSerializer(many=True, read_only=True)
    sizes = SizeListSerializer(many=True, read_only=True)


class ProductListSerializer(serializers.ModelSerializer):
    """Serializer optimizado para listado de productos."""

    color_name = serializers.CharField(source="color.title", read_only=True)
    size_name = serializers.CharField(source="size.title", read_only=True)
    total_categories = serializers.SerializerMethodField()
    is_low_stock = serializers.ReadOnlyField()
    is_available = serializers.ReadOnlyField()

    class Meta:
        model = Product
        fields = [
            "id", "name", "stock", "price", "is_active", "img", "color_name",
            "size_name", "total_categories", "is_low_stock", "is_available", "creation_date",
        ]

    def get_total_categories(self, obj) -> int:
        return obj.categories.count()


class ProductDetailSerializer(serializers.ModelSerializer):
    """Serializer completo para detalles de producto."""

    color = ColorSerializer(read_only=True)
    size = SizeSerializer(read_only=True)
    categories = serializers.StringRelatedField(many=True, read_only=True)
    category_ids = serializers.PrimaryKeyRelatedField(source="categories", many=True, read_only=True)
    suppliers = serializers.StringRelatedField(many=True, read_only=True)
    supplier_ids = serializers.PrimaryKeyRelatedField(source="suppliers", many=True, read_only=True)
    is_available = serializers.ReadOnlyField()
    is_low_stock = serializers.ReadOnlyField()
    stock_status = serializers.ReadOnlyField()

    class Meta:
        model = Product
        fields = [
            "id", "name", "stock", "price", "is_active", "img", "creation_date",
            "update_date", "color", "size", "categories", "category_ids", "suppliers", "supplier_ids",
            "is_available", "is_low_stock", "stock_status",
        ]


class ProductCreateUpdateSerializer(serializers.ModelSerializer):
    """Stock inicial en creación; ajustes posteriores sólo vía update_stock."""

    stock = StrictIntegerField(min_value=0, max_value=2147483647, required=False)
    price = serializers.DecimalField(max_digits=10, decimal_places=2, min_value=Decimal("0"), required=False)
    img = SafeProductImageField(required=False, allow_null=True)

    class Meta:
        model = Product
        fields = ["name", "stock", "price", "is_active", "img", "categories", "suppliers", "color", "size"]
        # Cross-field price validation is handled below, including PATCH fallbacks.
        validators = []

    def validate_name(self, value):
        if not value or len(value.strip()) < 2:
            raise serializers.ValidationError("El nombre debe tener al menos 2 caracteres.")
        return value.strip()

    def validate(self, attrs):
        if self.instance is not None and "stock" in attrs:
            raise serializers.ValidationError({"stock": "Use la acción update_stock para ajustar existencias."})
        if self.instance is None and "stock" not in attrs:
            raise serializers.ValidationError({"stock": "Este campo es requerido."})
        active = attrs.get("is_active", self.instance.is_active if self.instance else True)
        price = attrs.get("price", self.instance.price if self.instance else Decimal("0"))
        if active and price <= 0:
            raise serializers.ValidationError({"price": "El precio debe ser mayor a cero para productos activos."})
        stock = attrs.get("stock", self.instance.stock if self.instance else 0)
        if stock == 0 and len(attrs.get("categories", [])) > 3:
            raise serializers.ValidationError("Un producto sin stock no debería estar en más de 3 categorías.")
        return attrs

    @transaction.atomic
    def create(self, validated_data):
        categories = validated_data.pop("categories", [])
        suppliers = validated_data.pop("suppliers", [])
        try:
            product = Product.objects.create(**validated_data)
        except DjangoValidationError as exc:
            raise serializers.ValidationError(exc.message_dict)
        product.categories.set(categories)
        product.suppliers.set(suppliers)
        return product

    def update(self, instance, validated_data):
        if "stock" in validated_data:
            raise serializers.ValidationError({"stock": "Use la acción update_stock para ajustar existencias."})
        database = instance._state.db or "default"
        with transaction.atomic(using=database):
            locked = Product.objects.using(database).select_for_update().get(pk=instance.pk)
            # Validate again against current price/activation/stock, not the old API snapshot.
            self.instance = locked
            self.validate(validated_data)
            categories = validated_data.pop("categories", None)
            suppliers = validated_data.pop("suppliers", None)
            for attr, value in validated_data.items():
                setattr(locked, attr, value)
            if validated_data:
                try:
                    locked.save(using=database, update_fields=[*validated_data, "update_date"])
                except DjangoValidationError as exc:
                    raise serializers.ValidationError(exc.message_dict)
            if categories is not None:
                locked.categories.set(categories)
            if suppliers is not None:
                locked.suppliers.set(suppliers)
            return locked


class ProductPublicSerializer(serializers.ModelSerializer):
    """Información vendible sin cantidades exactas ni datos de proveedores."""

    stock_available = serializers.ReadOnlyField(source="is_available")
    color_name = serializers.CharField(source="color.title", read_only=True)
    size_name = serializers.CharField(source="size.title", read_only=True)
    categories = serializers.SlugRelatedField(many=True, slug_field="name", read_only=True)

    class Meta:
        model = Product
        fields = ["id", "name", "price", "img", "stock_available", "color_name", "size_name", "categories"]


class StockAdjustmentSerializer(serializers.Serializer):
    action = serializers.ChoiceField(choices=["add", "reduce"])
    quantity = StrictIntegerField(min_value=1, max_value=2147483647)


class LowStockQuerySerializer(serializers.Serializer):
    threshold = StrictIntegerField(min_value=1, max_value=2147483647, default=10)


class ProductSerializer(ProductCreateUpdateSerializer):
    """Alias compatible del serializer de escritura."""

    pass

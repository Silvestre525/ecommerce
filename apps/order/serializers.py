from decimal import Decimal

from rest_framework import serializers

from apps.person.models import Person
from apps.product.fields import StrictIntegerField

from .models import DetailOrder, Order, OrderEvent, Payment


class DetailOrderSerializer(serializers.ModelSerializer):
    product_name = serializers.CharField(source="product_name_at_purchase", read_only=True)
    subtotal = serializers.DecimalField(max_digits=14, decimal_places=2, read_only=True)

    class Meta:
        model = DetailOrder
        fields = ["id", "product", "product_name", "product_snapshot", "quantity", "price_at_purchase", "subtotal"]
        read_only_fields = fields


class OrderEventSerializer(serializers.ModelSerializer):
    class Meta:
        model = OrderEvent
        fields = ["from_status", "to_status", "reason", "created_at"]
        read_only_fields = fields


class PaymentSerializer(serializers.ModelSerializer):
    class Meta:
        model = Payment
        fields = ["provider", "reference", "amount", "currency", "confirmed_at"]
        read_only_fields = fields


class OrderSerializer(serializers.ModelSerializer):
    class Meta:
        model = Order
        fields = ["id", "total", "currency", "status", "creation_date", "person", "expires_at", "legacy_incomplete"]
        read_only_fields = fields


class OrderDetailSerializer(OrderSerializer):
    details = DetailOrderSerializer(many=True, read_only=True)
    events = OrderEventSerializer(many=True, read_only=True)
    payment = PaymentSerializer(read_only=True)

    class Meta(OrderSerializer.Meta):
        fields = OrderSerializer.Meta.fields + [
            "customer_snapshot", "shipping_address", "inventory_released_at", "details", "events", "payment",
        ]
        read_only_fields = fields


class StrictInputSerializer(serializers.Serializer):
    def to_internal_value(self, data):
        if hasattr(data, "keys"):
            unknown = set(data.keys()) - set(self.fields)
            if unknown:
                raise serializers.ValidationError({key: "Campo no admitido." for key in sorted(unknown)})
        return super().to_internal_value(data)


class OrderItemCreateSerializer(StrictInputSerializer):
    product = StrictIntegerField(min_value=1)
    quantity = StrictIntegerField(min_value=1, max_value=10000)


class ShippingAddressSerializer(StrictInputSerializer):
    recipient = serializers.CharField(max_length=200)
    line1 = serializers.CharField(max_length=200)
    line2 = serializers.CharField(max_length=200, required=False, allow_blank=True)
    city = serializers.CharField(max_length=100)
    province = serializers.CharField(max_length=100)
    postal_code = serializers.CharField(max_length=20)
    country = serializers.CharField(min_length=2, max_length=2)

    def validate_country(self, value):
        if not value.isascii() or not value.isalpha():
            raise serializers.ValidationError("Usa un código de país de dos letras.")
        return value.upper()


class OrderCreateSerializer(StrictInputSerializer):
    person = serializers.PrimaryKeyRelatedField(queryset=Person.objects.select_related("user"), required=False)
    items = OrderItemCreateSerializer(many=True, allow_empty=False, max_length=100)
    shipping_address = ShippingAddressSerializer(required=False)


class CancellationSerializer(StrictInputSerializer):
    reason = serializers.CharField(max_length=500, required=False, allow_blank=True, default="")


class OrderTransitionSerializer(CancellationSerializer):
    status = serializers.ChoiceField(choices=["SHIPPED", "DELIVERED"])


class ManualPaymentSerializer(StrictInputSerializer):
    reference = serializers.RegexField(r"^[A-Za-z0-9_.:/-]{1,128}$", max_length=128)
    amount = serializers.DecimalField(max_digits=14, decimal_places=2, min_value=Decimal("0.01"))
    currency = serializers.ChoiceField(choices=["ARS"])

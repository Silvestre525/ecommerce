import pytest

from apps.category.models import Category
from apps.product.serializers import ProductSerializer


@pytest.mark.django_db
def test_product_serializer_valid():
    category = Category.objects.create(name="Deportes")
    data = {
        "name": "zapatillasNike",
        "stock": 4,
        "price": "25.50",
        "categories": [category.id],
    }
    serializer = ProductSerializer(data=data)
    assert serializer.is_valid(), serializer.errors
    # Preserve brand/case; validation should only strip surrounding whitespace.
    assert serializer.validated_data["name"] == "zapatillasNike"
    assert serializer.validated_data["stock"] == 4

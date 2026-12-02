from django.db import migrations, models


def deactivate_unpriced_products(apps, schema_editor):
    Product = apps.get_model("product", "Product")
    Product.objects.using(schema_editor.connection.alias).filter(
        is_active=True, price=0
    ).update(is_active=False)


class Migration(migrations.Migration):
    dependencies = [("product", "0008_remove_product_order_product_price")]

    operations = [
        # Legacy products received price=0 in 0008; do not invent a sale price.
        migrations.RunPython(deactivate_unpriced_products, migrations.RunPython.noop),
        migrations.AddConstraint(
            model_name="product",
            constraint=models.CheckConstraint(condition=models.Q(stock__gte=0), name="product_stock_nonnegative"),
        ),
        migrations.AddConstraint(
            model_name="product",
            constraint=models.CheckConstraint(condition=models.Q(price__gte=0), name="product_price_nonnegative"),
        ),
        migrations.AddConstraint(
            model_name="product",
            constraint=models.CheckConstraint(
                condition=models.Q(is_active=False) | models.Q(price__gt=0),
                name="product_active_price_positive",
            ),
        ),
    ]

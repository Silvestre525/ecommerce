import json
import os
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.db import connection
from django.db.migrations.loader import MigrationLoader


class Command(BaseCommand):
    help = "Exporta las asociaciones M2M anteriores a product.0008 sin inventar cantidades ni precios."

    def add_arguments(self, parser):
        parser.add_argument("--output", required=True, help="Archivo JSON nuevo; nunca sobrescribe archivos existentes.")

    def handle(self, *args, **options):
        historical = MigrationLoader(connection).project_state([("product", "0007_alter_product_img")])
        Product = historical.apps.get_model("product", "Product")
        through = Product._meta.get_field("order").remote_field.through
        table = through._meta.db_table
        if table not in connection.introspection.table_names():
            raise CommandError(
                "La tabla M2M histórica ya no existe. No se pueden reconstruir asociaciones; consulta un backup anterior a product.0008."
            )
        quote = connection.ops.quote_name
        product_column = through._meta.get_field("product").column
        order_column = through._meta.get_field("order").column
        with connection.cursor() as cursor:
            cursor.execute(f"SELECT {quote(order_column)}, {quote(product_column)} FROM {quote(table)} ORDER BY 1, 2")
            links = [{"order_id": order_id, "product_id": product_id} for order_id, product_id in cursor.fetchall()]
        output = Path(options["output"])
        try:
            descriptor = os.open(output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except OSError as exc:
            raise CommandError(f"No se pudo crear el archivo de exportación ({type(exc).__name__}).") from None
        with os.fdopen(descriptor, "w", encoding="utf-8") as target:
            json.dump({
                "schema": "legacy-order-product-links-v1", "source_table": table,
                "warning": "Asociaciones solamente: el esquema anterior no conserva cantidad ni precio por línea.",
                "links": links,
            }, target, ensure_ascii=False, indent=2)
            target.write("\n")
        self.stdout.write(self.style.SUCCESS(f"Asociaciones exportadas: {len(links)}. Archivo con permisos 0600."))

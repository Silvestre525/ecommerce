import json

from django.core.management.base import BaseCommand, CommandError
from django.db.models import Count

from apps.order.models import Order


class Command(BaseCommand):
    help = "Informe de sólo lectura de pedidos históricos que requieren conciliación antes de mutaciones."

    def add_arguments(self, parser):
        parser.add_argument("--limit", type=int, default=20)
        parser.add_argument("--fail-on-legacy", action="store_true")

    def handle(self, *args, **options):
        if not 1 <= options["limit"] <= 1000:
            raise CommandError("--limit debe estar entre 1 y 1000.")
        queryset = Order.objects.filter(legacy_incomplete=True)
        total = queryset.count()
        rows = queryset.annotate(line_count=Count("details")).order_by("pk").values(
            "pk", "status", "total", "currency", "line_count",
        )[:options["limit"]]
        self.stdout.write(json.dumps({
            "legacy_orders": total,
            "by_status": list(queryset.order_by("status").values("status").annotate(count=Count("pk"))),
            "sample": list(rows),
            "warning": "Sin cambios: importes, moneda, inventario y datos históricos requieren evidencia externa.",
        }, default=str, ensure_ascii=False, indent=2))
        if total and options["fail_on_legacy"]:
            raise CommandError("Hay pedidos históricos pendientes de auditoría. No se alteró ningún registro.")

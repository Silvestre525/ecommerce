from django.core.management.base import BaseCommand

from apps.order.tasks import expire_pending_orders


class Command(BaseCommand):
    help = "Cancela reservas vencidas y libera inventario exactamente una vez."

    def add_arguments(self, parser):
        parser.add_argument("--limit", type=int, default=100)

    def handle(self, *args, **options):
        expired = expire_pending_orders.run(limit=options["limit"])
        self.stdout.write(f"Reservas canceladas: {expired}")

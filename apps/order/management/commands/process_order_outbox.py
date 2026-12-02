from django.core.management.base import BaseCommand

from apps.order.tasks import process_order_outbox


class Command(BaseCommand):
    help = "Reintenta confirmaciones pendientes sin depender del broker Celery."

    def add_arguments(self, parser):
        parser.add_argument("--limit", type=int, default=100)

    def handle(self, *args, **options):
        delivered = process_order_outbox.run(limit=options["limit"])
        self.stdout.write(f"Confirmaciones entregadas: {delivered}")

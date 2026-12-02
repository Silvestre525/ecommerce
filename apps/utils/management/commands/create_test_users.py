from django.core.management.base import BaseCommand

from apps.utils.demo_data import load_demo_data


class Command(BaseCommand):
    help = "Crea exclusivamente usuarios demo_ de seeds/users.json en desarrollo/test."

    def add_arguments(self, parser):
        parser.add_argument("--reset", action="store_true", help="Restaurar sólo cuentas demo verificadas; revoca sus tokens.")
        parser.add_argument("--staff", action="store_true", help="Dar acceso staff a demo_admin (existente requiere --reset).")

    def handle(self, *args, **options):
        load_demo_data(
            reset=options["reset"], staff=options["staff"], users_only=True, stdout=self.stdout
        )
        self.stdout.write(self.style.SUCCESS("Usuarios demo listos. Credenciales sólo para desarrollo: seeds/users.json."))

from django.core.management.base import BaseCommand, CommandError

from apps.utils.demo_data import ensure_demo_environment, load_demo_data


class Command(BaseCommand):
    help = "Carga seeds JSON deterministas, exclusivamente en desarrollo/test."

    def add_arguments(self, parser):
        parser.add_argument("--clear", action="store_true", help="No admitido: nunca se borran datos generales.")
        parser.add_argument("--reset", action="store_true", help="Restaurar sólo cuentas demo y stock del catálogo demo.")
        parser.add_argument("--staff", action="store_true", help="Dar acceso staff a demo_admin (existente requiere --reset).")

    def handle(self, *args, **options):
        ensure_demo_environment()
        if options["clear"]:
            raise CommandError("--clear fue retirado para proteger los datos. Usa --reset sólo para datos demo.")
        load_demo_data(reset=options["reset"], staff=options["staff"], stdout=self.stdout)
        self.stdout.write(self.style.SUCCESS("Datos demo cargados. Credenciales de desarrollo: seeds/users.json. No se imprimen tokens."))

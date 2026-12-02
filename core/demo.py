from django.conf import settings
from django.core.management.base import CommandError


def require_demo_data():
    if settings.APP_ENV not in {"development", "test"} or not settings.ALLOW_DEMO_DATA:
        raise CommandError(
            "Demo data requires APP_ENV=development/test and ALLOW_DEMO_DATA=true."
        )


class DemoCommandMixin:
    def handle(self, *args, **options):
        require_demo_data()
        return super().handle(*args, **options)

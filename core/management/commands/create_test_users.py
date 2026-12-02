from apps.utils.management.commands.create_test_users import Command as DomainCommand
from core.demo import DemoCommandMixin


class Command(DemoCommandMixin, DomainCommand):
    pass

from apps.utils.management.commands.load_sample_data import Command as DomainCommand
from core.demo import DemoCommandMixin


class Command(DemoCommandMixin, DomainCommand):
    pass

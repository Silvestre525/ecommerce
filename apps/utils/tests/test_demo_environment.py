import pytest
from django.core.management.base import CommandError

from apps.utils.demo_data import ensure_demo_environment
from core.demo import require_demo_data


@pytest.mark.parametrize("environment", [
    "development", "test", "production", "staging", "local", "dev", "testing", "", "Development", " test ", None,
])
@pytest.mark.parametrize("debug", [True, False])
@pytest.mark.parametrize("opt_in", [True, False])
def test_domain_guard_matches_core_without_database(settings, environment, debug, opt_in):
    settings.APP_ENV = environment
    settings.DEBUG = debug
    settings.ALLOW_DEMO_DATA = opt_in
    allowed = environment in {"development", "test"} and opt_in
    for guard in (ensure_demo_environment, require_demo_data):
        if allowed:
            guard()
        else:
            with pytest.raises(CommandError):
                guard()

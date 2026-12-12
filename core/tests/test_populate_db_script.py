import os
from types import SimpleNamespace

import pytest

from scripts import populate_db


@pytest.mark.parametrize("exit_code", [0, 1, 2])
def test_docker_loader_uses_existing_command_and_propagates_exit_code(monkeypatch, exit_code):
    calls = []

    def run(command, **kwargs):
        calls.append((command, kwargs))
        return SimpleNamespace(returncode=exit_code)

    monkeypatch.setattr(populate_db.subprocess, "run", run)
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.delenv("ALLOW_DEMO_DATA", raising=False)

    assert populate_db.main([]) == exit_code
    command, options = calls[0]
    assert command == [
        "docker", "compose", "exec", "-T", "-e", "ALLOW_DEMO_DATA=true",
        "web", "python", "manage.py", "load_sample_data",
    ]
    assert options["cwd"] == populate_db.PROJECT_ROOT
    assert options["env"]["APP_ENV"] == "production"
    assert "ALLOW_DEMO_DATA" not in os.environ
    assert options["check"] is False


@pytest.mark.parametrize("environment", ["development", "test", "production"])
def test_local_loader_preserves_environment_and_only_opts_in_for_child(monkeypatch, environment):
    calls = []

    def run(command, **kwargs):
        calls.append((command, kwargs))
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(populate_db.subprocess, "run", run)
    monkeypatch.setenv("APP_ENV", environment)
    monkeypatch.setenv("ALLOW_DEMO_DATA", "false")

    assert populate_db.main(["--local"]) == 0
    command, options = calls[0]
    assert command == [populate_db.sys.executable, "manage.py", "load_sample_data"]
    assert options["cwd"] == populate_db.PROJECT_ROOT
    assert options["env"]["APP_ENV"] == environment
    assert options["env"]["ALLOW_DEMO_DATA"] == "true"
    assert os.environ["ALLOW_DEMO_DATA"] == "false"


@pytest.mark.parametrize("argv", [[], ["--local"]])
def test_loader_does_not_supply_app_environment_when_missing(monkeypatch, argv):
    def run(command, **kwargs):
        assert "APP_ENV" not in kwargs["env"]
        return SimpleNamespace(returncode=1)

    monkeypatch.delenv("APP_ENV", raising=False)
    monkeypatch.setattr(populate_db.subprocess, "run", run)
    assert populate_db.main(argv) == 1


def test_missing_docker_reports_error_without_local_fallback(monkeypatch, capsys):
    calls = []

    def run(command, **kwargs):
        calls.append(command)
        raise FileNotFoundError

    monkeypatch.setattr(populate_db.subprocess, "run", run)
    assert populate_db.main([]) == 1
    assert len(calls) == 1
    assert "No se pudo iniciar el cargador" in capsys.readouterr().err


@pytest.mark.parametrize("flag", ["--reset", "--clear", "--staff"])
def test_loader_does_not_offer_reset_delete_or_privilege_options(monkeypatch, flag):
    def run(*args, **kwargs):
        pytest.fail("An unsupported option must not invoke the loader")

    monkeypatch.setattr(populate_db.subprocess, "run", run)
    with pytest.raises(SystemExit) as error:
        populate_db.main([flag])
    assert error.value.code == 2

#!/usr/bin/env python3
"""Load fictional development data using the existing protected Django command."""

import argparse
import os
from pathlib import Path
import subprocess
import sys


PROJECT_ROOT = Path(__file__).resolve().parents[1]


def main(argv=None):
    parser = argparse.ArgumentParser(
        description=(
            "Carga datos ficticios sin borrar datos existentes. "
            "Requiere APP_ENV=development/test; nunca cambia el entorno a desarrollo."
        )
    )
    parser.add_argument(
        "--local",
        action="store_true",
        help="Usar el Python actual y los servicios locales en lugar de Docker Compose.",
    )
    args = parser.parse_args(argv)
    env = os.environ.copy()
    if args.local:
        command = [sys.executable, "manage.py", "load_sample_data"]
        env["ALLOW_DEMO_DATA"] = "true"
    else:
        command = [
            "docker", "compose", "exec", "-T", "-e", "ALLOW_DEMO_DATA=true",
            "web", "python", "manage.py", "load_sample_data",
        ]

    try:
        return subprocess.run(command, cwd=PROJECT_ROOT, env=env, check=False).returncode
    except OSError:
        print(
            "No se pudo iniciar el cargador. Comprobar Docker y su acceso al daemon, "
            "o usar --local con un entorno Python preparado.",
            file=sys.stderr,
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

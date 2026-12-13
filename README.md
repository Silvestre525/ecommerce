# Ecommerce API

Backend de indumentaria con Django REST Framework, PostgreSQL, Redis y Celery. Se mantiene como **monolito modular**, con servicios para operaciones comerciales y restricciones de integridad en la base de datos.

## Documentación

- [Guía de arranque local con Docker en Linux y Windows](docs/local_setup.md).
- [Cambios, decisiones técnicas y pendientes](docs/backend_hardening.md).
- [Contrato de API y flujo del frontend](docs/api_guide.md).
- [Despliegue en servidores Linux, seguridad, healthchecks y CI](docs/deployment.md).
- [Facturación: límites e integración pendiente](docs/billing.md).
- [Auditoría de dependencias y versiones corregidas](docs/security_audit.md).
- [Seeds y credenciales exclusivamente de desarrollo](seeds/README.md).
- [Autenticación, recuperación y verificación de email](apps/person/README.md).

OpenAPI: `/api/schema/`; Swagger: `/api/docs/`; ReDoc: `/api/redoc/`.

## Funcionalidad implementada

- Catálogo público paginado con precios y detalle por producto.
- Productos por combinación talle/color; ajustes de stock auditados y seguros ante concurrencia.
- Referencias paginadas de colores y talles sólo para Administrador; IDs explícitos de categorías/proveedores en el detalle privado.
- Checkout transaccional, agrupación de productos repetidos y clave de idempotencia obligatoria.
- Reservas de inventario con vencimiento, cancelación idempotente e historial de estados.
- Snapshots de cliente, producto, precio y dirección opcional.
- Registro administrativo de pagos conciliados manualmente; no procesa tarjetas ni sustituye una pasarela.
- Tokens Token/Bearer con caducidad, cierre de sesión, recuperación de contraseña y verificación de email.
- Confirmaciones por correo con outbox persistente y reintentos.
- Configuración de producción, contenedores no-root y CI con PostgreSQL.

**No presentar como integraciones terminadas:** la pasarela de pagos/webhooks, los reembolsos, la logística y el adaptador real AFIP requieren configuración y desarrollo adicional. La emisión fiscal está deshabilitada y bloqueada por defecto.

## Inicio local con Docker

Linux es el entorno objetivo de ejecución. Para desarrollo se puede usar Docker Engine en Linux o Docker Desktop con contenedores Linux en Windows/WSL 2, con la misma imagen y Compose. Seguir la [guía de arranque local para ambos sistemas](docs/local_setup.md); para producción, la [guía de servidores Linux](docs/deployment.md).

El stack se verificó en contenedores Linux sobre Windows/WSL 2; aún no se validó este arranque en un host Linux nativo.

Antes de actualizar una base existente, leer el procedimiento de migración en [backend_hardening.md](docs/backend_hardening.md). No ejecutar los comandos siguientes sin verificar a qué proyecto y volúmenes apuntan.

```sh
# Bash/sh (Linux): no sobrescribir un entorno existente.
test -f .env || cp .env.example .env
# En PowerShell, usar el paso equivalente de docs/local_setup.md.
# Configurar entorno, clave, credenciales y hosts antes de continuar.
docker compose config --quiet
docker compose up --build -d --wait --wait-timeout 120
docker compose ps -a
```

Compose ejecuta migraciones y collectstatic mediante jobs separados. Publica la API en `http://localhost:8000`; no publica PostgreSQL ni Redis. Para desarrollo, configurar `APP_ENV=development`, `DEBUG=true` si se necesita servir media desde Django y `ALLOW_DEMO_DATA=true` sólo al cargar demos.

```sh
docker compose exec -e ALLOW_DEMO_DATA=true web python manage.py load_sample_data
```

Alternativa con Python 3 en el host: `python3 scripts/populate_db.py` en Linux o `python scripts/populate_db.py` en Windows. El script usa Docker por defecto; ver [datos ficticios y ejecución sin Docker](seeds/README.md#script-multiplataforma-para-poblar-la-base).

Las cuentas `demo_admin` y `demo_visitante` usan la contraseña **pública de desarrollo** `Demo-Only-Local-2026!`. Nunca habilitarlas en producción. La carga no borra datos ni resetea stock/contraseñas existentes por defecto. `--clear` se rechaza.

## Pruebas aisladas

En un entorno Python con `requirements.txt` instalado:

```sh
python -m pytest --ds=core.test_settings -q
python manage.py check --settings core.test_settings
python manage.py makemigrations --check --dry-run --noinput --settings core.test_settings
python manage.py spectacular --validate --fail-on-warn --settings core.test_settings --file /tmp/ecommerce-schema.yml
```

SQLite omite deliberadamente las pruebas de bloqueo concurrente. Con binarios PostgreSQL 15 instalados y como usuario no-root:

```sh
python scripts/test_postgres.py
```

Este script crea un cluster nuevo sin TCP y con socket privado, ejecuta la suite y lo elimina; no utiliza `DB_*` ni servidores existentes. Para otra versión: `--pg-bin /ruta/a/binarios`.

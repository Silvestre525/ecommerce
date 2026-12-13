# Levantar Ecommerce en desarrollo local

Guía para el **backend** Django en **Linux y Windows**. El frontend se ejecuta
por separado. El camino recomendado es Docker Compose: no hace falta instalar
Python, PostgreSQL, Redis ni Celery directamente en el host.

**Linux es el entorno objetivo de los contenedores y los servidores.** Windows
se utiliza como host de desarrollo mediante Docker Desktop/WSL 2: no se ejecuta
Celery nativamente en Windows. El mismo `Dockerfile` y `docker-compose.yml`
se usan en ambos hosts, sin rutas Windows ni bind mounts del código.
Para servidores Linux con tráfico real, seguir [deployment.md](deployment.md),
no copiar la configuración HTTP de desarrollo de esta guía.

## 1. Requisitos por sistema operativo

Requisitos comunes:

- Docker Compose v2. Se comprobó con Docker 28.3.2 y Compose 2.39.1.
- Puerto local `8000` libre.
- Internet para descargar imágenes y dependencias en el primer build.
- Ejecutar los comandos desde la raíz de `ecommerce`, donde están
  `manage.py` y `docker-compose.yml`.

### Linux: Docker Engine y Compose

Instalar Docker Engine y el plugin Compose v2 siguiendo las instrucciones
oficiales para la distribución: <https://docs.docker.com/engine/install/>.
No usar el antiguo comando `docker-compose` v1.

Desde la raíz del repositorio, en Bash/sh:

```sh
docker version
docker compose version
docker info --format '{{.OSType}}'
```

`docker version` debe mostrar cliente y servidor; el tipo de SO debe ser
`linux`. En instalaciones con systemd, si el servicio no está iniciado:

```sh
sudo systemctl enable --now docker
```

Usar un usuario autorizado para acceder al daemon, o el procedimiento rootless
oficial. La pertenencia al grupo `docker` otorga privilegios equivalentes a root:
no añadir usuarios no confiables ni abrir permisos del socket con `chmod 666`.
Docker Desktop no es necesario en Linux.

### Windows: Docker Desktop y WSL 2

Instalar/iniciar Docker Desktop con backend WSL 2 y motor de contenedores
**Linux**, no Windows containers. En PowerShell:

```powershell
Set-Location C:\Users\Silvestre\Documents\ecommerce
docker version
docker compose version
docker info --format '{{.OSType}}'
```

El tipo de SO también debe ser `linux`. Si no puede conectar al daemon, abrir
Docker Desktop y esperar a que termine de iniciar. Si se trabaja desde una
distribución WSL, habilitar su integración en Docker Desktop y utilizar las
instrucciones Bash/sh de Linux dentro de esa terminal.

Salvo los bloques identificados como específicos de un sistema, los comandos
`docker compose ...` de los pasos siguientes son iguales en Linux y PowerShell.

## 2. Preparar el entorno sin sobrescribirlo

Si ya existe `.env`, conservarlo y revisar sus valores. Para crearlo sólo cuando
falta, en **Linux (Bash/sh)**:

```sh
test -f .env || cp .env.example .env
chmod 600 .env
```

En **Windows (PowerShell)**:

```powershell
if (!(Test-Path .env)) { Copy-Item .env.example .env }
```

En WSL o Git Bash, usar la sintaxis Bash/sh; `chmod` no sustituye las ACL de
Windows si el archivo está en una unidad NTFS compartida.

Editar `.env` y asegurar estos valores **exclusivamente de desarrollo local**:

```dotenv
APP_ENV=development
DEBUG=false
DJANGO_LOAD_DOTENV=false
ALLOWED_HOSTS=localhost,127.0.0.1
ALLOW_DEMO_DATA=false
SECURE_SSL_REDIRECT=false
SESSION_COOKIE_SECURE=false
CSRF_COOKIE_SECURE=false
SECURE_HSTS_SECONDS=0
TRUST_PROXY_HEADERS=false
LOG_TO_FILE=false
DB_SSLMODE=prefer
EMAIL_BACKEND=django.core.mail.backends.console.EmailBackend
```

Además, definir valores propios, no vacíos, para `SECRET_KEY`, `DB_NAME`,
`DB_USER` y `DB_PASSWORD`. Compose los exige incluso en desarrollo.
Para generar una clave aleatoria sin instalar Python en el host:

```sh
docker run --rm python:3.11-slim-bookworm python -c "import secrets; print(secrets.token_urlsafe(64))"
```

Copiar el resultado a `SECRET_KEY` y no versionar `.env`. No publicar claves,
contraseñas ni la salida completa de `docker compose config`.

Consideraciones:

- Compose reemplaza `DB_HOST` por `db`, `DB_PORT` por `5432`, `REDIS_HOST`
  por `django_redis` y `REDIS_PORT` por `6379`. No hace falta publicar esos puertos.
- Si existen overrides `CACHE_URL`, `CELERY_BROKER_URL` o
  `CELERY_RESULT_BACKEND`, quitarlos si no son necesarios, o apuntarlos al
  servicio interno `django_redis`, **no a `localhost`** dentro del contenedor.
- El backend de correo de consola no envía mensajes reales: los escribe en los
  logs del proceso que los genera. Puede incluir enlaces/tokens de desarrollo;
  no compartir esos logs. Para envío real se necesita configurar SMTP.
- Para probar imágenes subidas a `/media/`, usar `DEBUG=true` en desarrollo.
  Los estáticos del admin funcionan con `DEBUG=false` mediante WhiteNoise.
- Para un frontend en `http://localhost:3000`, configurar
  `CORS_ALLOWED_ORIGINS=http://localhost:3000`,
  `CSRF_TRUSTED_ORIGINS=http://localhost:3000` y
  `FRONTEND_URL=http://localhost:3000`. Si usa otro puerto u origen, ajustarlos;
  las listas de orígenes se separan por comas. `localhost` y `127.0.0.1` no son
  el mismo origen para el navegador.

No usar estos ajustes HTTP, datos demo ni correo de consola en producción.
Consultar [deployment.md](deployment.md) para ese entorno.

## 3. Construir y levantar

Antes de operar sobre una instalación existente, confirmar el proyecto Compose,
los volúmenes y los backups. PostgreSQL conserva su configuración inicial en el
volumen: cambiar credenciales en `.env` no modifica usuarios de una BD existente.

Con Docker iniciado y `.env` configurado según los pasos anteriores, ejecutar
**desde la raíz de `ecommerce`**. Estos comandos son iguales en Linux y Windows
(PowerShell):

```sh
docker compose config --quiet
docker compose up --build -d --wait --wait-timeout 120
docker compose ps -a
```

- `--build` reconstruye la imagen para incluir el código y los endpoints actuales.
- `-d` deja el backend ejecutándose en segundo plano al cerrar la terminal.
- `--wait --wait-timeout 120` espera hasta 120 segundos a que los servicios
  arranquen y sus healthchecks configurados estén saludables; no limita el build.

Esto levanta el stack completo: API, PostgreSQL, Redis, worker, Beat y los jobs
previos de migraciones/estáticos. No hace falta ejecutar `runserver`, levantar
servicios manualmente ni aplicar migraciones aparte para el arranque normal.
Al terminar, abrir <http://localhost:8000/api/docs/> y realizar las comprobaciones
del paso 4. No se cargan datos demo automáticamente.

Si el build tarda mucho la primera vez, dejarlo terminar y revisar errores antes
de continuar. El arranque crea:

| Servicio | Función | Estado esperado |
| --- | --- | --- |
| `db` | PostgreSQL 15 | `Up (healthy)` |
| `django_redis` | Redis 7.4.7: caché, broker y resultados | `Up (healthy)` |
| `migrate` | Aplica migraciones | `Exited (0)` |
| `collectstatic` | Prepara estáticos persistentes | `Exited (0)` |
| `web` | API Django mediante Uvicorn | `Up (healthy)` |
| `celery_worker` | Ejecuta tareas asíncronas | `Up`, sin reinicios |
| `celery_beat` | Programa tareas periódicas | `Up`, sin reinicios |

**`Exited (0)` en los dos jobs es correcto**, no deben quedar ejecutándose.
`--wait` no certifica que Celery procese tareas: comprobarlo como indica el
paso siguiente. Sólo `web` publica un puerto, en `127.0.0.1:8000`.

## 4. Comprobar que funciona

Abrir en el navegador:

- Swagger: <http://localhost:8000/api/docs/>.
- OpenAPI: <http://localhost:8000/api/schema/>.
- Admin: <http://localhost:8000/admin/>.
- Catálogo: <http://localhost:8000/api/product/public_catalog/>.
- Liveness: <http://localhost:8000/health/live/>.
- Readiness con conexión real a BD y caché:
  <http://localhost:8000/health/ready/>.

Ambos healthchecks deben responder `200` con `{"status":"ok"}`. El catálogo
puede estar vacío en una instalación nueva: no se cargan demos automáticamente.

```sh
docker compose exec -T web python manage.py check
docker compose exec -T web python manage.py migrate --check
docker compose exec -T web python -m pip check
docker compose exec -T celery_worker celery -A core inspect ping --timeout 10
docker compose logs --no-color --tail 50 celery_worker celery_beat
```

El worker debe responder `pong`. Aproximadamente cada 60 segundos, Beat publica
`process-order-outbox` y `expire-pending-orders`; el worker debe registrar
`succeeded`. La readiness de web no comprueba workers, SMTP ni AFIP.

## 5. Datos y usuarios opcionales

Para cargar el catálogo y las cuentas demo **sólo en desarrollo**:

```sh
docker compose exec -e ALLOW_DEMO_DATA=true web python manage.py load_sample_data
```

También se puede usar el script multiplataforma del repositorio, si se tiene
Python 3 en el host. En Linux:

```sh
python3 scripts/populate_db.py
```

En Windows (PowerShell):

```powershell
python scripts/populate_db.py
```

Usa Docker por defecto; `--local` está reservado para un entorno Python con
servicios y migraciones preparados fuera de Docker. No cambia `APP_ENV` ni
modifica `.env`, y sigue bloqueado en producción. Carga ubicación, proveedores,
categorías, talles, colores, dos usuarios y tres productos; no crea pedidos,
pagos ni facturas. Detalles en [seeds/README.md](../seeds/README.md).

Usuarios: `demo_admin` y `demo_visitante`. Ambos usan la contraseña pública de
pruebas `Demo-Only-Local-2026!`. El comando no borra datos ni restablece
contraseñas/stock existentes por defecto. No usar `--clear` ni `--reset` para un
arranque normal. Ver [seeds/README.md](../seeds/README.md).

`demo_admin` tiene el rol comercial Administrador, pero no es staff ni
superusuario de Django por defecto. Para entrar al admin con una cuenta propia:

```sh
docker compose exec web python manage.py createsuperuser
```

Este comando es interactivo: elegir credenciales propias. No se creó ninguna
cuenta ni se cargaron demos durante la verificación de esta guía.

## 6. Uso diario, cambios y apagado

Para parar sin borrar datos y volver a levantar el stack:

```sh
docker compose stop
docker compose up -d --wait --wait-timeout 120
```

Para eliminar contenedores/redes conservando los volúmenes:

```sh
docker compose down
```

Luego volver a usar el procedimiento del paso 3.
**No usar `docker compose down -v` si se quieren conservar los datos.**

El Compose actual no monta el código ni tiene autoreload. Después de cambiar
código o dependencias, reconstruir y recrear:

```sh
docker compose up --build -d --wait --wait-timeout 120
```

Si se cambió `.env`, usar `docker compose up -d --wait --wait-timeout 120`;
`restart` por sí solo no recarga el entorno.
Para actualizaciones de una BD con datos importantes, seguir antes el
procedimiento de mantenimiento y backup de [deployment.md](deployment.md).

Logs acotados, sin dejar un comando en ejecución permanente:

```sh
docker compose logs --no-color --tail 100 web migrate collectstatic celery_worker celery_beat
```

## 7. Problemas encontrados y solución

### `exec /entrypoint.sh failed: No such file or directory`

En Windows, Git con `core.autocrlf=true` convertía los scripts a CRLF. Linux
interpretaba el shebang como `/bin/sh\r` y los jobs fallaban con código 127,
aunque el archivo existiera. `.gitattributes` ahora fija `*.sh text eol=lf`.
Los scripts `entrypoint.sh` y `wait-for-postgres.sh` deben guardarse en **LF**
y la imagen debe reconstruirse después. Se puede comprobar con:

```sh
git ls-files --eol entrypoint.sh wait-for-postgres.sh
```

Ambos deben indicar `w/lf` y `eol=lf`, tanto en Linux como en Windows.
Esta regla no adapta scripts a Windows: preserva el formato Linux que necesitan
los contenedores. No hace falta desactivar globalmente `core.autocrlf`, ni
modificar los scripts al desplegar en Linux. El `Dockerfile` asigna permisos de
ejecución a las copias usadas como entrypoint dentro de la imagen.

### Celery se reinicia con `kombu.exceptions.VersionMismatch`

La resolución anterior instalaba Kombu 5.7.0 junto a `redis==5.0.1`. El
transporte Redis de esa versión de Kombu exige un cliente Redis más nuevo,
aunque `pip check` no detectara el problema sin los extras correspondientes.
`requirements.txt` fija ahora `kombu[redis]==5.5.4`, compatible con Celery 5.4.0
y el cliente Redis 5.0.1. Reconstruir/recrear los contenedores; reiniciarlos con
la imagen anterior no lo corrige. No confundir el paquete Python `redis` con
la versión del servidor Redis de Compose.

### Otros fallos habituales

- **Puerto 8000 ocupado:** detener el proceso que lo usa o cambiar sólo el
  puerto del host en Compose; conservar el bind a `127.0.0.1` y actualizar URLs.
- **HTTP 400 / `DisallowedHost`:** revisar `ALLOWED_HOSTS` y recrear `web`.
- **Redirección inesperada a HTTPS:** usar explícitamente `APP_ENV=development`
  y `SECURE_SSL_REDIRECT=false` para HTTP local; revisar overrides de entorno.
- **Readiness 503:** revisar estado/logs de `db`, `django_redis` y `web`, así
  como URLs de caché y credenciales. No borrar volúmenes para ocultar el error.
- **Correo falla contra localhost:** dentro de Docker, `localhost` es el propio
  contenedor. Usar consola en desarrollo o un SMTP accesible desde Docker.
- **Cambios de código no aparecen:** reconstruir y recrear, no sólo reiniciar.

## 8. Validación realizada el 12 de diciembre de 2026

Se arrancó el stack completo en Docker Desktop para Windows con el `.env`
existente, sin modificarlo ni eliminar volúmenes preexistentes. Se crearon los
volúmenes propios del proyecto `ecommerce`. Se verificó:

- Build correcto y arranque con `--wait` terminado con código 0.
- Migraciones y collectstatic terminados con código 0.
- PostgreSQL, Redis y web saludables; worker y Beat estables.
- HTTP 200 en healthchecks, Swagger, OpenAPI, login del admin, CSS del admin,
  catálogo público y categorías públicas.
- `manage.py check`, `migrate --check` y `pip check` correctos.
- Worker con respuesta `pong`; tareas periódicas publicadas por Beat y
  completadas por el worker contra PostgreSQL y Redis reales.
- Suite aislada: **725 passed, 9 skipped, 47 subtests passed**. Se ejecutó sin
  red ni acceso a los volúmenes del stack:

  ```sh
  docker run --rm --read-only --network none --tmpfs /tmp:rw,noexec,nosuid,size=128m ecommerce:local python -m pytest --ds=core.test_settings -p no:cacheprovider -q
  ```

**Alcance de compatibilidad:** esta ejecución comprobó contenedores Linux sobre
Docker Desktop/WSL 2 en un host Windows. No se hizo en esta sesión un despliegue
en un host Linux nativo ni una validación de producción. Se espera el mismo
comportamiento de la imagen y Compose en Linux; deben repetirse allí las
comprobaciones de arranque, healthchecks y Celery antes de habilitar tráfico.

La suite usa SQLite y omite los tests exclusivos de concurrencia PostgreSQL;
no equivale a una ejecución de toda la suite sobre PostgreSQL. No se comprobó
envío SMTP, frontend, pasarela de pago ni emisión AFIP. El stack quedó iniciado
y el catálogo quedó vacío, sin cuentas demo ni superusuario creados.

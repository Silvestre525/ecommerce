# Despliegue en servidores Linux y validación

Para desarrollo, ver la [guía de arranque local en Linux y Windows](local_setup.md): incluye configuración HTTP local, diagnóstico y la validación del stack completo con PostgreSQL, Redis, worker y Beat realizada el 12 de diciembre de 2026. Las validaciones aisladas históricas de este documento se conservan como referencia y no sustituyen esa prueba de integración.

## Servidor Linux: preparación y primer arranque

Linux es el destino normal de producción. Se utiliza el mismo `Dockerfile` y
Compose que en desarrollo, pero **no el mismo `.env` ni las políticas HTTP
locales**. La validación reciente se hizo con contenedores Linux en Docker
Desktop/WSL 2 sobre Windows: todavía no acredita un despliegue en un servidor
Linux nativo ni un entorno de producción completo.

### 1. Preparar el host

- Instalar Docker Engine y el plugin Compose v2 desde la
  [documentación oficial de la distribución](https://docs.docker.com/engine/install/).
  Docker Desktop no es necesario. Mantener host, Docker e imágenes actualizados.
- Preparar un usuario de despliegue autorizado para Docker. El grupo `docker`
  concede privilegios equivalentes a root; no abrir el socket a todo el mundo.
- Obtener el repositorio y situarse en su raíz. Los comandos siguientes son
  Bash/sh y se ejecutan siempre desde el mismo directorio/proyecto Compose.
- Disponer de dominio, DNS, certificados TLS y proxy inverso antes de exponer
  tráfico. Revisar firewall: publicar sólo los puertos necesarios del proxy,
  sin exponer PostgreSQL, Redis ni el puerto interno de Django a Internet.
- Planificar almacenamiento persistente y backups de BD y media. Una
  instalación nueva no debe reutilizar volúmenes ajenos por accidente.

```sh
docker version
docker compose version
docker info --format '{{.OSType}}'
git ls-files --eol entrypoint.sh wait-for-postgres.sh
```

Se espera SO `linux`, scripts con `w/lf` y atributo `eol=lf`. `.gitattributes`
preserva LF también en checkouts Windows; no se necesita conversión al desplegar.
El `Dockerfile` configura los permisos de ejecución dentro de la imagen.

### 2. Crear y configurar el entorno de producción

No sobrescribir un `.env` existente:

```sh
test -f .env || cp .env.example .env
chmod 600 .env
```

**Editar el archivo antes de construir/arrancar.** El ejemplo es local, no una
configuración lista para producción. Como mínimo:

- `APP_ENV=production`, `DEBUG=false`, `ALLOW_DEMO_DATA=false`.
- `SECRET_KEY` aleatoria y propia de al menos 50 caracteres; `DB_NAME`,
  `DB_USER` y `DB_PASSWORD` explícitos y credenciales no compartidas con demos.
- `ALLOWED_HOSTS` con el dominio real de la API, sin esquema ni comodín `*`.
- `CORS_ALLOWED_ORIGINS`, `CSRF_TRUSTED_ORIGINS` y `FRONTEND_URL` con los
  orígenes HTTPS reales que correspondan; no conservar los localhost de pruebas.
- `SECURE_SSL_REDIRECT=true`, `SESSION_COOKIE_SECURE=true`,
  `CSRF_COOKIE_SECURE=true`, `SECURE_HSTS_SECONDS=31536000`. No arrastrar los
  overrides inseguros de la guía local. HSTS requiere HTTPS correctamente
  operativo; subdominios y preload siguen siendo opt-in.
- `TRUST_PROXY_HEADERS=true` **sólo** después de configurar un proxy controlado
  que sobrescriba `X-Forwarded-Proto`; ver la sección de proxy más abajo.
- SMTP real y remitente válidos si se necesitan correos, y servidor de archivos
  o almacenamiento de objetos para media: Django no lo sirve con `DEBUG=false`.
- AFIP y demás integraciones incompletas permanecen deshabilitadas; configurar
  credenciales no las convierte en funcionalidades listas para producción.

Compose inyecta el archivo y sustituye hosts/puertos de PostgreSQL y Redis por
los servicios internos. No apuntar URLs personalizadas de caché o Celery a
`localhost` dentro de los contenedores. No versionar secretos ni imprimir el
modelo Compose resuelto en logs compartidos.

### 3. Configurar el acceso HTTPS

El Compose publica Django únicamente en `127.0.0.1:8000`. Un proxy en el mismo
host Linux puede usar `http://127.0.0.1:8000` como upstream, terminar TLS,
conservar un `Host` permitido y sobrescribir `X-Forwarded-Proto` con el esquema
real. Si el proxy vive en otro contenedor, su `127.0.0.1` no apunta al host:
preparar explícitamente la red compartida y el upstream correspondiente.
No cambiar el bind a `0.0.0.0` para eludir ese diseño.

El proxy también debe servir media de forma segura, imponer límites de carga
y aplicar la política de acceso a healthchecks. Este repositorio no instala
ni configura automáticamente DNS, certificados o proxy.

### 4. Arrancar y verificar antes de habilitar tráfico

Sólo para una instalación nueva o seleccionada conscientemente, con el entorno
de producción ya revisado y el tráfico aún bloqueado:

```sh
docker compose config --quiet
docker compose build
docker compose up -d --wait --wait-timeout 120
docker compose ps -a
docker compose exec -T web python manage.py check
docker compose exec -T web python manage.py migrate --check
docker compose exec -T web python -m pip check
docker compose exec -T web python core/healthcheck.py
docker compose exec -T celery_worker celery -A core inspect ping --timeout 10
docker compose logs --no-color --tail 50 celery_worker celery_beat
```

Exigir `migrate` y `collectstatic` con `Exited (0)`; BD, Redis y web saludables;
worker con `pong`, sin reinicios, y tareas de Beat completadas por el worker.
La sonda `core/healthcheck.py` usa el `ALLOWED_HOSTS` configurado: no hace falta
permitir `localhost` en producción. Probar además desde el exterior el dominio
HTTPS real, la aplicación y las integraciones habilitadas. `--wait` y readiness
no certifican SMTP, media, TLS ni entrega de tareas por sí solos.

No cargar seeds demo. Crear un superusuario propio sólo si se requiere el admin:
`docker compose exec web python manage.py createsuperuser`.
Para actualizar una instalación existente, usar el procedimiento de mantenimiento
más abajo y hacer backup antes de migrar; no tratarla como un primer arranque.

## Configuración de seguridad

- `APP_ENV` por defecto es `development`, pero **el fallback de `SECRET_KEY` sólo se activa con `APP_ENV=development` o `APP_ENV=test` explícito**. Sin esa elección ni clave, el arranque falla. Cualquier otro entorno, incluido `staging`, usa defaults de producción.
- `DEBUG` por defecto es `false`; valores no reconocidos no lo activan. Fuera de development/test, `DEBUG=true` impide el arranque.
- En producción se exige una clave no vacía, de al menos 50 caracteres y sin prefijo `django-insecure-`, y `ALLOWED_HOSTS` explícito sin `*`. Generar una clave aleatoria, guardarla en el gestor de secretos y no reutilizar el ejemplo local:

  ```sh
  python -c 'from django.core.management.utils import get_random_secret_key; print(get_random_secret_key())'
  ```

- Las listas de hosts y orígenes se separan por comas. `CORS_ALLOWED_ORIGINS` configura **HTTP** mediante django-cors-headers; no equivale a `CHANNELS_ALLOWED_ORIGINS` ni a `CSRF_TRUSTED_ORIGINS`. No hay CORS global permisivo. Las credenciales CORS requieren `CORS_ALLOW_CREDENTIALS=true` explícito.
- Cookies de sesión/CSRF seguras, redirección HTTPS y HSTS de un año por defecto en producción. Se pueden configurar con `SESSION_COOKIE_SECURE`, `CSRF_COOKIE_SECURE`, `SECURE_SSL_REDIRECT`, `SECURE_HSTS_SECONDS`; los overrides inseguros deben ser excepcionales. Subdominios y preload HSTS son opt-in: no activarlos sin controlar todos los subdominios y comprender su persistencia.
- `DB_CONNECT_TIMEOUT` limita la conexión a Postgres. Usar `DB_SSLMODE=verify-full` y certificados de confianza cuando la BD sea remota; la red Compose local usa `prefer` y **no constituye TLS extremo a extremo**.

### Proxy y HTTPS

El servidor Uvicorn no confía en headers de proxy (`--no-proxy-headers`). Django tampoco los confía por defecto: `TRUST_PROXY_HEADERS=false`, `USE_X_FORWARDED_HOST=false`. Un proxy TLS debe conservar un `Host` permitido y **eliminar/sobrescribir** el `X-Forwarded-Proto` recibido del cliente antes de activar `TRUST_PROXY_HEADERS=true`. De lo contrario, un cliente podría simular HTTPS. Sin ese opt-in, terminar TLS delante de Django con redirección SSL activa puede provocar bucles.

DRF ignora `X-Forwarded-For` por defecto (`DRF_NUM_PROXIES=0`). Configurar el número exacto de proxies sólo cuando la cadena sea controlada y el proxy sanee ese header; no exponer directamente el upstream. Las clases de auth pueden mantener una política más restrictiva basada en `REMOTE_ADDR`. El proxy también debe limitar conexiones, tamaños de carga y tasas: los throttles DRF no son una defensa DDoS ni contadores atómicos exactos.

### Logs y secretos

Django y Celery usan stdout con un formatter que redacta valores secretos del entorno, URLs con credenciales, claves habituales y tokens, también en excepciones. No registrar cuerpos de peticiones, datos de pago, cookies ni credenciales: la redacción es defensa adicional, no una garantía contra cualquier formato arbitrario. Uvicorn no emite access logs por defecto para evitar query strings sensibles; configurar logs seguros en el proxy si se necesitan.

No se crea `logs/` por defecto. `LOG_TO_FILE=true` activa archivos rotados en `LOG_DIR` (10 MiB, tres backups); preparar previamente un directorio con permisos del UID 10001 y un montaje escribible si se usa con el contenedor de filesystem sólo lectura. Los logs del daemon Redis/Postgres y del proxy se gestionan separadamente.

## API: cambios de contrato

- Paginación global DRF con `core.pagination.StandardResultsSetPagination`: 20 resultados por página, `?page_size=...`, máximo 100. Los listados estándar pasan a `{count, next, previous, results}`; acciones personalizadas deben usar `paginate_queryset`/`get_paginated_response` para aprovecharla.
- Throttles globales: anónimos `100/hour`, usuarios `1000/hour`. Scopes disponibles para las clases de auth: `login=10/min`, `register=5/hour`, `login_account=10/hour`. Las vistas de autenticación aplican clases específicas; recuperación y verificación tienen además scopes dedicados.
- Redis es necesario para el cache/throttling normal. `core.exceptions.exception_handler` transforma errores Redis y de conexión/timeout que llegan a DRF en un `503` genérico, sin detalles ni traceback, con `Retry-After: 5` y `Cache-Control: no-store`. No hay fail-open: si falla el cache al comprobar el throttle, la vista no se ejecuta. Se conservan el rollback transaccional y los errores habituales de DRF; otros bugs no se ocultan como fallos de dependencia. Esto no convierte en 503 todos los errores de vistas Django ajenas a DRF. Considerar Redis dedicado/HA y políticas de capacidad según el entorno.
- `ALLOW_DEMO_DATA=false` por defecto. Los comandos `load_sample_data` y `create_test_users` están protegidos por wrappers en `core`, además de la lógica del dominio: exigen **ambos** `APP_ENV=development/test` y `ALLOW_DEMO_DATA=true`, incluso con `DEBUG=true`. `core` debe permanecer antes de las apps de dominio en `INSTALLED_APPS`. `core.demo.require_demo_data()` está disponible para nuevos comandos. No cargar seeds en producción.

## Docker Compose

Requiere Compose v2 con `service_healthy` y `service_completed_successfully`. No hay bind mount del código ni recarga. La imagen ejecuta web/jobs/workers como UID:GID `10001:10001`, con filesystem sólo lectura en Compose, capabilities eliminadas y `/tmp` temporal. Construir no necesita `SECRET_KEY` ni ejecuta Django/collectstatic.

- Postgres 15 y Redis `7.4.7-alpine` sólo están en la red `backend` interna: **sin puertos publicados**. Revisar periódicamente parches de imágenes y dependencias; fijar una versión no reemplaza el escaneo de vulnerabilidades.
- Sólo web publica `127.0.0.1:8000`. Instalar un proxy TLS delante; no cambiar a `0.0.0.0` sin revisar firewall y política de proxy.
- Web/worker tienen una segunda red para salida externa (p. ej. SMTP/facturación). DB/Redis no comparten esa red.
- El job `migrate` espera salud de Postgres y realiza la migración una vez. Web y worker esperan su finalización correcta; **no migran desde el entrypoint**.
- El job `collectstatic` escribe el volumen `static_data` en runtime; web lo monta sólo lectura y sirve estáticos con WhiteNoise.
- `media_data` es persistente y escribible por web/worker. Los volúmenes nuevos heredan directorios propiedad del UID 10001. Volúmenes antiguos o bind mounts pueden requerir corregir propietarios/permisos administrativamente; no ejecutar la aplicación como root para compensarlo. Django crea archivos con modo 0640 y directorios 0750.
- Django no sirve media en producción. Configurar un servidor de archivos o almacenamiento de objetos, preferiblemente en un origen separado, sin ejecutar contenido subido. Respaldar BD y media; Redis no sustituye una fuente durable de eventos.
- La healthcheck de web hace HTTP a `/health/ready/` en loopback, incluyendo BD/cache. No comprueba SMTP, AFIP, workers ni entrega de tareas; monitorizarlos separadamente.

### Liveness y readiness HTTP

`GET`/`HEAD /health/live/` devuelve `200` con `{"status":"ok"}` sin consultar servicios. Usarlo para comprobar que el proceso responde, no para decidir si puede atender tráfico de negocio. `GET`/`HEAD /health/ready/` ejecuta `SELECT 1` y un set/get del cache default con clave aleatoria y TTL de **5 segundos** (Redis y locmem compatibles). Devuelve el mismo `200` si funciona todo, o `503` con `{"status":"unavailable"}` si algo falla. No necesita tablas ni revela qué dependencia falló. Ambos son vistas Django sin autenticación ni throttles DRF, rechazan escrituras y envían headers no-cache. Restringir su acceso desde el proxy/firewall al ámbito operativo si procede.

Sólo las rutas exactas `health/live/` y `health/ready/` están exentas de redirección HTTPS con `SECURE_REDIRECT_EXEMPT`; el resto de la aplicación mantiene su política SSL. Esto permite sondas HTTP internas sin activar confianza en headers de proxy. Para sondas externas, usar HTTPS y un `Host` permitido.

Compose ejecuta `python core/healthcheck.py`: conecta exclusivamente a `127.0.0.1:8000`, sin proxies HTTP del entorno ni redirects, y envía como `Host` la primera entrada de `ALLOWED_HOSTS` (elimina el punto inicial de un dominio con subdominios; para `*` local usa localhost). Así funciona aunque producción no permita localhost. No amplía `ALLOWED_HOSTS`, no imprime variables/cuerpos/errores y sólo acepta `200`. La sonda tiene timeout de 10 segundos y Compose de 12 segundos; no certifica latencia de negocio ni cancela automáticamente una consulta del servidor que ya esté en curso.

Los fallos de readiness y dependencia DRF registran únicamente un mensaje fijo con `error_type`, nunca `str(exc)`, credenciales, cuerpo de request o traceback. Tras restaurar BD/cache, readiness vuelve a `200` en la siguiente sonda y los throttles vuelven a operar normalmente. Un estado Docker `unhealthy` por sí solo **no reinicia** el contenedor; el balanceador/orquestador debe retirar tráfico y aplicar su política de recuperación. No reiniciar repetidamente procesos sanos sólo porque una dependencia esté caída.

### Arranque y actualizaciones (operaciones explícitas)

Los siguientes comandos son para un entorno **nuevo o deliberadamente seleccionado**, no para descubrir/configurar servicios existentes. Verificar proyecto Compose, nombres de volúmenes, destino de BD y backups antes de ejecutarlos. No ejecutar `down -v` sobre datos que se quieran conservar.

```sh
test -f .env || cp .env.example .env
chmod 600 .env
# Editar .env: los valores de ejemplo son exclusivamente locales.
docker compose config --quiet
docker compose up --build -d
```

Para producción, cambiar `APP_ENV=production`, clave, hosts, orígenes y credenciales; preparar el proxy TLS y su opt-in antes de exponer tráfico. `.env` no se copia a la imagen; Compose inyecta el entorno. El compose exige `SECRET_KEY` explícito incluso para el ejemplo local. `DB_HOST` y `REDIS_HOST` se reemplazan por los nombres internos, por lo que el `.env.example` sirve también para procesos locales con servicios que el operador prepare por separado.

En una actualización con ventana de mantenimiento, impedir tráfico/escrituras antes de migrar, hacer backup y volver a ejecutar los jobs para la imagen nueva; no reutilizar sin revisar un job exitoso de una versión anterior:

```sh
docker compose stop web celery_worker celery_beat
docker compose build
docker compose up --force-recreate migrate collectstatic
docker compose up -d web celery_worker celery_beat
```

Comprobar la salida y el exit code de ambos jobs antes de reabrir tráfico. Esta secuencia no promete despliegue sin downtime ni rollback automático de migraciones. CI **no despliega**.

`entrypoint.sh` usa `set -eu`, `umask 027` y `exec` sin interpretar strings. Sólo espera BD con `WAIT_FOR_DB=true`. `wait-for-postgres.sh` usa las variables `DB_*`, autentica y ejecuta `SELECT 1`, con timeout configurable `DB_WAIT_TIMEOUT` (1–300 segundos; default 60) y conexiones acotadas; acepta un comando como argumentos separados, nunca mediante `eval`. La antigua interfaz host + string de comando ya no aplica.

## Celery y caída del broker

Conexiones y sockets tienen timeout de tres segundos; el worker reintenta conectar como máximo cinco veces y una publicación como máximo dos. El backend de resultados también tiene reintentos acotados. Hay límites de ejecución de tareas (270 segundos soft / 300 hard) y prefetch de uno. Una tarea más larga debe declarar límites propios justificados.

Hay que distinguir una **caída sólo del broker** de una **caída del Redis compartido**. Con broker separado, BD y cache sanos, readiness puede seguir en `200` aunque Celery no publique; los dominios deben conservar eventos en el outbox y su recuperación será posterior. Readiness no certifica salud del broker. En el Compose incluido, broker, cache/throttling y backend de resultados usan la misma instancia Redis (bases lógicas distintas, no aislamiento de disponibilidad). Si esa instancia cae, readiness devuelve `503` y los endpoints DRF cuyo throttle accede al cache devuelven `503` **antes de ejecutar la vista**: no se promete que checkout siga disponible sólo por tener outbox. Al recuperar Redis, las sondas y el tráfico se recuperan; comprobar además reconexión de worker/Beat, vaciado del outbox y expiración de reservas. No resetear cuotas ni ignorar errores del cache para simular salud.

Una publicación puede seguir fallando, incluso dentro de `transaction.on_commit`. El servicio de pedidos captura el error y conserva el **outbox durable**, con reenvío e idempotencia. Estos settings no crean un outbox, no garantizan entrega exactamente una vez ni corrigen por sí solos efectos externos duplicados. Revisar ese flujo antes de considerar el sistema listo para producción.

### Beat y reservas

`CELERY_BEAT_SCHEDULE` publica `apps.order.tasks.process_order_outbox` y `apps.order.tasks.expire_pending_orders` cada 60 segundos. No se programa ninguna tarea fiscal. El servicio `celery_beat` espera la salud de BD/Redis y el éxito de `migrate`, y hereda el usuario no-root, filesystem sólo lectura y tmpfs de `/tmp`. Guarda agenda y PID en `/tmp/celerybeat-schedule` y `/tmp/celerybeat.pid`; no necesita escribir en el código ni en un volumen persistente. Reiniciarlo o recrearlo pierde su agenda local.

Ejecutar **un único Beat por broker/entorno**. Compose declara `replicas: 1`, pero no es un bloqueo distribuido: no escalar el servicio, no arrancar otro Beat en otro proyecto y no usar `worker --beat` al mismo tiempo. Las tareas pueden solaparse o volver a entregarse: la idempotencia y los bloqueos siguen siendo responsabilidad de los servicios de órdenes. Una caída del broker retrasa la publicación; monitorizar outbox y antigüedad de reservas.

`ORDER_RESERVATION_MINUTES` es un entero de entorno, default `30`, mínimo `1`; cero, negativos y valores no enteros impiden arrancar. La tarea de expiración revisa cada minuto, por lo que la liberación no es un temporizador exacto al segundo.

### Gates AFIP (emisión deshabilitada)

Se mapean desde el entorno como booleanos fail-closed `AFIP_ENABLED=false`, `AFIP_PRODUCTION=false` y `AFIP_PRODUCTION_ENABLED=false`. Los tres quedan desactivados también en los settings de test, aunque el proceso herede flags de producción. Las pruebas fiscales pueden habilitarlos mediante `override_settings` y fake gateways.

Los nombres SDK son los documentados por billing: `AFIPSDK_ACCESS_TOKEN`, `AFIPSDK_CUIT`, `AFIPSDK_POS`, `AFIPSDK_TYPE`. Token/CUIT son cadenas vacías por defecto; punto de venta y tipo son `None` cuando se omiten o están vacíos, y enteros positivos si se proporcionan. Billing valida CUIT y los rangos fiscales completos; no hay un tipo de factura o punto de venta asumido. Configurar estos valores no habilita emisión ni construye un cliente SDK.

Variables para la configuración del operador (defaults seguros):

```dotenv
ORDER_RESERVATION_MINUTES=30
AFIP_ENABLED=false
AFIP_PRODUCTION=false
AFIP_PRODUCTION_ENABLED=false
AFIPSDK_ACCESS_TOKEN=
AFIPSDK_CUIT=
AFIPSDK_POS=
AFIPSDK_TYPE=
```

Producción exige además `APP_ENV=production` y los tres gates explícitos, pero **ni siquiera eso hace operativo el scaffold**: el adaptador actual bloquea en `check_ready()` hasta su implementación y verificación. No activar emisión como parte de este despliegue; revisar `docs/billing.md`, homologación y autorización fiscal antes de cualquier cambio.

## Tests sin servicios existentes

Crear un entorno de desarrollo o usar uno existente; estos comandos preparan `.venv` sin modificar entornos globales:

```sh
uv venv .venv
uv pip install --python .venv/bin/python -r requirements.txt
.venv/bin/python -m pytest core/tests -q
.venv/bin/python -m pytest -q
.venv/bin/ruff check core
.venv/bin/python manage.py check --settings core.test_settings
.venv/bin/python manage.py makemigrations --check --dry-run --noinput --settings core.test_settings
.venv/bin/python manage.py spectacular --validate --settings core.test_settings > /dev/null
```

`pytest.ini` selecciona `core.test_settings`: SQLite en memoria, cache locmem, channels en memoria, email locmem, uploads en memoria, hasher rápido y Celery eager con broker/backend en memoria. No lee `.env`; sustituye la configuración de servicios aunque el proceso herede variables de producción. Los módulos de settings se excluyen de la recolección pytest. No usar esos settings para servir tráfico real.

### PostgreSQL y concurrencia

`core.test_postgres_settings` hereda esos servicios en memoria y cambia **sólo la BD**. No usa ningún `DB_*` como fallback: requiere todas las variables `TEST_DB_NAME`, `TEST_DB_USER`, `TEST_DB_PASSWORD`, `TEST_DB_HOST`; `TEST_DB_PORT` por defecto es 5432. El nombre debe empezar por `test_`; eso es una protección contra errores, no una prueba de que el servidor sea descartable. Usar un servidor/usuario desechable exclusivo y permisos para crear/eliminar bases de test.

```sh
# Sólo contra un servidor desechable creado expresamente para esta validación.
TEST_DB_NAME=test_ecommerce_ci TEST_DB_USER=ecommerce_ci TEST_DB_PASSWORD=ci-only TEST_DB_HOST=127.0.0.1 TEST_DB_PORT=5432 .venv/bin/python -m pytest --ds=core.test_postgres_settings -q
```

Pytest crea `test_test_ecommerce_ci` por defecto. En cambio, ejecutar `migrate` con esos settings aplica a `TEST_DB_NAME`; nunca proporcionar una BD existente que se quiera conservar. SQLite no verifica `select_for_update` ni concurrencia PostgreSQL: esas pruebas necesitan la suite PG.

El runner `scripts/test_postgres.py` ya está disponible para crear un cluster **nuevo y privado**, sin puertos TCP (`listen_addresses=`), con socket Unix en un directorio temporal exclusivo; lo detiene y elimina al terminar. Requiere un usuario no-root y los binarios de servidor PostgreSQL (default `/usr/lib/postgresql/15/bin`, configurable con `--pg-bin`). No ejecutarlo dentro de la imagen de aplicación esperando que contenga esos binarios. Con el entorno Python del proyecto activo:

```sh
python3 scripts/test_postgres.py --timeout 600 -- -q
```

La validación final con dependencias actualizadas ejecutó `python3 scripts/test_postgres.py`: **734 passed, 47 subtests passed**, sin omisiones. Utilizó un cluster PostgreSQL temporal exclusivo, sin TCP ni servicios existentes, detenido y eliminado al finalizar. En host SQLite: **725 passed, 9 skipped, 47 subtests passed**. Las nueve pruebas omitidas en SQLite sí se ejecutaron en PostgreSQL.

La workflow `.github/workflows/ci.yml` levanta PostgreSQL 15 y Redis desechables, comprueba settings, seguridad de producción, deriva de migraciones, migración y esquema OpenAPI, y ejecuta pytest sobre PG con cobertura. Los tests usan cache/Celery en memoria; Redis tiene una prueba de conectividad separada. No se declara cobertura de outages reales sólo por tener ese servicio encendido. Ruff valida módulos seleccionados sin reformatear masivamente código ajeno a esta entrega.

## Validación Docker real, aislada

Primera validación, **anterior a la actualización de seguridad de dependencias**, con Docker cliente/servidor **28.3.3** y Compose **2.39.1**. El ID original fue `sha256:f1bf9b0722e802bbb1fac185e5bfb9b18a64887778a5cf14fc5a6cb978cfc40d`. El tag local `ecommerce:hardening-validation` se reconstruyó después: ver el resultado actualizado abajo. No se publicó ninguna imagen ni se eliminaron recursos preexistentes.

| Operación | Código de salida | Resultado |
| --- | --- | --- |
| Build, límite 300 s | `0` | Terminado en aproximadamente 74 s; pins compatibles |
| Pytest en la imagen | `0` | **725 passed, 9 skipped**, 34.15 s |
| Checks en la imagen | `0` | UID/GID 10001; dependencias, Ruff, Django, migraciones, esquema estricto y seguridad correctos |
| Validación Compose sin resolver env files | `0` | Configuración válida, sin arrancar servicios |

Build y suite ejecutados:

```sh
timeout --signal=TERM --kill-after=10s 300s docker build --tag ecommerce:hardening-validation .
timeout --signal=TERM --kill-after=10s 180s docker run --rm --read-only --network none --tmpfs /tmp:rw,noexec,nosuid,size=128m ecommerce:hardening-validation python3 -m pytest --ds=core.test_settings -p no:cacheprovider -q
```

La suite no recibió variables `--env` del host ni secretos: usó `core.test_settings` y su clave fija exclusivamente de test. La imagen establece `PYTHONUNBUFFERED=1`, `PYTHONDONTWRITEBYTECODE=1`, `PIP_NO_CACHE_DIR=1` y `DJANGO_LOAD_DOTENV=false`. `.env`, `.git` y `docs/` no existen en `/app` dentro de esa imagen; su ausencia se verificó sin leer su contenido. No se omitieron tests adicionales por falta de docs ni se alteró código para superar la ejecución.

Los checks se ejecutaron en **otro contenedor efímero** con las mismas restricciones (`--rm --read-only --network none --tmpfs /tmp:rw,noexec,nosuid,size=128m`) y únicamente estas variables explícitas:

```dotenv
APP_ENV=test
DEBUG=false
DJANGO_SETTINGS_MODULE=core.test_settings
DJANGO_LOAD_DOTENV=false
```

Dentro de ese contenedor, `sh -eu` comprobó `id` (`10001:10001`), las exclusiones indicadas y ejecutó secuencialmente estos comandos; todos terminaron con código `0`. El conjunto tenía un límite externo de 120 s:

```sh
python3 -m pip check
ruff check --no-cache core
python3 manage.py check --settings core.test_settings
python3 manage.py makemigrations --check --dry-run --noinput --settings core.test_settings
python3 manage.py spectacular --validate --fail-on-warn --settings core.test_settings --file /tmp/schema.yml
env APP_ENV=production DEBUG=false DJANGO_LOAD_DOTENV=false SECRET_KEY=nonsecret-docker-validation-only-key-83b196c27dfe5042a79e610bddcf ALLOWED_HOSTS=validation.example.invalid SECURE_HSTS_INCLUDE_SUBDOMAINS=true SECURE_HSTS_PRELOAD=true python3 manage.py check --deploy --tag security --fail-level WARNING --settings core.settings
```

La clave literal de ese último comando **no es un secreto real ni sirve para desplegar**. Sólo ejercita la validación de settings; no se proporcionaron variables de BD y el check de seguridad no abrió conexiones. `--settings core.settings` sustituye el módulo de test únicamente en ese proceso.

Compose se validó con entorno limpio y valores literales no secretos, sin imprimir el modelo ni leer `.env` (incluido el `env_file` de los servicios):

```sh
env -i PATH=/usr/local/bin:/usr/bin:/bin APP_ENV=test DEBUG=false SECRET_KEY=nonsecret-compose-validation-only DB_NAME=validation_disposable DB_USER=validation_user DB_PASSWORD=nonsecret-local-only docker compose --env-file /dev/null --project-name hardening-validation config --no-env-resolution --quiet
```

No se ejecutó `compose up`. Los contenedores de validación no publicaron puertos ni montaron archivos, directorios o volúmenes del host; SQLite y los servicios en memoria fueron los únicos backends utilizados por la suite. La construcción sí descargó la imagen base y dependencias públicas. La ejecución aislada no demuestra conectividad real entre web/worker/Beat y Postgres/Redis, permisos sobre volúmenes persistentes, ni recuperación de servicios tras outages: esas verificaciones de integración siguen correspondiendo a un entorno desechable.

## Dependencias actualizadas y auditoría de la imagen

Se verificaron en PyPI y actualizaron los ocho pins afectados por advisories, manteniendo Django en **5.2 LTS**. Se añadieron pins de pip/setuptools porque el inventario completo de la primera imagen reconstruida detectó problemas heredados de la base que no aparecían en el análisis de requirements. No se modificaron dominios ni se excluyeron avisos para conseguir un resultado limpio.

La imagen final `ecommerce:hardening-validation` tiene ID `sha256:ac3dd3202821de2316c45af4dea9b620a57b43cee9c159ad7e35dcfc3591bdf1`. El rebuild final incorporó la corrección del test hecha por el agente principal, reutilizó la capa de dependencias y terminó correctamente en **2.3 s**, dentro del límite de 300 s. La suite se ejecutó con el mismo aislamiento non-root/read-only/sin red de la primera validación; el usuario de la imagen sigue siendo `10001:10001`.

| Comprobación con versiones nuevas | Exit code | Resultado |
| --- | --- | --- |
| Auditoría `requirements.txt`, pip-audit 2.9.0 | `0` | 40 pins, **0 avisos, 0 omitidos** |
| Inventario de la imagen final comparado con el ya auditado | `0` | 72 paquetes idénticos byte a byte: el informe de **0 avisos, 0 omitidos** corresponde al mismo inventario, incluidas transitivas y herramientas de empaquetado |
| Build final | `0` | Capa de dependencias cacheada; imagen con UID/GID 10001 |
| Checks de la validación anterior con los pins nuevos | `0` | Dependencias compatibles, Ruff, Django, deriva de migraciones, esquema estricto y seguridad correctos |
| Tests de core en el entorno actualizado, validación anterior | `0` | **76 passed** |
| Suite SQLite completa dentro de la imagen final | `0` | **725 passed, 9 skipped, 47 subtests passed**; 34.45 s |

La incompatibilidad inicial de `test_raw_compatibility_is_exact` **ya está resuelta**: ahora crea un request por valor, sin cambiar aserciones ni casos negativos. Así evita reutilizar el mapping cacheado `request.headers` de DRF 3.18 después de mutar `META`. No se relajó el contrato de autenticación. La suite SQLite completa de la imagen final está verde; también pasaron PostgreSQL, los checks y el lint finales en el host.

En este último rebuild no se reinstalaron dependencias ni se repitió la consulta al servicio de advisories. El `pip freeze --all` exportado de la imagen final es idéntico al anterior, SHA256 `82959bf3fd0f39ccf1051f7dd3b8516cd2fe30e49fd20088c4ff7371e0954950`, por lo que conserva la evidencia de 0 avisos/0 omitidos del inventario auditado.

CI instala `pip-audit==2.9.0` en un entorno de herramientas separado, audita tanto los pins como el inventario real instalado (freeze con `--all`) y publica los informes JSON. El scanner falla normalmente ante avisos, sin ignores ni `continue-on-error`. Ese CI no sustituye auditar la imagen exacta antes de desplegar; ejecutar también la exportación y auditoría de Docker descritas en `security_audit.md`.

La tabla de versiones, comandos, informes temporales, transición **110 avisos → 0** y límites del análisis se documentan en `security_audit.md`. La ausencia de advisories conocidos no equivale a ausencia de riesgos, no cubre paquetes Debian ni garantiza transitivas futuras sin volver a resolver/auditar.

## Compatibilidad y verificaciones pendientes

Cambios incompatibles: listas paginadas y 429 globales; clave/hosts obligatorios según entorno; DEBUG apagado; demos con doble opt-in; no exposición de DB/Redis; no recarga/bind mount de código; proceso no-root; migraciones y estáticos como jobs; nueva interfaz del script de espera. Revisar clientes, proxy y permisos de volúmenes existentes antes de adoptar el despliegue.

La imagen final y su suite SQLite están verdes, con ejecución non-root, read-only y sin red; no se conectó a PostgreSQL/Redis existentes ni se levantó el stack Compose. El ajuste de compatibilidad del test de auth está completado. La suite PG/checks/lint finales con los pins nuevos quedan a cargo del agente principal, y la integración del stack debe validarse en un entorno desechable o CI. La concurrencia PostgreSQL anterior se ejecutó por separado con un cluster temporal exclusivo; ver también `scripts/test_postgres.py` y los resultados previos del agente principal en `backend_hardening.md`. No se silencian errores de esquema o tests desde `core`.
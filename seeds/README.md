# Seeds exclusivos de desarrollo

Estos JSON son entradas del comando `load_sample_data`, no fixtures de `loaddata`:

- `location.json`: país/provincia/ciudad resueltos por nombres y relaciones, sin IDs fijos.
- `users.json`: cuentas reservadas `demo_admin` y `demo_visitante`, con perfiles y grupos.
- `catalog.json`: catálogo determinista, precios positivos, stock normal/bajo/agotado.

Nunca usar estas credenciales fuera de desarrollo. Ambos usuarios tienen la contraseña
pública de demostración `Demo-Only-Local-2026!`; no es un secreto ni una credencial de producción.
`demo_admin` pertenece a `Administrador`, pero no es superusuario ni staff por defecto.

```sh
APP_ENV=development ALLOW_DEMO_DATA=true python manage.py load_sample_data
APP_ENV=development ALLOW_DEMO_DATA=true python manage.py create_test_users
```

Dominio y `core` exigen siempre ambas condiciones: `APP_ENV` debe ser exactamente
`development` o `test`, y `ALLOW_DEMO_DATA=True` debe estar habilitado explícitamente.
`DEBUG=True` nunca sustituye el opt-in. Producción, staging, alias como `local`/`dev`
y entornos desconocidos se rechazan incluso con DEBUG y el opt-in habilitados.

- Repetir una carga no cambia contraseñas, tokens ni stock existentes.
- `--reset` restaura sólo cuentas demo verificadas y stock del catálogo demo;
  revoca los tokens de esas cuentas. Nunca elimina cuentas/productos ajenos.
  Para productos existentes, bloquea y recarga el producto antes de validar su
  propiedad; aplica sólo el delta con `add_stock`/`reduce_stock`, auditado en
  `StockMovement`. Si hay detalles de pedidos, movimientos vinculados a pedidos o
  historial de reserva/liberación, rechaza el reset completo, aunque el stock no
  necesite cambiar. El rechazo revierte también los ajustes y resets de cuentas
  anteriores de esa ejecución. Sin `--reset`, esos productos no se modifican.
- `--staff` habilita staff sólo en `demo_admin`; para una cuenta demo existente
  se requiere también `--reset`.
- `--clear` está retirado: se rechaza sin borrar datos.
- Una colisión con una cuenta/producto ajeno o una clave natural duplicada aborta
  la transacción completa. No se usan cuentas históricas `admin`/`visitor`.
- Los comandos no crean ni imprimen tokens. Obtenerlos por `POST /api/login/`
  o su alias `POST /api/login-token/`.

## Script multiplataforma para poblar la base

Desde la raíz del repositorio, con el stack de desarrollo ya iniciado y las
migraciones aplicadas, ejecutar en **Linux**:

```sh
python3 scripts/populate_db.py
```

En **Windows (PowerShell)**:

```powershell
python scripts/populate_db.py
```

El script sólo necesita Python 3 estándar en el host; las dependencias Django
se usan dentro del servicio `web`. Ejecuta el comando `load_sample_data` existente
por Docker Compose, habilitando `ALLOW_DEMO_DATA=true` sólo para ese proceso.
No cambia `APP_ENV`, `.env`, ni arranca servicios o migra automáticamente.
Por ello, un contenedor configurado como producción sigue rechazando la carga.

Si no se tiene Python instalado en el host, el comando equivalente es idéntico
en Linux y PowerShell:

```sh
docker compose exec -T -e ALLOW_DEMO_DATA=true web python manage.py load_sample_data
```

Para una instalación **sin Docker**, activar el entorno virtual con
`requirements.txt` instalado y preparar PostgreSQL/migraciones. Configurar
explícitamente `APP_ENV=development` en el entorno o `.env`; después ejecutar:

```sh
python scripts/populate_db.py --local
```

En Linux usar `python3` si ése es el ejecutable del entorno. `--local` usa el
mismo intérprete que inició el script y la conexión `DB_*` de Django; revisar
el destino antes de cargar. No usar settings de test para poblar la base local.

### Datos cargados

| Tipo | Contenido |
| --- | --- |
| Ubicación | Argentina, Buenos Aires y CABA |
| Usuarios/perfiles | `demo_admin` y `demo_visitante`, con sus grupos |
| Proveedores | Un proveedor ficticio |
| Catálogo | Dos categorías, dos colores, dos talles y tres productos |
| Precios y stock | Precios positivos; stock normal (20), bajo (3) y agotado (0) |

Los datos proceden de los JSON de esta carpeta: se pueden revisar antes de
cargar. No se generan pedidos, pagos, facturas ni imágenes, ni se envían correos.
La carga es transaccional e idempotente: repetirla no duplica los registros y
no sobrescribe contraseñas/stock de demos ya existentes. Una colisión detectada
con registros ajenos revierte toda la operación. El script no ofrece opciones
de borrado, reset ni elevación de permisos; `demo_admin` no accede por defecto
al admin de Django. Para ese panel, crear una cuenta propia con `createsuperuser`.

La contraseña pública de ambas cuentas es `Demo-Only-Local-2026!`.
Después de cargar, comprobar el catálogo en
<http://localhost:8000/api/product/public_catalog/> o usar Swagger en
<http://localhost:8000/api/docs/>. El script devuelve el código de salida del
comando: ante un error, no informa éxito ni intenta otra base como fallback.

## Validación aislada

```sh
python -m pytest --ds=core.test_settings apps/person apps/utils apps/role -q
```

La suite usa la base SQLite en memoria y caché local definidas por core; no requiere
Redis, envío SMTP ni la base existente. Incluye llamadas HTTP reales, persistencia,
permisos, límites de login compartidos y carreras de unicidad sin mocks de BD.

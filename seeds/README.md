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

## Validación aislada

```sh
python -m pytest --ds=core.test_settings apps/person apps/utils apps/role -q
```

La suite usa la base SQLite en memoria y caché local definidas por core; no requiere
Redis, envío SMTP ni la base existente. Incluye llamadas HTTP reales, persistencia,
permisos, límites de login compartidos y carreras de unicidad sin mocks de BD.

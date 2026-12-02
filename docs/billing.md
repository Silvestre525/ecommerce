# Billing: scaffold fiscal seguro (no integración AFIP operativa)

## Alcance y límites

- No se emite al crear/pagar una orden, ni mediante señales, checkout o tareas programadas.
- No hay rutas HTTP de billing. No se modifican las URLs de core.
- `Invoice` es persistente y 1:1 con `Order`, con `PROTECT`. Conserva nombre y DNI del receptor tomados exclusivamente de `Order.customer_snapshot`, tipo de documento, moneda, total (`max_digits=14`, dos decimales) y fecha de creación de la orden; también CUIT emisor, entorno y serie fiscal. Cambiar el perfil después de crear la orden, incluso antes de emitir, no cambia la identidad fiscal que se factura. Cambiar la persona/orden después de emitir tampoco modifica los snapshots de la factura.
- No se reconstruyen datos históricos desde `order.person`: un `customer_snapshot` vacío, mal formado o sin nombre, apellido y DNI válidos se rechaza antes de reservar la serie o llamar al gateway. Los nombres deben ser texto no vacío de hasta 150 caracteres y el DNI debe ser texto de 7 u 8 dígitos. El email del snapshot no se utiliza para la factura fiscal actual. Las fixtures válidas deben proporcionar explícitamente el snapshot, no depender de un fallback.
- Se exige `legacy_incomplete=False`; un estado `PAID`, `SHIPPED` o `DELIVERED` no habilita por sí solo la emisión de una orden histórica incompleta. La auditoría/remediación de esas órdenes no está implementada por billing.
- Estados: `DRAFT`, `PROCESSING`, `ISSUED`, `FAILED`, `UNKNOWN`. La operación de emisión crea directamente una reserva `PROCESSING`; no existe todavía un editor/promotor de borradores ni una operación de reintento de `FAILED`.
- El admin y el serializer son de sólo lectura; no permiten editar total, numeración ni CAE. No se implementan notas de crédito, cancelación fiscal, PDF ni modificaciones de comprobantes emitidos.
- **`AfipGateway.check_ready()` falla con `NotImplementedError` antes de crear reservas.** No se comprobó el SDK instalado ni su API. No se construye un cliente, no se realiza ninguna llamada de red y no se afirma que exista un payload fiscal validado. El único import de `afip.models.Afip` queda dentro de `issue()`, inaccesible mientras no se implemente explícitamente el adaptador. Django, Celery, tests y el comando de inspección no necesitan el paquete AFIP.

## Configuración fail-closed

Los servicios usan `getattr`, sin depender de cambios en core. Ausencia de `AFIP_ENABLED` equivale a `False`; sólo el booleano `True` habilita. Los valores son **settings Django**, no lecturas directas de variables de entorno: deben mapearse explícitamente y parsearse estrictamente en la configuración del proyecto.

| Setting | Requisito |
| --- | --- |
| `AFIP_ENABLED` | `True` explícito; default interno `False` |
| `APP_ENV` | Homologación: `test`, `development`, `local` o `staging` |
| `AFIP_PRODUCTION` | Default `False`; booleano estricto |
| `AFIP_PRODUCTION_ENABLED` | Para producción: `True`, además de `AFIP_PRODUCTION=True` y `APP_ENV='production'` |
| `AFIPSDK_CUIT` | 11 dígitos, sin separadores; validar además su condición fiscal real |
| `AFIPSDK_POS` | Entero 1..99999, sin valor fiscal asumido |
| `AFIPSDK_TYPE` | Entero 1..999; confirmar el comprobante permitido al emisor |

Los gates de producción **todavía no están agregados por billing a core**; si faltan, producción permanece bloqueada. El adaptador futuro deberá leer el token configurado (el trabajo original usaba `AFIPSDK_ACCESS_TOKEN`), validar sus credenciales y no registrarlas en logs. Ningún secreto debe incluirse en el código ni exponerse al frontend. Habilitar settings no convierte este scaffold en una integración operativa.

Antes de completar la integración hay que confirmar con responsable fiscal:

- Ropa corresponde a bienes, **Concepto 1**, no a servicios (2). El contrato interno fija concepto 1; no hay fechas de servicios inventadas.
- Tipo de comprobante, punto de venta habilitado, condición de IVA del emisor/receptor, impuestos, identificación y datos obligatorios vigentes. No asumir que factura C / tipo 11 sirve para cualquier comercio.
- Este servicio sólo acepta ARS, total positivo y DNI de 7 u 8 dígitos (tipo interno 96). CUIT, consumidor final sin DNI, otras monedas y condiciones impositivas requieren trabajo fiscal adicional. La validación sintáctica no certifica un DNI/CUIT.
- La representación de ARS en la API fiscal (por ejemplo `PES`), cotización, fecha fiscal, precisión decimal, CAE/vencimiento y estructura de respuestas deben verificarse con la versión real del SDK y homologación. El contrato interno usa `Decimal`, nunca presupone un payload con `float`.
- Completar `get_last_voucher`, `issue` y la recuperación por número con la operación real **`getVoucherInfo`**, verificando su firma y respuesta en documentación/versiones efectivas. No retornar `AuthorizedVoucher` hasta verificar CUIT/entorno/serie/número, documento/DNI, total, moneda y autorización. Sólo mapear una respuesta explícitamente definitiva sin autorización a `DefinitiveRejection`; errores de transporte y respuestas ambiguas no lo son.

El adaptador real enviará datos fiscales personales a un tercero y puede tener costes/rate limits. Su habilitación exige revisión de privacidad, credenciales, entorno, pruebas de homologación y autorización operativa.

## Persistencia, serialización y resultados inciertos

1. Para emitir o reconciliar se exige **autenticado + activo + `is_staff` + (`is_superuser` o pertenencia al grupo exacto `Administrador`)**. `is_staff` por sí solo no equivale al rol Administrador; pertenecer al grupo sin ser staff tampoco habilita la operación. Un superusuario también debe estar activo, autenticado y ser staff: no hay bypass para usuarios inactivos. La tarea vuelve a cargar y autorizar al solicitante con la misma regla; no acepta ejecución sin `actor_id`.
2. Bloquear la orden y rechazar órdenes con factura previa salvo devolver una ya `ISSUED`. Para una nueva emisión, exigir `legacy_incomplete=False`, estado `PAID`/`SHIPPED`/`DELIVERED` (sin depender de un enum) y un `customer_snapshot` válido; no consultar el perfil actual para completar datos faltantes.
3. Crear/bloquear la fila `FiscalSequence`, única por CUIT + entorno + punto de venta + tipo. Guardar una reserva persistente con `active_invoice` antes de consultar o emitir. No se mantiene una transacción DB abierta durante la red.
4. Consultar el último comprobante, rechazar retrocesos frente al último confirmado localmente y guardar `requested_number = último + 1` **antes del envío**. `numero_factura` sólo se asigna tras confirmar autorización; su unicidad legal condicional sólo aplica cuando no es NULL.
5. Un resultado autorizado se valida contra el snapshot completo y se persiste como `ISSUED` con CAE, vencimiento y número; entonces se libera la serie.
6. Si falla la consulta previa al envío, o hay un rechazo explícitamente definitivo, queda `FAILED` y se libera la serie. Tampoco se reintenta esa orden automáticamente.
7. Timeout, error genérico al enviar o respuesta inválida: `UNKNOWN`, sin reemisión y sin liberar la serie. Una muerte abrupta de worker o un fallo al persistir la respuesta puede dejar `PROCESSING`; ese estado **también bloquea** hasta reconciliación. No hay expiración por tiempo ni liberación automática de reservas.

`procesar_factura_afip` tiene `max_retries=0`, no usa `self.retry` ni autoretry. Una entrega duplicada no vuelve a enviar una orden ya `PROCESSING`/`UNKNOWN`/`FAILED`/`ISSUED`.

Las transacciones de reserva deben confirmarse antes de cualquier envío: los servicios **rechazan invocaciones dentro de `transaction.atomic` / `ATOMIC_REQUESTS`**. Al diseñar una futura vista, deberá respetarse esa frontera. PostgreSQL/bloqueo de filas es obligatorio para operar; SQLite sólo se permite con `APP_ENV='test'` y no demuestra corrección concurrente.

La serialización cubre emisores que utilizan esta misma base/servicio. Si otro sistema utiliza la misma serie fiscal, se necesita coordinación externa; no se garantiza exclusividad frente a emisores ajenos.

## Uso interno y recuperación manual

Los nombres canónicos son `services.py` y `tasks.py`; `service.py` y `task.py` preservan los imports anteriores.

`demo_admin` es una cuenta de demostración, no un superusuario por defecto. Su grupo `Administrador` no implica `is_staff`: para otorgar ese acceso en desarrollo se usa `create_test_users --staff` (si la cuenta ya existe, requiere además `--reset`). Los comandos demo están restringidos a `APP_ENV=development/test` y `ALLOW_DEMO_DATA=True`; no son un mecanismo de alta de administradores en producción. `--staff` no convierte la cuenta en superusuario ni omite los gates fiscales de billing.

En un shell Django, con un administrador obtenido desde la base, fuera de una transacción externa:

```python
from apps.billing.services import emitir_factura_para_orden, reconciliar_factura

# No funcionará con AfipGateway hasta implementar/verificar el adaptador real.
invoice = emitir_factura_para_orden(order_id, actor=admin_user)

# Nunca emite: consulta exclusivamente el número reservado.
invoice = reconciliar_factura(
    invoice_id,
    actor=admin_user,
    note="Incidente y evidencia de la verificación manual",
)
```

Ante `UNKNOWN` o un `PROCESSING` abandonado:

1. Detener/confirmar la terminación del worker original y revisar el incidente. No reenviar ni modificar el CAE/total por admin o SQL.
2. Inspeccionar el estado sin red:
   ```sh
   python3 manage.py billing_inspect 123
   ```
   El comando no altera datos ni imprime el DNI/token.
3. Con un adaptador verificado, consultar por el número reservado y exigir coincidencia exacta de documento, total, moneda y serie; sólo esa coincidencia permite `UNKNOWN/PROCESSING -> ISSUED` y libera la serie. Se registra administrador y nota de reconciliación.
4. Un comprobante no encontrado **no prueba** que la solicitud original no pueda terminar después. No se libera ni reenvía automáticamente. Sin número reservado, sin evidencia suficiente o con discrepancias, permanece bloqueada la serie y se requiere un procedimiento fiscal adicional todavía no implementado. Cambios de configuración/serie también se rechazan durante la reconciliación.

## Migraciones y validación

`billing/0001_initial` depende de **`order/0005_checkout_integrity`**. El despliegue y los tests deben aplicar también las migraciones del padre que incorporan el contrato actual de `Order` (`total` de 14 dígitos, `currency`, `customer_snapshot` y `legacy_incomplete`). No ejecutar migraciones sobre una base existente como parte de esta entrega; planificar primero backup y despliegue con el padre.

Pruebas sin red ni SDK, con fake gateway y base SQLite en memoria:

```sh
python3 manage.py check --settings=core.test_settings
python3 manage.py makemigrations billing --check --dry-run --settings=core.test_settings
python3 manage.py test apps.billing --settings=core.test_settings --noinput
```

Las pruebas de concurrencia de filas se omiten en SQLite. Para comprobarlas usar únicamente PostgreSQL **descartable** y los `TEST_DB_*` exigidos por `core.test_postgres_settings`:

```sh
python3 manage.py test apps.billing.tests.BillingConcurrencyTests --settings=core.test_postgres_settings --noinput
```

No utilizar credenciales `DB_*` de una base existente. Las pruebas cubren duplicados, bloqueo de series, snapshots, restricciones legales, gates, fallos previos al envío, rechazo definitivo, timeout/UNKNOWN, muerte de worker, recuperación sin emisión, validación de DNI/total, admin y serializer de sólo lectura. Sin la migración padre el runner normal queda bloqueado por dependencia faltante; eso no debe ocultarse generando otra migración de Order desde billing.

### Validación de esta entrega

- En la validación previa al ajuste de roles, con `order/0005_checkout_integrity` y `order/0006_checkout_fields` ya disponibles, el runner normal `python3 manage.py test apps.billing --settings=core.test_settings --noinput` ejecutó **32 tests: 30 correctos y 2 de concurrencia omitidos** por SQLite. Se aplicaron las migraciones reales en la base de test en memoria, sin padre sintético ni deshabilitar migraciones.
- Tras corregir la autorización, la validación enfocada `python3 manage.py test apps.billing.tests.ConfigurationTests apps.billing.tests.BillingServiceTests --settings=core.test_settings --noinput` ejecutó **34 tests, todos correctos**. Incluye staff sin grupo denegado, Administrador/superusuario sin staff denegado, usuario inactivo sin bypass y superusuario activo staff admitido sin grupo; los rechazos se comprueban tanto en emisión como en reconciliación. Las fixtures de servicios usan un usuario staff del grupo `Administrador`, no un superusuario. No se reejecutaron las pruebas de concurrencia en esta revisión.
- `python3 manage.py check --settings=core.test_settings`: correcto.
- `python3 manage.py makemigrations billing --check --dry-run --settings=core.test_settings`: sin cambios pendientes en billing; `0001_initial` incluye el total de 14 dígitos y mantiene su dependencia de `order/0005_checkout_integrity`.
- Las regresiones adicionales verifican que cambiar nombre, apellido, DNI y email del perfil antes de emitir no altera el snapshot de la orden ni la identidad fiscal emitida; que los snapshots faltantes/inválidos no recurren al perfil actual; que los tres estados facturables rechazan `legacy_incomplete=True` antes del gateway; y que se persiste/serializa un total de `999999999999.99`.
- Sintaxis de los archivos Python de billing y `git diff --check`: correctos.
- No se validaron el SDK/red AFIP ni la concurrencia PostgreSQL; deben verificarse antes de una habilitación real. No se tocó ninguna base existente ni se modificaron archivos de Order.

# Mejoras del backend: implementación, operación y pendientes

## 1. Alcance y decisiones

Se mantiene **Django REST Framework como monolito modular**. No se introducen microservicios ni una capa genérica adicional sobre el ORM. La prioridad fue cerrar seguridad, integridad comercial y recuperación ante fallos, con pruebas reproducibles.

Responsabilidades:

- Vistas: HTTP, permisos y selección de contratos.
- Serializers: validación de entrada y representación.
- Servicios: checkout, cancelación, confirmación manual de pago y transiciones.
- QuerySets/managers: filtros y consultas optimizadas.
- Modelos/constraints: invariantes persistentes y relaciones protegidas.
- Tasks/outbox: ejecución asíncrona, reintentos y mantenimiento.

**No se modificó ninguna base de datos existente ni se cargaron usuarios en un entorno real.** Las pruebas usan SQLite en memoria y PostgreSQL temporal. Las migraciones nuevas se entregan para ser revisadas/aplicadas por el operador. No se editaron migraciones históricas.

La entrega corrige los flujos internos y deja bases para nuevas integraciones. **No constituye una certificación de producción ni una integración real de cobro, logística o AFIP.**

## 2. Registro de hallazgos y cambios

| Hallazgo | Implementación | Estado/límite |
| --- | --- | --- |
| Sobreventa por lecturas concurrentes | Bloqueo de productos en orden estable, transacción y descuento SQL condicionado | Corregido; pruebas PostgreSQL |
| Producto repetido en `items` | Agrupación y validación acumulada antes de reservar | Corregido |
| Cliente declara `PAID`/cambia propietario | Contrato de creación estricto; sin edición genérica de pedidos | Corregido |
| Cancelación sin reponer stock | Servicio bloqueado e idempotente, eventos y movimientos de liberación | Corregido para pedidos nuevos pendientes |
| Reservas sin vencimiento | `expires_at`, tarea cada minuto y comando manual | Implementado; requiere Beat/cron operativo |
| Precio ausente/cero en productos activos | Precio en lectura/escritura, constraint no negativo y activo positivo | Corregido; migración desactiva ceros heredados |
| Borrados destruyen historia | `PROTECT`, pedidos y auditoría sólo lectura en admin | Corregido; anonimización/retención pendientes |
| Credenciales en endpoint público | Eliminadas; diagnóstico de autenticación restringido | Corregido |
| Authorization/token en logs | Autenticador simplificado sin credenciales en logs y formatter defensivo | Corregido; revisar exposición histórica |
| Auth Unicode/formatos inválidos | Parser defensivo; Token/Bearer y raw hexadecimal exacto de compatibilidad | Corregido |
| Tokens sin expiración | TTL fijo configurable, 24 h predeterminado; login rota vencidos | Implementado; sin JWT/refresh/multisesión |
| Login duplicado sin límites | Mismo handler, cuotas por IP/cuenta y throttles globales | Corregido; no sustituye WAF/DDoS |
| Registro omite política Django | Validadores de username/password, email normalizado y conflictos controlados | Corregido en API; no hay unique global del email en auth.User |
| Recuperación/verificación faltantes | Tokens de propósito separado, caducidad, SMTP y revocación al reset | Implementado; SMTP/frontend a configurar |
| Managers filtran campo inexistente | `is_active` y migraciones nuevas en categorías/proveedores | Corregido |
| Deriva de fechas en proveedores | Restaurado BaseModel conforme al esquema existente | Corregido |
| Contactos de proveedores para clientes | API sólo Administrador; permiso Django retirado de Visitante | Corregido |
| Geografía borra personas/datos comerciales | Relaciones geográficas y Person.city protegidas | Corregido |
| Creación no responde ID | Representación de pedido completo con ID y Location | Corregido |
| Broker falla después del commit | Outbox en la misma transacción y publicación postcommit protegida | Corregido; no hay entrega SMTP exactamente una vez |
| Tarea ficticia de email/PDF | Correo real mediante backend configurado; no afirma generar PDF | Corregido; PDF fiscal no implementado |
| Reintento duplica pedido | Clave Idempotency-Key por actor y fingerprint normalizado | Corregido |
| Imagen tratada como URL | Validación de archivo/contenido, tamaño, dimensiones y animación | Corregido |
| Ajuste de stock sin tipado | Enteros estrictos, límites y servicio transaccional | Corregido |
| Pedidos vacíos/total desbordado | Mínimo una línea, máximos de líneas/cantidad/total; total de 14 dígitos | Corregido |
| Invariantes sólo en Python | Constraints de stock, precios, cantidad, total, estados y referencias únicas | Corregido para invariantes locales |
| N+1/listados ilimitados | Precargas, agregación SQL y paginación acotada | Corregido en rutas revisadas; medir con datos reales |
| Disponibilidad contradictoria | Regla única activo + stock + precio; OpenAPI tipado | Corregido |
| `get_total_orders` usa relación borrada | Consulta `order_details` con órdenes distintas | Corregido |
| Sin trazabilidad de inventario | StockMovement inicial/ajuste/reserva/liberación con saldo, actor y pedido | Implementado; no inventa movimientos anteriores |
| Configuración sólo desarrollo | Settings fail-closed, CORS explícito, SSL/cookies, logs stdout | Corregido; proxy/TLS reales a configurar |
| Docker privilegiado/reload/migraciones duplicadas | Usuario no-root, filesystem restringido, jobs separados y salud | Build y suite en imagen aislada validados; stack integrado pendiente |
| Facturación incompleta | Modelos, snapshots, fence por serie, estados inciertos y tests fake | Base segura; adaptador real bloqueado |
| M2M histórico eliminado | Exportación previa y marca de revisión de pedidos existentes | Mitigación; no recupera información ya perdida |
| Pruebas críticas ausentes | Suite funcional, permisos, migraciones, outbox y concurrencia PostgreSQL | Implementado; ver validación |
| Dependencias con advisories conocidos | Actualización de 8 paquetes y de pip/setuptools; auditoría de pins e imagen completa | 0 avisos conocidos, 0 paquetes omitidos; revisión periódica necesaria |

## 3. Reglas comerciales adoptadas

### Inventario y pedidos

Crear un pedido **reserva** unidades descontándolas del stock disponible. Pagar no vuelve a descontar. Cancelar un pendiente o expirar su reserva devuelve las unidades una única vez, aun con solicitudes simultáneas. Los productos se bloquean en orden de PK para reducir riesgo de deadlocks entre pedidos con varias líneas.

La reserva dura 30 minutos por defecto (`ORDER_RESERVATION_MINUTES`). Beat la revisa cada 60 segundos; retrasos o caídas de tareas pueden demorar la liberación. El registro manual de pago rechaza reservas vencidas: un pago tardío requiere conciliación, no una transición silenciosa.

El límite es 100 líneas y 10000 unidades acumuladas por producto. Se agrupan repeticiones. Se calculan importes desde la BD y se guarda precio/nombre/producto snapshot. Moneda admitida actualmente: **ARS**. Total actual: suma de productos; **no incluye envío, impuestos calculados ni descuentos**.

Se conserva el cliente y una dirección de entrega opcional como snapshots. No se considera la dirección validada por un operador logístico. Se prohíbe editar/borrar pedidos mediante CRUD y desde Django Admin; las mutaciones se realizan mediante servicios explícitos.

### Idempotencia

`Idempotency-Key` es obligatorio al crear. Se serializan solicitudes del mismo actor bloqueando su fila de usuario y se aplica unicidad adicional en BD. La misma clave y contenido normalizado devuelve la misma compra (`200` replay, `201` nueva); contenido distinto produce `409`. No hay TTL de borrado automático de claves: conservar el historial evita recrear una compra antigua accidentalmente.

Esta solución serializa checkouts de una misma cuenta. Es una decisión pragmática para este volumen; medir antes de sustituirla por reservas de claves más complejas.

### Pago y estado

Sólo se implementa **registro administrativo de un pago conciliado manualmente**, con referencia única e importe/moneda exactos. No se reciben tarjetas ni se confía en un `PAID` enviado por el comprador. El estado progresa de pendiente a pagado, enviado y entregado mediante operaciones autorizadas y eventos. No hay reembolso automático ni cancelación genérica de pagados.

### Auditoría de stock

Los movimientos guardan delta, saldo posterior, motivo, actor y pedido cuando corresponda. La creación normal de Product con stock positivo genera un movimiento inicial. Ajustes, reservas y devoluciones están en la misma transacción que su movimiento: si falla la auditoría, se revierte el inventario.

No existe backfill de movimientos históricos, ni garantía para escrituras externas por SQL, `bulk_create` o `QuerySet.update`. Esas operaciones no son interfaces comerciales válidas. No editar stock con `product.save()` sobre una instancia vieja. El admin de productos/movimientos es sólo lectura y las rutas normales de escritura usan los servicios protegidos.

### Outbox y fallos

Se persiste una confirmación junto al pedido y se intenta publicar tras el commit. Un fallo exclusivo del broker deja la fila pendiente y no invalida la compra. Beat reintenta el outbox; también hay comando independiente del broker. El envío usa SMTP real, timeout y backoff; `send_mail=0` no se marca como éxito.

La entrega es **al menos una vez**: si el proceso muere después de aceptación SMTP pero antes de confirmar BD, puede repetirse el correo. `delivered_at` significa aceptación por el backend, no recepción efectiva en bandeja. El correo no es recibo de pago ni factura.

Redis también sostiene throttling. Una caída de la instancia compartida produce `503` antes de ejecutar vistas protegidas por cache; no se promete checkout disponible ante una caída total de Redis. No se ignoran los límites de seguridad para simular disponibilidad.

## 4. Seeds y credenciales de desarrollo

La carpeta [`seeds/`](../seeds/) contiene JSON deterministas:

- `location.json`: ubicación mediante claves naturales.
- `users.json`: cuentas demo y perfiles.
- `catalog.json`: colores, talles, categorías, proveedor y productos con precios positivos.

| Usuario | Contraseña pública, sólo desarrollo | Rol |
| --- | --- | --- |
| `demo_admin` | `Demo-Only-Local-2026!` | Administrador de API; no superusuario ni staff por defecto |
| `demo_visitante` | `Demo-Only-Local-2026!` | Visitante con perfil |

No son secretos reales: están versionados deliberadamente para un entorno desechable. **Nunca cargarlos ni reutilizar esa contraseña en producción.** No se publican credenciales ni tokens en endpoints de diagnóstico.

```sh
APP_ENV=development ALLOW_DEMO_DATA=true python manage.py load_sample_data
# Si sólo se necesitan cuentas:
APP_ENV=development ALLOW_DEMO_DATA=true python manage.py create_test_users
```

Con Compose, ya configurado como desarrollo (no se sobrescribe `APP_ENV` del servicio para evitar desactivar accidentalmente la guarda de producción):

```sh
docker compose exec -e ALLOW_DEMO_DATA=true web python manage.py load_sample_data
```

Ambos flags son obligatorios, aunque DEBUG sea true. Entornos production/staging/desconocidos rechazan la carga. La operación es transaccional, no borra datos, no asume IDs fijos y no altera cuentas/stock existentes por defecto. Las colisiones con datos ajenos abortan.

`--clear` se rechaza. `--reset` sólo admite datos demo reconocidos, revoca sus tokens y audita deltas; se rechaza completamente si un producto demo ya tiene historial de pedidos/reservas. `--staff` es opt-in de desarrollo, nunca superusuario automático. Detalles en [seeds/README.md](../seeds/README.md).

Catálogo incluido:

| Producto | Precio ARS | Stock inicial |
| --- | ---: | ---: |
| DEMO - Camiseta | 2500.00 | 20 |
| DEMO - Stock bajo | 1250.50 | 3 |
| DEMO - Agotado | 999.99 | 0 |

Estos IDs se consultan en la API; no son constantes. El catálogo público excluye agotados y productos no vendibles. No se cargaron estos seeds sobre ninguna base existente durante la entrega.

## 5. Actualización de una base existente

### Antes de migrar

1. Confirmar destino, proyecto Compose, volúmenes y versión actual de migraciones.
2. Hacer backup completo de PostgreSQL y media; **probar la restauración** en un entorno aislado.
3. Detener escrituras web/workers/Beat y revisar el plan con `python manage.py migrate --plan`.
4. Auditar stock/precios negativos, cantidades cero/negativas, totales negativos y estados fuera de catálogo. Los constraints nuevos rechazan datos inválidos; no los corrigen inventando valores.
5. Revisar productos activos de precio cero: `product.0009` los desactiva. Asignar precios reales y reactivarlos sólo después de validación comercial.
6. Si `product.0008` **todavía no está aplicada**, exportar la relación M2M antes de ejecutarla:

```sh
python manage.py export_legacy_order_links --output legacy-order-product-links.json
```

El comando es de lectura en BD, crea un archivo nuevo con modo `0600` y jamás sobrescribe un destino. Contiene únicamente asociaciones de IDs: el esquema viejo no guardaba cantidad/precio por línea. Guardarlo fuera del repositorio en el backup operativo. No lo confundir con un snapshot fiscal.

Si la tabla antigua ya fue eliminada, el comando falla explícitamente. Para recuperar las asociaciones se necesita un backup anterior; **no se puede corregir con una migración nueva lo que ya se perdió**. No se cambia la historia de migraciones aplicadas ni se agrega una dependencia retrospectiva incompatible.

### Migraciones nuevas relevantes

- `category.0004`: activación.
- `geo.0003`: protección de referencias.
- `suppliers.0002`: activación y protección de ciudad; el modelo vuelve a declarar timestamps existentes.
- `person.0002` y `.0003`: protección geográfica y verificación email.
- `role.0003` y `.0004`: retirada de permisos globales de perfil/proveedores a visitantes.
- `product.0009`: precio/stock constraints y desactivación de ceros activos.
- `order.0005`: integridad de checkout, snapshots, idempotencia, eventos, pagos, outbox y protección histórica.
- `product.0010`: movimientos de inventario.
- `billing.0001`: comprobantes y control de serie fiscal, sin emitir facturas.

Aplicar primero en una copia restaurada y comprobar el resultado:

```sh
python manage.py migrate --noinput
python manage.py check
python manage.py audit_legacy_orders --limit 20
```

`audit_legacy_orders` sólo informa cantidad, estados y una muestra sin datos personales. `--fail-on-legacy` devuelve error si quedan pedidos marcados; no los modifica.

**Todos los pedidos anteriores a `order.0005` quedan `legacy_incomplete=true`.** Se conservan sus líneas/importes disponibles y se bloquean nuevas mutaciones comerciales/fiscales hasta conciliación. No se fabrican snapshots, pagos ni movimientos. La columna nueva de moneda usa ARS por compatibilidad del esquema, pero su valor heredado **no constituye prueba de la moneda original** y debe revisarse con documentación externa.

No retirar la marca en masa ni reponer stock antiguo automáticamente. Conciliar pedido por pedido con inventario, pagos y respaldos; cualquier corrección necesita procedimiento revisado y evidencia. La interfaz de conciliación histórica asistida sigue pendiente. Reabrir tráfico sólo tras verificar datos, proxy/TLS, workers, Beat y salud.

### Reversión

No hay rollback de negocio automático. Las migraciones que agregan datos comerciales no deben revertirse después de recibir compras nuevas sin analizar pérdida de información. Preferir corrección hacia adelante; mantener backup probado y ventana de mantenimiento. Revertir `product.0009` no reactiva automáticamente productos desactivados por precio cero.

## 6. Operación mínima

- `GET /health/live/`: proceso vivo.
- `GET /health/ready/`: BD y cache disponibles; no prueba SMTP, broker, worker ni AFIP.
- Un único scheduler Beat por entorno/broker.
- Monitorizar antigüedad del outbox pendiente, reservas vencidas, errores `409/429/503`, stock bajo, fallos de login y migraciones.
- Configurar backups, restauraciones periódicas, métricas/alertas y política de retención de logs/media.
- SMTP con credenciales de gestor de secretos, remitente autorizado y TLS cuando corresponda.
- `FRONTEND_URL` explícito HTTPS en producción; enlaces de reset/verificación no usan Host del cliente.
- Tokens de acceso: `AUTH_TOKEN_TTL_SECONDS=86400`; reset/verificación: `PASSWORD_RESET_TIMEOUT=3600`.

Comandos de mantenimiento de ejecución única, que sí modifican el entorno explícitamente seleccionado:

```sh
python manage.py process_order_outbox --limit 100
python manage.py expire_orders --limit 100
```

No ejecutar comandos operativos con settings de test pensando que validan producción. Los tests de infraestructura usan servicios simulados/en memoria salvo el PostgreSQL temporal; esto no reemplaza pruebas de outages reales.

## 7. Validación reproducible

```sh
python -m pytest --ds=core.test_settings -q
python scripts/test_postgres.py
python manage.py check --settings core.test_settings
python manage.py makemigrations --check --dry-run --noinput --settings core.test_settings
python manage.py spectacular --validate --fail-on-warn --settings core.test_settings --file /tmp/ecommerce-schema.yml
ruff check core apps/order apps/billing scripts
sh -n entrypoint.sh wait-for-postgres.sh
git --no-pager diff --check
```

El script PostgreSQL requiere binarios de servidor, no sólo cliente, y usuario no-root. Crea un cluster bajo un directorio privado temporal, deshabilita TCP, utiliza socket propio y credenciales exclusivamente desechables. Al terminar detiene y elimina el cluster. `--pg-bin` admite otra ruta y `--timeout` limita pytest. Si falla la detención conserva el directorio para no borrar datos de un proceso vivo. Nunca usa `DB_*`.

SQLite comprueba lógica y contratos, pero omite deliberadamente concurrencia. PostgreSQL comprueba compra simultánea, idempotencia simultánea, cancelación doble, ajustes de stock y series fiscales con gateway falso. Las pruebas de migraciones restauran el esquema actual al terminar.

CI incluye PostgreSQL/Redis exclusivos, checks, migraciones, OpenAPI estricto, cobertura y auditoría de dependencias. No se ejecutó CI remoto ni se desplegó la aplicación durante esta entrega.

### Resultados finales, con dependencias corregidas

| Validación ejecutada | Resultado |
| --- | --- |
| Suite host, SQLite en memoria | **725 passed, 9 skipped, 47 subtests passed** |
| Suite PostgreSQL 15 temporal exclusivo | **734 passed, 47 subtests passed**, sin omisiones |
| Build de imagen Docker | Correcto; imagen local `ecommerce:hardening-validation` |
| Suite dentro de imagen Python 3.11, no-root/read-only/sin red | **725 passed, 9 skipped, 47 subtests passed** |
| Django check | Sin problemas |
| Deriva de migraciones | Sin cambios pendientes |
| OpenAPI `--validate --fail-on-warn` | Correcto, sin warnings |
| Check de seguridad de producción | Correcto con configuración explícita de validación |
| Ruff de core/order/billing/scripts | Correcto |
| Shell y `git diff --check` | Correctos |
| Auditoría de 40 pins explícitos | **0 avisos conocidos, 0 omitidos** |
| Auditoría de 72 paquetes del inventario de la imagen | **0 avisos conocidos, 0 omitidos** |

La actualización mantiene Django **5.2.17 LTS**, e incorpora DRF **3.18.2** y Pillow **13.0.0**, entre otras versiones corregidas. Se detectaron 110 registros de advisories en los pins iniciales; no equivalen necesariamente a 110 CVE distintos ni prueban explotación de la aplicación. La auditoría adicional de la imagen detectó herramientas de empaquetado heredadas y también se corrigieron. Ver [security_audit.md](security_audit.md) para inventarios, versiones, comandos y límites.

La actualización DRF reveló un test que reutilizaba el mismo request y mutaba META después de cachear headers. Se corrigió creando un request independiente por caso, sin quitar aserciones ni relajar autenticación. Se repitió la suite completa en host, PostgreSQL e imagen con las versiones nuevas.

No se ejecutó el stack Compose completo ni pruebas de caída real de SMTP/Redis; sí se validó su configuración sin leer archivos privados y se ejecutaron contenedores efímeros sin mounts, volúmenes ni puertos. Los clusters de test se detuvieron y eliminaron al finalizar. La ausencia de avisos conocidos no certifica el sistema operativo de la imagen ni vulnerabilidades futuras.

## 8. Backlog explícito: lo que no se debe dar por terminado

### Bloqueantes de una operación comercial real

1. **Pasarela de pagos:** elegir proveedor/cuenta/credenciales; implementar intentos, firmas de webhooks, deduplicación, importes/moneda, eventos fuera de orden, conciliación y reembolsos. No se cobran tarjetas con el endpoint manual.
2. **Facturación real:** revisar requisitos fiscales y SDK, completar adaptador, homologar, validar respuestas/recuperación y autorizar producción. `AFIP_ENABLED=false`; incluso habilitado, el adaptador actual falla de forma cerrada. Ver [billing.md](billing.md).
3. **Envíos:** reglas de entrega, dirección requerida para venta física, costos, transportista/tracking y estados logísticos independientes.
4. **Datos históricos:** backups, exportación si procede y conciliación antes de habilitar mutaciones de pedidos anteriores.
5. **Despliegue real:** probar el stack completo con volúmenes desechables, proxy/TLS, almacenamiento media, SMTP y recuperación/outages en staging. La construcción y suite aislada de la imagen ya pasaron.
6. **Dependencias e imagen:** repetir la auditoría antes de cada despliegue, fijar transitivas/hashes y escanear paquetes del sistema operativo. La auditoría Python de esta entrega pasó con cero avisos conocidos; no es una garantía permanente.

### Evolución después de estabilizar operación

- Reembolsos/devoluciones parciales, su inventario y documentos fiscales relacionados.
- Producto base + variantes, código SKU comercial único y galería de imágenes.
- Impuestos, envío, promociones, cupones y conciliación de importes por concepto.
- Unicidad global de email compatible con escritores externos y requisito de verificación para operaciones sensibles.
- Multisesión/refresh o BFF si el producto lo requiere; hoy hay un token DRF por usuario.
- Política legal de conservación y anonimización sin destruir historia financiera.
- Conciliación histórica asistida con evidencia y autorización explícitas.
- Métricas/APM, request IDs, alertas y objetivos de latencia/carga medidos con datos representativos.
- Backoffice de movimientos/conciliación: hoy la consulta técnica es admin sólo lectura.

No se agrega complejidad distribuida ni se simulan integraciones externas para marcar estos puntos como resueltos.

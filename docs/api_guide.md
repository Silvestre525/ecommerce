# Contrato de API y flujos del ecommerce

Esta guía describe el comportamiento implementado. El esquema completo se genera en `/api/schema/` y puede explorarse en `/api/docs/`.

## 1. Acceso y autenticación

| Recurso | Público | Visitante | Administrador |
| --- | --- | --- | --- |
| Catálogo/detalle públicos, categorías públicas, geografía GET | Sí | Sí | Sí |
| Catálogo privado | No | Lectura | Gestión por API |
| Contactos de proveedores | No | No | Sí |
| Pedidos | No | Propios | Todos |
| Crear pedido / cancelar pendiente propio | No | Sí | Sí |
| Registrar pago manual / despachar / entregar | No | No | Sí |
| Facturación interna | No | No | Además requiere staff, gates y adaptador validado |

- Registro: `POST /api/register/` con `username`, `email`, `password` y `persona` (`name`, `last_name`, `dni`, `city`). Se aplican validadores Django y control de duplicados.
- Login: `POST /api/login/`, alias `/api/login-token/`. Entrada `username`, `password`; devuelve `token`.
- Encabezado recomendado: `Authorization: Token <token>`. También se admite `Bearer`.
- Tokens únicos por usuario, con caducidad fija de 24 h por defecto (`AUTH_TOKEN_TTL_SECONDS`). Un login con token vencido emite otro; no hay refresh token. Logout y recuperación revocan el token para todos sus clientes.
- Perfil: `GET /api/profile/`; incluye `email_verified`.
- Logout: `POST /api/logout/`, devuelve `204`.
- Recuperación: `POST /api/password-reset/` (`email`) y `/api/password-reset/confirm/` (`uid`, `token`, `new_password`).
- Verificación: `POST /api/email-verification/` autenticado, y `/api/email-verification/confirm/` (`uid`, `token`).

Las solicitudes de correo tienen respuestas genéricas; no devuelven tokens ni afirman entrega. Requieren SMTP y frontend configurados. La verificación **no es todavía obligatoria** para login o compras. Ver [contrato de cuentas](../apps/person/README.md).

No colocar tokens en URLs. En navegador, preferir almacenamiento en memoria y protección contra XSS; una cookie HttpOnly requiere diseñar un flujo de sesión/BFF con CSRF y no es equivalente a guardar el token DRF en una cookie. La API no convierte automáticamente cookies arbitrarias en headers Authorization.

## 2. Paginación y errores

Los listados estándar responden con `count`, `next`, `previous`, `results`. Usar `?page=2&page_size=20`, máximo 100. El catálogo público conserva además `products` como alias de compatibilidad, pero el frontend debe usar `results` y enlaces de paginación.

| Código | Uso |
| --- | --- |
| `400` | Formato, cantidad, campos no admitidos o límites inválidos |
| `401` / `403` | Autenticación o autorización |
| `404` | Recurso inexistente/no visible para ese usuario |
| `405` | Edición/borrado genéricos de pedidos no admitidos |
| `409` | Conflicto de stock, idempotencia, estado o borrado protegido |
| `429` | Límite de solicitudes; respetar `Retry-After` |
| `503` | Dependencia no disponible; no se ignora el control de tasas |

Los formatos detallados pueden variar entre errores de validación por campo y errores con `detail`; no asumir que todos contienen `error`. No reintentar indiscriminadamente errores 4xx.

## 3. Catálogo e inventario

- `GET /api/product/public_catalog/`: productos activos, con precio positivo y stock, paginados; no expone cantidades exactas ni proveedores.
- `GET /api/product/{id}/public_detail/`: detalle público del producto vendible.
- `GET /api/category/public_list/`: categorías activas.
- `GET /api/product/` y `/{id}/`: catálogo privado por rol, con precios, stock, talle y color.
- Creación administrativa admite `name`, `price`, `stock` inicial, `is_active`, `color`, `size`, categorías/proveedores e imagen multipart.
- Un producto activo requiere precio positivo; inactivo puede tener cero. No se admiten precios negativos.
- PUT/PATCH genérico sobre producto **no permite `stock`**. Usar `PATCH /api/product/{id}/update_stock/`:

```json
{"action": "add", "quantity": 5}
```

`action` es `add` o `reduce`; cantidad entera positiva, nunca booleano ni decimal. Se registra movimiento con actor y saldo. Los productos con historial no se borran físicamente: desactivarlos. El administrador Django de productos/movimientos es sólo lectura.

Imágenes: JPEG, PNG, GIF o WEBP no animados; máximo 5 MiB, 4096 px por dimensión y 16 megapíxeles. Se valida contenido, no la extensión solamente. En producción servir media desde almacenamiento/servidor dedicado.

Cada fila sigue representando una variante talle/color. Todavía no hay entidad producto-base ni un código SKU comercial único; usar `id` como identificador técnico, no prometer unicidad por nombre.

## 4. Checkout idempotente

El carrito puede continuar en el frontend. Sus cantidades y precios son orientativos: la autoridad es el backend.

```http
POST /api/order/
Authorization: Token <token>
Idempotency-Key: compra-cliente-2026-0001
Content-Type: application/json
```

```json
{
  "items": [
    {"product": 1, "quantity": 2},
    {"product": 3, "quantity": 1}
  ],
  "shipping_address": {
    "recipient": "Cliente de ejemplo",
    "line1": "Calle de ejemplo 123",
    "city": "Posadas",
    "province": "Misiones",
    "postal_code": "3300",
    "country": "AR"
  }
}
```

Sustituir IDs por los del catálogo: los seeds no garantizan IDs fijos. `shipping_address` es opcional; si se envía, se validan sus campos. Es un snapshot, **no calcula envío ni certifica una dirección**.

Reglas:

1. Se exige `Idempotency-Key`: 1–128 caracteres ASCII visibles, sin espacios; ámbito por usuario.
2. No enviar `status`, `total`, moneda, snapshots ni metadatos internos. Se rechazan campos no admitidos.
3. Visitantes compran para sí mismos. Administradores pueden indicar `person`; si no lo indican se usa su propio perfil.
4. Entre 1 y 100 líneas; cantidades entre 1 y 10000. Productos repetidos se agrupan y se valida la cantidad acumulada.
5. Se bloquean productos en orden estable dentro de una transacción, se calculan precios vigentes y se reserva inventario.
6. Se guardan snapshots y movimientos; cualquier fallo revierte toda la operación.
7. Nueva compra: `201` con ID, total, `currency: ARS`, estado `PENDING`, detalles y vencimiento. `Idempotency-Replayed: false`.
8. Mismo usuario, clave y contenido normalizado: `200`, mismo pedido, sin nuevo descuento. `Idempotency-Replayed: true`.
9. Misma clave con otros datos: `409`. No cambiar la clave para reintentar una compra cuyo resultado se desconoce.

La clave debe generarse una vez por intento comercial y conservarse ante timeouts/errores de red. Un pedido cancelado o vencido no se recrea mediante replay: para una compra nueva se necesita otra clave.

El correo se guarda en outbox en la misma transacción. Un fallo exclusivo del broker no convierte la compra confirmada en error. Si falla también el Redis usado por los throttles, el endpoint devuelve `503` antes de procesar la compra; ver [despliegue](deployment.md).

## 5. Estados, cancelación y pagos

```mermaid
stateDiagram-v2
    [*] --> PENDING
    PENDING --> CANCELLED: Cancelación o vencimiento
    PENDING --> PAID: Pago conciliado por administrador
    PAID --> SHIPPED: Despacho administrativo
    SHIPPED --> DELIVERED: Entrega administrativa
```

- `GET /api/order/`: pedidos visibles por rol, paginados.
- `GET /api/order/my_orders/`: sólo pedidos del usuario, incluso si es administrador.
- `GET /api/order/{id}/`: detalles/snapshots, eventos y pago confirmado.
- `POST /api/order/{id}/cancel/`: `{"reason":"Cambio de decisión"}`. Sólo pendiente; devuelve inventario una vez. Repetir sobre cancelado no duplica liberaciones.
- `POST /api/order/{id}/record_payment/`: **sólo administrador**, para pago previamente verificado fuera del sistema:

```json
{"reference": "transferencia-2026-0001", "amount": "5000.00", "currency": "ARS"}
```

Importe y moneda deben coincidir exactamente. La referencia manual es única; repetir la misma confirmación es idempotente. Reservas vencidas requieren conciliación y no pasan automáticamente a pagadas.

- `POST /api/order/{id}/transition/`: administrador, `{"status":"SHIPPED","reason":"Despacho confirmado"}` o `DELIVERED` según estado previo.
- No existen PUT/PATCH/DELETE genéricos de pedidos. No se reasigna propietario ni se editan importes.
- La reserva vence a los 30 minutos por defecto; Beat revisa cada minuto. Con tareas detenidas puede demorarse la liberación.
- Pedidos pagados no se cancelan con esta operación: **reembolsos y devoluciones siguen pendientes**.
- El registro manual no inicia un cobro, no valida transferencias con un banco y no implementa webhooks ni tarjetas.

Los pedidos anteriores a la migración de integridad quedan `legacy_incomplete=true`: lectura permitida, mutaciones comerciales bloqueadas hasta auditoría. No se reconstruyen pagos ni snapshots históricos inventados.

## 6. Correo, facturación y logística

La confirmación de pedido no es recibo de pago ni factura. El outbox reintenta errores de correo; SMTP ofrece aceptación por backend, no garantía de llegada a la bandeja del destinatario. Puede haber duplicados si un proceso muere después de enviar y antes del commit.

AFIP no tiene rutas públicas ni emisión automática. El adaptador real está bloqueado hasta implementar/verificar homologación y recuperación de resultados inciertos. Ver [billing.md](billing.md).

`SHIPPED`/`DELIVERED` son eventos administrativos: aún no existen transportista, tracking, cotización de envío, impuestos ni promociones. El total actual es la suma de las líneas de productos.

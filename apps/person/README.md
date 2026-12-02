# Autenticación: contratos y pendientes

- `/api/login/` y `/api/login-token/` ejecutan la misma vista y comparten los límites
  `login` por IP y `login_account` por cuenta normalizada (clave HMAC, no username
  en claro en caché). Valores por defecto: 10/min y 10/hour respectivamente.
- El registro aplica los validadores de username del modelo, su longitud máxima
  y `validate_password` de Django. `register` limita a 5/hour por IP.
- El email de registro se almacena en minúsculas y se rechazan duplicados con
  comparación insensible a mayúsculas, incluidas cuentas inactivas. En PostgreSQL,
  los registros se serializan bloqueando el grupo Visitante y vuelven a comprobar
  el email dentro de la transacción para impedir carreras entre registros API.
  Esto no añade una restricción global a `auth.User`: escrituras externas (admin,
  scripts, otros servicios) deben respetar la misma política. Antes de exigir email
  verificado para operaciones sensibles, auditar duplicados y acordar una restricción
  de BD global con todos los escritores. SQLite no proporciona ese bloqueo por fila.
- Los endpoints públicos de autenticación no intentan validar un token antiguo
  del cliente antes de procesar las credenciales nuevas.
- Se aceptan `Token` y `Bearer`, sin distinguir mayúsculas en el esquema. La
  compatibilidad raw de `FlexibleTokenAuthentication` sólo admite exactamente
  40 caracteres hexadecimales minúsculos. La clase `BearerTokenAuthentication`
  admite ambos esquemas explícitos y mantiene un challenge `Token` válido.
- Hay un único token DRF por usuario, con duración fija de **24 horas** por defecto
  (`AUTH_TOKEN_TTL_SECONDS=86400`, entero mínimo 60). Caduca cuando
  `created + TTL <= now`; el uso no renueva su vigencia. Token, Bearer y raw aplican
  exactamente la misma política. Una configuración inválida falla cerrada con un
  error genérico, sin divulgar su valor.
- Las peticiones rechazan tokens caducados sin eliminarlos. Un login correcto
  conserva el token vigente o, bajo bloqueo del usuario, sustituye sólo el caducado
  por uno nuevo. No hay endpoint de refresh ni JWT.
- `POST /api/logout/` requiere autenticación y revoca el token DRF del usuario.
  Un login posterior emite otro. Django DRF mantiene un token único por usuario;
  la revocación afecta a todos los clientes que compartan ese token.
- El perfil siempre corresponde al usuario autenticado, sin permiso global
  `person.view_person` para Visitante. Una migración nueva retira el permiso legado.
- No se registran headers Authorization, tokens ni fragmentos de éstos. Los errores
  Unicode se convierten en fallo de autenticación controlado.

## Recuperación de contraseña y verificación de email

| Endpoint POST | Acceso | Entrada |
| --- | --- | --- |
| `/api/password-reset/` | Público | `email` |
| `/api/password-reset/confirm/` | Público | `uid`, `token`, `new_password` |
| `/api/email-verification/` | Autenticado | Sin cuerpo: usa el email actual del usuario |
| `/api/email-verification/confirm/` | Público | `uid`, `token` |

Las solicitudes de correo devuelven siempre el mismo mensaje genérico para una
entrada de formato válido, exista o no una cuenta apta, ya esté verificada, haya
emails duplicados o falle SMTP/configuración. Los tokens sólo aparecen en el correo,
nunca en las respuestas. Los enlaces inválidos/caducados reciben un error genérico.
No se elige una cuenta arbitraria entre emails duplicados. Los usuarios inactivos,
sin email válido o (para reset) sin contraseña utilizable no reciben correo.

Se utiliza `PasswordResetTokenGenerator` de Django para reset y un generador con
`key_salt` propio para verificación: sus tokens no son intercambiables. Ambos caducan
con `PASSWORD_RESET_TIMEOUT` (segundos; valor predeterminado del proyecto: 3600, una hora).
Cambiar contraseña/email/last_login invalida enlaces pendientes. El reset aplica
`validate_password`, cambia la contraseña y revoca todos los tokens DRF en la misma
transacción; el enlace no puede reutilizarse. La verificación es de un solo uso y
se almacena en `EmailVerification` (migración `person.0003`), con email snapshot y
`verified_at`. Si el email actual no coincide con el snapshot, `is_verified` es falso.
El perfil expone `email_verified`.

**La verificación todavía no es requisito para login ni compras**, y el registro no
marca un email como verificado ni envía correo automáticamente: debe solicitarse
por el endpoint autenticado. No se cambia el flujo demo existente.

### Configuración

`FRONTEND_URL` ya está expuesto desde el entorno al setting Django del mismo nombre;
configurarlo, por ejemplo, como `https://tienda.example/app`. Sólo `APP_ENV=development/test` admite el
valor predeterminado `http://localhost:3000`; cualquier otro entorno exige una URL
HTTPS explícita. No se usan `Host`, headers reenviados ni URLs aportadas por el cliente.
Se rechazan credenciales, query, fragmento, caracteres de control y URLs malformadas.
Sin configuración válida en producción no se intenta enviar correo y la respuesta
continúa siendo genérica. Los enlaces apuntan a estas rutas del frontend:

- `<FRONTEND_URL>/password-reset/confirm/?uid=...&token=...`
- `<FRONTEND_URL>/email-verification/confirm/?uid=...&token=...`

El frontend debe leer esos valores, pedir la contraseña cuando corresponda y ejecutar
el POST de confirmación; un GET nunca confirma ni consume un token. Evitar analytics
y logs de URLs en estas páginas, y usar `Referrer-Policy: no-referrer` para no filtrar
los enlaces.

Configurar `EMAIL_BACKEND=django.core.mail.backends.smtp.EmailBackend`, `EMAIL_HOST`,
`EMAIL_PORT`, `EMAIL_HOST_USER`, `EMAIL_HOST_PASSWORD`, TLS/SSL y `DEFAULT_FROM_EMAIL`
con un proveedor real en despliegues. `django.core.mail.backends.locmem.EmailBackend`
se utiliza sin red sólo en `development/test`; fuera de esos entornos se exige SMTP.
No se admiten backends dummy/console como entrega.
Se llama a `send_mail` directamente y fuera de bloqueos de BD; `EMAIL_TIMEOUT` es un
timeout de socket, limitado a un máximo de 5 segundos (valor inválido/ausente: 5).
No hay tareas ficticias ni respuestas que afirmen entrega efectiva. Los errores se
registran sólo por nombre de tipo, sin dirección, mensaje de excepción, UID ni token.
El envío síncrono puede producir diferencias de latencia entre cuentas aptas/no aptas:
las respuestas son anti-enumeración, no una garantía de tiempo constante.

Scopes de throttle explícitos con fallback, sin requerir cambios en core:

| Scope | Predeterminado | Clave |
| --- | --- | --- |
| `password_reset` | `5/hour` | IP |
| `password_reset_account` | `3/hour` | HMAC del email normalizado |
| `password_reset_confirm` | `10/hour` | IP |
| `email_verification` | `5/hour` | Usuario autenticado |
| `email_verification_confirm` | `10/hour` | IP |

### Pendientes de integración

Auditar duplicados históricos y la política global de unicidad antes de hacer
obligatoria la verificación para operaciones sensibles. Integrar las pantallas
frontend que consumen los enlaces; la configuración `FRONTEND_URL` ya está disponible.
La política de tokens DRF es la expiración fija con rotación al login descrita arriba.

Los comandos demo requieren siempre `APP_ENV` exactamente `development` o `test`
**y** `ALLOW_DEMO_DATA=True`, tanto en dominio como en `core`. DEBUG no los habilita.

Los límites dedicados usan `REMOTE_ADDR`, no headers reenviados del cliente. Un
proxy debe preservar/configurar de forma confiable la dirección de origen; sin ello
varios clientes tras el mismo proxy compartirán la cuota. DRF throttling usa caché
compartida en despliegues múltiples; LocMem es sólo para tests y no es una defensa
atómica frente a ataques concurrentes.

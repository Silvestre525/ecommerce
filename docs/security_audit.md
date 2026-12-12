# Auditoría de dependencias Python

## Seguimiento: Django 5.2.20 (12 de diciembre de 2026)

La [corrida CI 49023912211](https://github.com/Silvestre525/ecommerce/actions/runs/49023912211)
falló en `Audit explicit dependency pins`, antes de pytest. Según el reporte
recibido, había nueve avisos sobre Django 5.2.17; esa ejecución no demuestra
un fallo de los seeds, ya que no alcanzó a ejecutar sus pruebas.

Se actualizó únicamente el pin de Django **5.2.17 → 5.2.20**, manteniendo
la rama 5.2 LTS y Python 3.11. La versión se verificó en PyPI como publicada,
no retirada y compatible con Python >=3.10. Ver las
[notas oficiales de Django 5.2.20](https://docs.djangoproject.com/en/5.2/releases/5.2.20/).
No se cambiaron seeds, modelos, migraciones ni excepciones de auditoría.

Validación sobre una imagen nueva `ecommerce:django-security-validation`, sin
sustituir la imagen del stack local ni reiniciar sus servicios:

| Verificación | Resultado |
| --- | --- |
| Build con `requirements.txt` actualizado | Correcto |
| `pip-audit==2.9.0` sobre pins explícitos | Sin vulnerabilidades conocidas; exit 0 |
| Mismo scanner sobre `pip freeze --all` de la imagen | Sin vulnerabilidades conocidas; exit 0 |
| `pip check` y Ruff de módulos mantenidos | Correctos |
| Django check y check de seguridad de producción | Correctos |
| Deriva de migraciones, migraciones y OpenAPI estricto | Correctos |
| Redis real desde la aplicación de prueba | `PONG` |
| Suite SQLite aislada | **737 passed, 9 skipped, 47 subtests passed** |
| Suite PostgreSQL con cobertura, equivalente al CI | **746 passed, 300 warnings**, exit 0 |

Las dos auditorías usaron un entorno temporal separado para el scanner,
`--no-deps --disable-pip`, sin ignorar advisories. El scanner emitió advertencias
sobre la ausencia de hashes y `RequestsDependencyWarning`; ambas auditorías
terminaron con `No known vulnerabilities found`. Los warnings de pytest no se
silenciaron y no se clasificaron en esta actualización.

Los checks con PostgreSQL 15 y Redis 7.4.7 se ejecutaron en contenedores nuevos,
con red interna propia, sin puertos publicados ni volúmenes persistentes, con
credenciales exclusivamente desechables y sin cargar `.env`. Los recursos
creados para esa validación se eliminaron al terminar. La suite SQLite no tuvo
acceso a red ni a volúmenes del stack. No se usó una BD existente.

Esto reproduce localmente los checks del workflow; **no es una nueva ejecución
de GitHub Actions**. Tras publicar el cambio, comprobar que el CI completo pase.
Para aplicar el parche al stack Docker local, reconstruir y recrear siguiendo
[la guía de arranque](local_setup.md); un simple `restart` conserva la imagen
anterior.

La misma corrida de GitHub mostró un warning independiente por Node.js 20 en
`actions/checkout@v4`, `actions/setup-python@v5` y `actions/upload-artifact@v4`.
El parche de Django no elimina ese aviso: renovar esas acciones es un cambio
separado. No se desactivó ni relajó el workflow para hacer pasar esta corrección.

Los resultados siguientes corresponden a la **auditoría histórica inicial**,
no al inventario actual ni a una garantía permanente de seguridad.

## Alcance y resultado

Se actualizaron únicamente los ocho pins afectados por la auditoría inicial y dos herramientas de empaquetado vulnerables heredadas de la imagen base. Se conservó **Django 5.2 LTS**, sin migrar a Django 6. Desde infra no se modificaron dominios, migraciones ni features; el agente principal ajustó la construcción de requests de un test para DRF 3.18, sin cambiar sus aserciones ni casos. No se usaron `--ignore-vuln`, allowlists ni exclusiones de paquetes.

Scanner: **pip-audit 2.9.0**, ejecutado mediante `uvx` fuera del entorno de aplicación. Los conteos son registros de advisories del servicio, no necesariamente CVE únicos: algunos identificadores/aliases pueden describir el mismo problema.

| Inventario auditado | Paquetes | Paquetes con avisos | Avisos | Exit code |
| --- | ---: | ---: | ---: | ---: |
| `requirements.txt` inicial | 38 | 8 | 110 | 1 |
| Primera imagen tras corregir esos ocho pins, incluyendo `pip freeze --all` | 72 | 2 | 8 | 1 |
| `requirements.txt` final | 40 | 0 | **0** | **0** |
| Imagen final: inventario completo, incluyendo pip/setuptools | 72 | 0 | **0** | **0** |

Los dos informes finales contienen **cero paquetes omitidos** (`skip_reason`). El resultado significa cero vulnerabilidades conocidas por el servicio consultado en esa ejecución; no certifica ausencia de vulnerabilidades futuras, errores de aplicación o problemas del sistema operativo.

## Versiones corregidas y compatibilidad

Se verificó la publicación de cada versión en `https://pypi.org/pypi/<paquete>/<versión>/json`, sus archivos no retirados y `Requires-Python`. También se resolvió el proyecto para Python 3.11 con uv y se instalaron los cambios en el entorno activo Python 3.12 mediante `uv pip --python /home/silvestre/ecommerce/venv/bin/python3`, sin crear otro entorno de aplicación.

| Paquete | Antes | Final | Requires-Python de la versión final |
| --- | --- | --- | --- |
| Django | 5.2.4 | **5.2.17** | >=3.10 |
| djangorestframework | 3.16.0 | **3.18.2** | >=3.10 |
| Pillow | 12.1.0 | **13.0.0** | >=3.11 |
| Pygments | 2.19.2 | **2.20.0** | >=3.9 |
| pytest | 8.4.1 | **9.0.3** | >=3.10 |
| python-dotenv | 1.1.1 | **1.2.2** | >=3.10 |
| sqlparse | 0.5.3 | **0.6.0** | >=3.10 |
| daphne | 4.2.1 | **4.2.2** | >=3.9 |
| pip, heredado de la imagen base | 24.0 | **26.2** | >=3.10 |
| setuptools, heredado de la imagen base | 79.0.1 | **84.1.0** | >=3.10 |

Pillow 13 requiere Python 3.11 como mínimo, compatible con el Dockerfile y CI actuales. pytest 9 y DRF 3.18 son cambios mayores/menores funcionales, no sólo parches de metadatos: requieren la regresión descrita abajo. El scanner de pins no bastaba para detectar el pip/setuptools de la base; por eso se añadió la auditoría del inventario completo.

La instalación del entorno activo también lo alineó con los pins preexistentes `redis==5.0.1` y `django-filter==24.2` (tenía otras versiones instaladas); esos pins no se cambiaron en esta entrega. `uv pip check` no encontró incompatibilidades de metadatos. Las transitivas restantes no se fijaron masivamente: siguen sujetas a resolución y deben auditarse después de construir.

## Reproducción y artefactos

Auditoría de pins, sin resolver dependencias implícitas ni usar pip del entorno objetivo:

```sh
uvx --from pip-audit==2.9.0 pip-audit --no-deps --disable-pip -r requirements.txt --format json --output /tmp/ecommerce-pip-audit-updated.json
```

Build acotado:

```sh
timeout --signal=TERM --kill-after=10s 300s docker build --tag ecommerce:hardening-validation .
```

Se hicieron dos builds de actualización de dependencias: uno tras los ocho fixes iniciales y un único rebuild correctivo tras detectar los dos problemas de empaquetado. Después se realizó un rebuild final con el test de auth corregido por el agente principal; reutilizó la capa de dependencias, terminó en **2.3 s** y salió con código **0**, sin cambiar pins ni reinstalar el entorno activo. Imagen final local:

```text
ecommerce:hardening-validation
sha256:ac3dd3202821de2316c45af4dea9b620a57b43cee9c159ad7e35dcfc3591bdf1
USER 10001:10001
```

El inventario se exportó **desde esa imagen**, no mediante el freeze del host. Se capturó únicamente stdout de `pip freeze --all`, se validó que cada línea fuera un pin `nombre==versión` y se escribió en `/tmp/ecommerce-built-requirements.txt`. Se comparó con el inventario del rebuild anterior: **los 72 pins son idénticos byte a byte**, SHA256 del archivo `82959bf3fd0f39ccf1051f7dd3b8516cd2fe30e49fd20088c4ff7371e0954950`. Por ello el informe existente de **0 avisos y 0 omitidos** cubre el mismo inventario de la imagen final; no se volvió a consultar el servicio de advisories en este último paso. Ejemplo equivalente de exportación:

```python
from pathlib import Path
import subprocess

result = subprocess.run(
    [
        "docker", "run", "--rm", "--read-only", "--network", "none",
        "--tmpfs", "/tmp:rw,noexec,nosuid,size=128m",
        "ecommerce:hardening-validation", "python3", "-m", "pip", "freeze", "--all",
    ],
    text=True, capture_output=True, check=True, timeout=45,
)
lines = result.stdout.splitlines()
assert lines and all("==" in line and not line.startswith(("-e", "#")) for line in lines)
Path("/tmp/ecommerce-built-requirements.txt").write_text(result.stdout)
```

```sh
uvx --from pip-audit==2.9.0 pip-audit --no-deps --disable-pip -r /tmp/ecommerce-built-requirements.txt --format json --output /tmp/ecommerce-built-pip-audit.json
```

Informes locales de esta validación (temporales, no versionados):

- `/tmp/ecommerce-pip-audit.json`: baseline recibido, 110 avisos.
- `/tmp/ecommerce-built-pip-audit-before-tooling.json`: primera imagen, 8 avisos de pip/setuptools.
- `/tmp/ecommerce-pip-audit-updated.json`: 40 pins, 0 avisos.
- `/tmp/ecommerce-built-requirements.txt`: 72 pins reales de la imagen final.
- `/tmp/ecommerce-built-pip-audit.json`: imagen final, 0 avisos.

Los datos enviados al servicio de advisories son nombres/versiones de paquetes públicos. No se enviaron credenciales, archivos de entorno ni código privado. Los informes JSON pueden contener descripciones largas; no se copian aquí ni se confunden aliases con incidentes distintos.

## CI

`.github/workflows/ci.yml` instala `pip-audit==2.9.0` en un venv aislado en `/tmp`, separado del entorno de aplicación, y audita:

1. Los pins explícitos de `requirements.txt`.
2. El `pip freeze --all` real del entorno instalado de CI, incluidas transitivas, pip y setuptools.

Cualquier aviso hace fallar la ejecución normal del scanner y CI; no hay `continue-on-error`. Los informes se adjuntan como artefactos cuando existen. El entorno del scanner no se incluye en el artefacto de aplicación ni en el inventario objetivo. CI no construye ni audita automáticamente la imagen Docker: la auditoría real de imagen descrita arriba debe repetirse con cada imagen que se vaya a desplegar.

## Regresión final y compatibilidad de auth resuelta

Con las versiones actualizadas:

- En la validación previa al último rebuild: Ruff de `core` correcto y **76 tests de core correctos**; Django check, deriva de migraciones, OpenAPI con `--validate --fail-on-warn` y check de seguridad de producción correctos. Dentro de la imagen de esa validación también pasaron `pip check`, Ruff y los mismos checks.
- **Suite SQLite completa en la imagen final Python 3.11: 725 passed, 9 skipped, 47 subtests passed; 34.45 s, exit 0.** No se excluyó ningún test adicional.
- Validación final independiente en host Python 3.12: **725 passed, 9 skipped, 47 subtests passed**.
- Validación final con PostgreSQL 15 temporal y las versiones actualizadas: **734 passed, 47 subtests passed**, sin omisiones. El cluster se detuvo y eliminó al finalizar.
- Checks Django, migraciones pendientes, OpenAPI estricto y Ruff core/order/billing/scripts repetidos tras los cambios: correctos.

La primera regresión había detectado un fallo en `apps/utils/tests/test_authentication.py::test_raw_compatibility_is_exact`: DRF 3.18 obtiene Authorization mediante `request.headers`, un mapping cacheado, y el test mutaba `request.META` del mismo request después de autenticarlo. Se corrigió **creando un request independiente por valor, sin cambiar las aserciones ni los casos negativos**. La suite completa de la imagen final confirma que el ajuste resolvió el fallo. No se relajó la validación del autenticador ni se cambiaron features desde infra.

Comando final ejecutado, con timeout y aislamiento iguales a los anteriores:

```sh
timeout --signal=TERM --kill-after=10s 180s docker run --rm --read-only --network none --tmpfs /tmp:rw,noexec,nosuid,size=128m ecommerce:hardening-validation python3 -m pytest --ds=core.test_settings -p no:cacheprovider -q
```

La suite PostgreSQL se volvió a ejecutar con los pins finales mediante `python3 scripts/test_postgres.py`: **734 passed, 47 subtests passed**, exit 0. No se reutilizó el resultado anterior a la actualización como evidencia de compatibilidad.

## Límites operativos

No se leyó `.env`, se ejecutó `compose up`, se contactó una BD/Redis existente, se publicó la imagen ni se borraron recursos preexistentes. Los contenedores efímeros no montaron host/volúmenes ni publicaron puertos. La red estuvo deshabilitada en tests y export de inventario; build y scanner sí requirieron red pública.

No hay lock completo con hashes de todas las transitivas ni escaneo de paquetes Debian de la imagen. Las versiones del scanner son reproducibles, pero su base de advisories y las transitivas no fijadas evolucionan; repetir el análisis sobre la imagen exacta y no interpretar este informe como una garantía permanente. Sigue pendiente la validación integrada de web/worker/Beat con servicios y volúmenes desechables y las pruebas de fallos reales de infraestructura.

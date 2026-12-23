# Banco de sangre: inventario y reservas de glóbulos rojos

API REST para gestionar el inventario y las reservas de un banco de sangre. Registra donaciones, reserva para cada solicitud la unidad que corresponde según compatibilidad y vencimiento, descarta las unidades vencidas, genera alertas de vencimiento y de stock bajo, lista los donantes a convocar y estima el pedido semanal.

En el diseño se priorizaron tres aspectos:
- **Integridad:** las reglas de negocio tienen una sola definición y PostgreSQL respalda los invariantes con restricciones.
- **Trazabilidad:** cada cambio de estado de una unidad queda en una bitácora de solo inserción.
- **Concurrencia e idempotencia:** las escrituras se serializan con un lock de PostgreSQL, y un reintento con el mismo `request_id` y un contenido equivalente devuelve el resultado original.

Los datos son ficticios. La vida útil y la compatibilidad son las reglas simplificadas del desafío, no normas clínicas.

## Inicio rápido

Requisitos: Docker con Compose v2 y GNU Make; no hace falta instalar Python. Desde la raíz del repositorio clonado (`git clone https://github.com/GenesisMoraga/banco-de-sangre.git`):

```bash
make up
```

`make up` crea `.env` desde [`.env.example`](.env.example) (que documenta cada variable), construye las imágenes, levanta PostgreSQL y ejecuta `bootstrap --demo`: migra, importa el dataset y procesa sus solicitudes. Si termina bien, arranca la API y el proceso de mantenimiento y espera a que la API responda. Si falla, la API no arranca y `docker compose logs bootstrap` muestra el motivo.

| Qué | Dónde |
|---|---|
| Swagger UI | http://127.0.0.1:8000/api/docs/ |
| Esquema OpenAPI 3 | http://127.0.0.1:8000/api/schema/ |

Swagger UI carga sus archivos desde el CDN jsDelivr (`swagger-ui-dist@5`), así que la página necesita acceso a internet; la API y el esquema funcionan sin conexión. El puerto 8000 debe estar libre y se publica solo en `127.0.0.1`, porque la API no tiene autenticación (fuera de alcance).

| Comando | Uso |
|---|---|
| `make up` / `make down` | Levanta la demo o la detiene. `down` conserva la base, y un nuevo `up` no duplica nada |
| `make test` | Suite completa sobre PostgreSQL real. Un subconjunto: `make test ARGS="src/blood_bank/tests/acceptance -q"` |
| `make lint` | Ruff, `uv lock --check`, checks de Django y migraciones pendientes |
| `make defense-demo` | Escenario de defensa en la base de pruebas; imprime las respuestas HTTP reales |
| `make reset-demo CONFIRM=yes` | **Destructivo:** borra el inventario de la demo local y lo vuelve a cargar |

## Cómo probarla en 5 minutos

La demo queda a las **16:00 del 16-12-2026** (la fecha de referencia del dataset), después de procesar las solicitudes del día. En Swagger UI, cada operación se prueba con **Try it out**: se elige el ejemplo en la lista **Examples** (cuando lo hay), se completan los parámetros de la ruta y se pulsa **Execute**. Los cuerpos de ejemplo sirven tal cual. Sobre la base recién creada por `make up`, y en este orden, cada respuesta coincide con su ejemplo:

| Paso | Operación y ejemplo | Qué muestra |
|---|---|---|
| 1 | `POST /api/donations/`, «Donacion» | 201: la unidad con su vencimiento según el componente (R1) |
| 2 | `POST /api/blood-requests/`, «Solicitud» | 201 `fulfilled`: reserva la O+ idéntica que vence antes (R3, R4) |
| 3 | El mismo cuerpo otra vez | 200 `replayed: true`, misma reserva y sin consumir stock (R6). Con otra cantidad: 409 `REQUEST_ID_CONFLICT` |
| 4 | `POST /api/blood-requests/`, «SinStock» | 201 `rejected`: 30 A- con 3 compatibles, todo o nada |
| 5 | `GET /api/blood-requests/{request_id}/` con `REQ-DEMO-1`, y `GET /api/units/{unit_id}/` con el `unit_id` de `reservations` en la respuesta del paso 2 | Estado efectivo de la reserva y bitácora de la unidad |
| 6 | `GET /api/alerts/` | Unidades por vencer y los 8 grupos bajo su umbral (R7) |
| 7 | `GET /api/replenishment/weekly/` | Pedido recomendado por grupo, con sus valores intermedios |
| 8 | `GET /api/donors/call-list/` con `blood_group` = `O-` | Donantes elegibles en orden de convocatoria (R8). Fuera de Swagger, `+` se escribe `%2B` en la URL |
| 9 | `POST /api/reservations/{id}/transfuse/` con el `id` de `reservations` en la respuesta del paso 2 | 200; repetirlo da 409 |
| 10 | `POST /api/units/{unit_id}/discard/` con `U-1001`, «Baja» | Baja manual con motivo, que queda en la bitácora |

`GET /api/blood-requests/{request_id}/` con `REQ-0031` muestra un rechazo del propio dataset (receptor O- sin unidades compatibles). Los errores comparten un formato; el contrato es `code`, y Swagger documenta los de cada operación con un ejemplo por código. Por ejemplo, la API responde así a un componente inexistente:

```json
{
  "error": {
    "code": "VALIDATION_ERROR",
    "message": "The request has invalid fields.",
    "details": {"component": ["\"red_blood_cells\" is not a valid choice."]}
  }
}
```

## Arquitectura

Python 3.13, Django 5.2 LTS, Django REST Framework 3.18, drf-spectacular 0.30, PostgreSQL 17 (en todos los entornos, también en las pruebas), psycopg 3, Gunicorn, pytest, Ruff, uv, Docker Compose y GitHub Actions. Es un monolito modular con una sola app Django:

```mermaid
flowchart LR
    C[Cliente / Swagger] --> API[api: serializers y vistas]
    CMD[comandos: bootstrap, run_maintenance, reset_demo] --> S
    API --> S[services: casos de uso, transacciones y lock]
    API --> I
    CMD --> I
    S --> D[domain: reglas en Python puro]
    S --> M[models: tablas y restricciones]
    S --> I[integrations: lectura y validación del dataset]
    I --> F[(02_banco_sangre)]
    M --> PG[(PostgreSQL 17)]
    CL[clock: única fuente de tiempo] -.-> API
    CL -.-> S
    CL -.-> CMD
```

- **`domain/`** contiene las reglas que no dependen de la persistencia: vida útil, compatibilidad, prioridad de asignación, estados, alertas, elegibilidad y recomendación. No importa Django ni lee el reloj. La idempotencia y la concurrencia (R6) dependen además de los servicios y de PostgreSQL.
- **`services/`** coordina los casos de uso y gestiona las transacciones y los bloqueos; la API y los comandos usan los mismos servicios.
- **`api/`** valida, llama a un servicio y traduce a HTTP; no abre transacciones. Lee los umbrales de `umbrales.json` a través de `integrations/`.
- **`integrations/`** es la única capa que conoce el formato del dataset (columnas y valores en español); la usan `bootstrap`, los servicios de importación y la API.
- **Pruebas** en `src/blood_bank/tests/`: `unit/` (dominio), `integration/` (PostgreSQL, API y concurrencia) y `acceptance/` (CA1–CA7, demo y defensa).

## Modelo de datos y estados

```mermaid
erDiagram
    HEALTHCARE_FACILITY ||--o{ BLOOD_REQUEST : solicita
    DONOR |o--o{ BLOOD_UNIT : dona
    BLOOD_REQUEST |o--o{ RESERVATION : obtiene
    BLOOD_UNIT ||--o{ RESERVATION : "se reserva en"
    BLOOD_UNIT ||--o{ BLOOD_UNIT_EVENT : registra
    RESERVATION |o--o{ BLOOD_UNIT_EVENT : "abre o cierra"
    BLOOD_REQUEST |o--o{ BLOOD_UNIT_EVENT : origina
    BLOOD_UNIT {
        string unit_id PK
        string blood_group
        string component
        date expires_on
        string status
    }
    BLOOD_REQUEST {
        string request_id PK
        string fingerprint
        int requested_quantity
        string outcome
        int reserved_quantity
    }
    RESERVATION {
        int id PK
        string origin
        string status
        datetime expires_at
    }
    BLOOD_UNIT_EVENT {
        bigint id PK
        string from_status
        string to_status
        string reason
        datetime occurred_at
    }
```

- **`BloodRequest`** guarda el resultado original de cada solicitud, que no cambia después.
- **`Reservation`** es la única fuente del tiempo de una reserva. Las 14 reservas del dataset se importan sin solicitud (`legacy_import`).
- **`BloodUnitEvent`** es la bitácora: la aplicación solo inserta eventos, que se ordenan por `(occurred_at, id)`. Un evento puede referirse a la reserva que abre o cierra y a la solicitud que lo originó; ambas referencias son opcionales.
- **PostgreSQL respalda los invariantes** con CHECK, claves foráneas y un índice único parcial (a lo sumo una reserva activa por unidad). Además, el ORM de Django declara las relaciones con `PROTECT`, que impide desde la aplicación borrar filas referenciadas.

Estados de una unidad (R2). Una unidad registrada por donación empieza `available`; una importada empieza en el estado que trae el dataset (`available`, `reserved`, `transfused` o `discarded`). Cada transición escribe su evento en la misma transacción y los estados terminales no cambian. Una reserva nace `active` y se cierra una sola vez como `transfused`, `expired` (pasaron las 24 h) o `unit_discarded`.

```mermaid
stateDiagram-v2
    [*] --> available: donación o importación
    [*] --> reserved: importación
    [*] --> transfused: importación
    [*] --> discarded: importación
    available --> reserved: reserva (R4)
    reserved --> transfused: transfusión dentro de las 24 h
    reserved --> available: terminó la retención de 24 h
    available --> discarded: vencida (R5) o baja manual
    reserved --> discarded: vencida (R5) o baja manual
    transfused --> [*]
    discarded --> [*]
```

## Decisiones técnicas y supuestos

- **Estado efectivo.** Las lecturas aplican en memoria los vencimientos y las retenciones terminadas, con las mismas funciones del dominio, y no escriben. Así, una unidad vencida no aparece como disponible aunque aún no se haya materializado su descarte. El estado guardado converge en la siguiente escritura o corrida del mantenimiento; la corrección no depende de ese proceso.
- **Rechazos como resultados.** Un rechazo de negocio se registra junto con sus efectos obligatorios (por ejemplo, el descarte de una unidad vencida encontrada al evaluar). Una precondición incumplida no escribe nada y un error técnico revierte la transacción.
- **Sin admin ni interfaz** (fuera de alcance): el mantenimiento y el reset existen solo como comandos.

Supuestos ante ambigüedades del enunciado:

| Supuesto | Detalle |
|---|---|
| Vencimiento | Una unidad está vencida desde su fecha de vencimiento: `hoy >= expires_on` |
| Asignación | **Todo o nada**: si no alcanzan las compatibles, la solicitud se rechaza y no reserva ninguna |
| Rechazo por stock | **201** con `outcome: rejected`, porque la solicitud quedó registrada |
| Donación ya vencida | 201 y queda `discarded` en la misma transacción, con su bitácora |
| «Por vencer» (R7) | Disponibles o reservadas con 1 a N días restantes, con N por componente en `umbrales.json` |
| «Bajo el umbral» (R7) | Estrictamente menor |
| Plaquetas y plasma | Sus solicitudes responden 422 `UNSUPPORTED_COMPONENT`: el enunciado define compatibilidad solo para glóbulos rojos |
| Reservas heredadas | Cuentan sus 24 h desde la importación |
| Convocatoria (R8) | Primero la última donación más antigua; desempata `donor_id` |

## Concurrencia, idempotencia y atomicidad

- **Lock.** Cada escritura abre una transacción, toma `pg_advisory_xact_lock` (con `lock_timeout` de 5 s), recién entonces lee el instante efectivo, evalúa con el dominio y escribe. Así la prioridad R4 se calcula sobre un inventario estable, y el índice único parcial impide además dos reservas activas de la misma unidad. Si se agota la espera, la API responde 503 `INVENTORY_BUSY` con `Retry-After: 5`, sin persistir nada. El lock es cooperativo (lo toma todo el código de escritura de la aplicación) y las lecturas no lo usan.
- **Idempotencia** (R6, CA5). Una solicitud se identifica por `request_id` más una huella SHA-256 de su contenido clínico, que excluye `requested_at`. Mismo id y misma huella: se devuelve el resultado original (200, `replayed: true`) sin evaluar ni escribir. Mismo id con otro contenido: 409 `REQUEST_ID_CONFLICT`. La búsqueda ocurre bajo el lock, así que dos envíos simultáneos dejan una sola evaluación.
- **Atomicidad.** Una solicitud de varias unidades reserva todas o ninguna; un fallo a mitad de camino revierte la transacción.
- **Lecturas consistentes.** Cada consulta corre en un snapshot `REPEATABLE READ, READ ONLY` y toma su instante (`as_of`) después de fijarlo.

Las pruebas de concurrencia usan hilos y conexiones reales sincronizados con `pg_locks`, sin esperas arbitrarias para sincronizar los hilos: con una sola unidad, una solicitud se cumple y la otra se rechaza; el mismo `request_id` en paralelo deja una evaluación y un replay; una unidad que vence mientras la operación espera el lock no se reserva; al agotarse el timeout no se persiste nada y el reintento funciona.

## Tiempo, reloj de la demo y dataset

- **Una sola fuente de tiempo:** `blood_bank.clock`. Los instantes se guardan en UTC y las fechas de negocio son locales de America/Santiago: el vencimiento de una unidad usa la fecha local y las 24 h de una reserva son tiempo transcurrido. Cada escritura materializa primero los vencimientos pendientes (R5).
- **Reloj congelado.** La API y el mantenimiento corren con `FIXED_NOW=2026-12-16T16:00:00-03:00`: el reloj no avanza y el mantenimiento no hace avanzar el tiempo, así que la expiración de 24 h no se ve en vivo (las pruebas la cubren). Con `FIXED_NOW=` (vacío, en `.env` o en el shell) usan el reloj real.
- **Línea de tiempo monótona.** Una escritura con un instante anterior al último registrado falla con `CLOCK_REGRESSION` y no persiste nada; la hora no se ajusta en silencio. Por eso, después de operar con el reloj real no se puede volver a las 16:00 del 16-12 sobre la misma base: hace falta una demo nueva y aislada (otro `COMPOSE_PROJECT_NAME`) o un `make reset-demo CONFIRM=yes` deliberado.
- **Importación y replay** (`bootstrap --demo`, bajo un lock de inicialización). Valida los archivos antes de escribir (un error indica archivo, línea y campo); importa a las 08:00 del 16-12 (80 donantes, 1 establecimiento, 200 unidades con su vencimiento por R1 y 14 reservas heredadas) y procesa `solicitudes.jsonl` en orden cronológico, cada solicitud a su hora y con el mismo servicio que la API. Resultado: 40 líneas (35 solicitudes y 5 reintentos), 34 cumplidas y 1 rechazada (REQ-0031), 57 reservas nuevas, 16 descartes por vencimiento y 27 glóbulos rojos disponibles al final.
- **Repetible.** Volver a ejecutarlo no duplica filas ni deshace las operaciones de la API, y si se interrumpe, la siguiente ejecución continúa donde quedó. El replay debe correr sin otros escritores; Compose lo ordena así, porque la API y el mantenimiento arrancan cuando `bootstrap` termina.
- **El dataset** (`02_banco_sangre/`) se conserva sin cambios. Su procedencia está en [`LEEME.txt`](02_banco_sangre/LEEME.txt) y [`CODIGOS_N231.md`](02_banco_sangre/CODIGOS_N231.md).

## Aislamiento de la demo y protección del reset

- **Base de Compose.** `bootstrap`, `api`, `maintenance` y el contenedor de herramientas (`make test`, `make lint`) reciben `POSTGRES_HOST=db` y una `DATABASE_URL` vacía, así que una `DATABASE_URL` o un `POSTGRES_HOST` definidos en `.env` o en el shell no los redirigen a otro servidor. Pasar variables explícitamente con `docker compose run -e` sí cambia la conexión: es un uso deliberado.
- **`DATABASE_URL`** la sigue aceptando Django cuando se ejecuta fuera de Compose, contra otra base PostgreSQL.
- **`reset_demo`** actúa sobre la base seleccionada por `POSTGRES_DB` dentro del PostgreSQL local dedicado a la demo (servicio `db`) y exige confirmación (`CONFIRM=yes` en Make, `--yes` en el comando). Antes de ejecutar SQL revisa la configuración de conexión que usa Django y se niega si el host no es `db` o si la configuración viene de `DATABASE_URL`. La comprobación se basa en esa configuración, no en la identidad del servidor: dentro de Compose, `db` es el PostgreSQL del propio proyecto.
- **Pruebas.** Corren en una base de pruebas separada de la base de la demo.

## Recomendación semanal

`GET /api/replenishment/weekly/` estima, por grupo, las unidades a pedir para los próximos 7 días. Es una estimación orientativa, determinista y explicable, basada en las reglas ficticias del desafío; no usa modelos predictivos.

```text
observed_days     = días calendario desde la primera solicitud de los últimos 28 días locales hasta hoy (0 sin historial)
weekly_demand     = techo(unidades pedidas / observed_days × 7), o 0 si observed_days = 0
usable_units      = glóbulos rojos disponibles que siguen vigentes al final de los 7 días
recommended_units = max(0, weekly_demand + umbral − usable_units)
```

Ejemplo para A- tras `make up`, antes de los ejemplos de Swagger: 2 unidades pedidas en 1 día observado dan una demanda semanal de 14; con umbral 8 y 3 unidades utilizables, la recomendación es 19 (14 + 8 − 3).

- **Días observados globales:** se cuentan para todos los grupos a la vez; los días sin demanda de un grupo pesan como cero.
- **Demanda pedida, por grupo del receptor:** incluye las solicitudes rechazadas (demanda que el stock no cubrió) y excluye los reintentos (son la misma solicitud).
- **Fecha:** cuenta la fecha local que declara la solicitud (`requested_at`), hasta el final de hoy.
- **Horizonte de 7 días, conservador:** una unidad que vence dentro del horizonte no cuenta como stock, aunque podría usarse antes; esto puede sobrestimar el pedido.
- **Sensibilidad:** el dataset trae un solo día de demanda (`observed_days: 1`), que se multiplica por 7, así que un valor excepcional domina. La recomendación de A- pasa de 19 a 229 unidades después de registrar una solicitud adicional de 30 unidades, aunque resulte rechazada, debido a la proyección de un único día observado.
- **Cobertura por grupo idéntico:** no modela que un receptor A+ pueda recibir O+, ni el consumo de O- como último recurso. Sin historial, solo repone hasta el umbral.

La respuesta expone los valores intermedios para auditar cada cifra.

## Escenario de defensa: 30 O- con 12 disponibles

Un hospital pide 30 unidades para un receptor O- y hay 12 compatibles. La política es **todo o nada**, una decisión de negocio explícita:

```bash
make defense-demo    # corre en la base de pruebas; no toca el inventario de la demo
```

Resumen de las dos respuestas que imprime:

```text
HTTP 201  outcome: rejected   rejection_reason: insufficient_compatible_units
          requested_quantity: 30   reserved_quantity: 0   available_compatible_units: 12
          shortfall: 18   unfulfilled_quantity: 30   reservations: []
Reintento: HTTP 200, mismo resultado, replayed: true
```

- **Por qué:** según las reglas simplificadas del desafío, O- es la única alternativa compatible para un receptor O- y el último recurso para los demás grupos. Todo o nada evita inmovilizar durante 24 h esas 12 unidades en una necesidad que no se puede cubrir, y deja en quien pide la decisión de aceptar menos.
- **La respuesta informa** `shortfall` (18, las unidades que faltan en el inventario) y `unfulfilled_quantity` (30, las unidades que quedaron sin reservar).
- **Después:** el hospital puede reenviar con otro `request_id` y la cantidad disponible; las alertas y la convocatoria de donantes O- indican cómo reponer.
- **Evolución futura:** reservas parciales. El modelo ya contempla el resultado `partially_fulfilled` (campo `allow_partial`), pero hoy `allow_partial: true` responde 400.

## Pruebas y verificación

`make test` y `make lint`. El desarrollo siguió TDD por comportamiento: las reglas y los casos de uso partieron de pruebas que fallaban por el motivo esperado. Se complementa con pruebas de integración sobre PostgreSQL, de aceptación (CA1–CA7, dataset completo y defensa) y de regresión automatizadas que quedan en la suite para los defectos de revisión que se pudieron reproducir así. Los experimentos independientes de validación (simulaciones, mutaciones y verificaciones en copias aisladas) se ejecutaron aparte y no forman parte de la suite.

- **Valores esperados** del enunciado, de `ejemplos_aceptacion.json` o de cálculos independientes, no del código bajo prueba; las cifras del replay y de los ejemplos se obtuvieron con simulaciones separadas del código de producción.
- **Invariantes:** tras las pruebas de servicios, concurrencia y dataset, `assert_invariants()` verifica en la base la coherencia entre unidades, reservas y bitácora, la secuencia y monotonía de los eventos y las cantidades de cada solicitud.
- **Contrato OpenAPI:** `spectacular --validate --fail-on-warn` corre como prueba, y otra ejecuta los ejemplos de Swagger sobre la base de la demo comparando cada respuesta completa.
- **Aceptación** sin `skip`, `xfail` ni `xpass`.
- **CI:** GitHub Actions ejecuta `make lint`, `make test` y `make up` en cada push a `main` y en cada pull request.

<details>
<summary><strong>Trazabilidad R1–R8 y CA1–CA7</strong></summary>

Las pruebas llevan el identificador de la regla o el criterio en su nombre (`test_r4_...`, `test_ca2_...`).

| Regla o criterio | Dominio (`unit/`) | Servicio, API y aceptación |
|---|---|---|
| R1 Vida útil | `test_blood.py` | `test_donations.py`, `test_dataset_import.py` |
| R2 Estados y retención de 24 h | `test_lifecycle.py` | `test_inventory.py`, `test_reservations.py`, `test_maintenance.py` |
| R3 Compatibilidad | `test_compatibility.py` | `test_allocation_service.py` |
| R4 Prioridad de asignación | `test_allocation.py` | `test_allocation_service.py`, `test_api_requests.py` |
| R5 Vencidas | `test_blood.py`, `test_lifecycle.py` | `test_expirations.py`, `test_concurrency.py` |
| R6 Idempotencia y concurrencia | — | `test_idempotency.py`, `test_concurrency.py`, `test_api_requests.py` |
| R7 Alertas | `test_alerts.py` | `test_alerts_and_donors.py`, `test_api_reports.py` |
| R8 Convocatoria | `test_donors.py` | `test_alerts_and_donors.py`, `test_api_reports.py` |
| CA1, CA2, CA3, CA5, CA6 | — | `acceptance/test_allocation_criteria.py` |
| CA4, CA7 | — | `acceptance/test_donation_criteria.py` |
| Dataset completo, replay y reinicio | — | `acceptance/test_demo.py` |
| Defensa (30 O- con 12) | — | `acceptance/test_defense.py` |
| Recomendación semanal | `test_replenishment.py` | `integration/test_replenishment.py` |
| Aislamiento del reset | — | `integration/test_reset_demo.py` |

</details>

## Uso de inteligencia artificial

Desarrollé este proyecto con apoyo de dos herramientas de IA, cada una con un rol distinto.

Mi trabajo se centró en interpretar los requisitos y sus ambigüedades, elegir la arquitectura, evaluar las alternativas que surgieron y tomar las decisiones de negocio, como la asignación todo o nada o el aislamiento de la base de demostración. También revisé los resultados de cada etapa y decidí qué hallazgos corregir. Al final levanté la aplicación con `make up` y probé los endpoints desde Swagger UI.

Usé **Claude Code** para desarrollar la mayor parte del código, las pruebas, las correcciones y la documentación, a partir de un plan por etapas. Usé **Codex** como revisor independiente: analizó el código, el diseño, la concurrencia, las pruebas y los casos límite al cierre de cada grupo de etapas. Sus hallazgos no se aplicaron directamente: cada defecto se reprodujo primero, en general con una prueba automatizada que fallaba, y después se corrigió.

Un ejemplo: Codex detectó que una `DATABASE_URL` definida en `.env` podía redirigir los servicios de la demo a otra base, y que `reset_demo` podía eliminar los registros del inventario de una base distinta de la prevista. El problema de `reset_demo` se reprodujo con pruebas automatizadas que quedaron en la suite, y el de Compose con una verificación de la configuración resuelta de cada servicio. Después se fijó Compose a la base local y se limitó `reset_demo` a la base de la demo. Por último se verificó con una base señuelo con filas marcadoras, que quedó intacta.

Para validar lo producido con IA usé:
- **Pruebas automatizadas** sobre PostgreSQL real, incluidas pruebas de concurrencia con conexiones independientes.
- **Simulaciones independientes** del replay y de los ejemplos, escritas sin usar el código de producción, y conteos directos sobre el dataset.
- **Mutaciones de código:** defectos deliberados en copias del código (por ejemplo, leer el reloj antes del lock o quitar la verificación de la huella) para confirmar que las pruebas los detectaban.
- **Verificación en limpio** en proyectos Docker Compose aislados, que reproducen el flujo de un evaluador desde una copia limpia.
- **Integración continua** en GitHub Actions.

## Limitaciones y mejoras futuras

- **Escala:** el lock global serializa las escrituras y cada escritura recorre las unidades vivas; es suficiente para el volumen del desafío.
- **Varias instancias:** con relojes desfasados, la guarda de monotonía podría rechazar escrituras legítimas.
- **`as_of`** es el instante con que se evalúan los estados efectivos sobre un snapshot consistente; no es una reconstrucción histórica exacta del inventario en ese instante.
- **Swagger UI** depende del CDN, y la API no tiene autenticación (fuera de alcance).

Mejoras futuras:
- Reservas parciales opcionales (`allow_partial`), manteniendo el todo o nada por defecto.
- Validación de los códigos N231 (tipo de identificador, región, comuna y servicio de salud) contra los catálogos incluidos en el dataset.
- Más historial de demanda y una recomendación que considere la sustitución por compatibilidad.
- Despliegue gestionado con una base externa configurada deliberadamente, y autenticación con auditoría por usuario.

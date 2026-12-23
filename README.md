# banco-de-sangre

Servicio back-end para el inventario de un banco de sangre ficticio: registra donaciones, reserva la unidad compatible para cada solicitud, descarta unidades vencidas, genera alertas y lista donantes elegibles para convocar.

> Proyecto en desarrollo. Las secciones de arquitectura y pruebas se agregarán a medida que se implementen.

## Estructura del repositorio

```text
src/                  código Python de producción y de pruebas (directorio fuente, no es un paquete)
  config/             configuración de Django: settings, urls y wsgi
  blood_bank/         única aplicación Django del monolito modular
    tests/            pruebas de la aplicación
  manage.py
02_banco_sangre/      dataset original del desafío, sin modificaciones
Dockerfile, compose.yaml, Makefile, pyproject.toml, uv.lock, .github/
                      infraestructura, dependencias, herramientas y CI
```

Los imports son absolutos desde `blood_bank` y `config`, nunca desde `src`. Los comandos de Django se ejecutan desde la raíz del repositorio como `python src/manage.py <comando>`; sin Python local, por ejemplo: `docker compose run --rm dev python src/manage.py check`.

## Ejecución local

Requisitos: Docker con Compose v2 y GNU Make. No es necesario instalar Python ni uv en el equipo: las herramientas se ejecutan dentro de contenedores.

```bash
make up      # construye y levanta PostgreSQL 17 y la API en http://localhost:8000; espera a que la API responda
make test    # ejecuta pytest contra PostgreSQL; subconjunto: make test ARGS="src/blood_bank/tests/integration -q"
make lint    # Ruff (lint y formato), uv lock --check, checks de Django y migraciones pendientes
make fmt     # aplica el formato y las correcciones seguras de Ruff
make down    # detiene los servicios; conserva el volumen de la base de datos
make help    # lista los comandos disponibles
```

`make up`, `make test`, `make lint` y `make fmt` crean `.env` a partir de [`.env.example`](.env.example) si no existe. El archivo `.env` no se versiona.

| Variable | Uso |
|---|---|
| `DJANGO_SECRET_KEY` | Clave de Django, obligatoria. El valor de ejemplo sirve solo para desarrollo local. |
| `DJANGO_DEBUG` | `true` o `false`; por defecto `false`. |
| `DJANGO_ALLOWED_HOSTS` | Hosts permitidos, separados por comas. |
| `POSTGRES_DB`, `POSTGRES_USER`, `POSTGRES_PASSWORD` | Credenciales de PostgreSQL. Compose las entrega desde una misma fuente a la base, a la API y al contenedor de herramientas (más `POSTGRES_HOST=db`). Se pasan como variables separadas, sin codificación URL. |
| `DATABASE_URL` | Opcional y solo para la API. URL completa de PostgreSQL (por ejemplo, Neon); tiene prioridad sobre las variables `POSTGRES_*`. Los caracteres reservados deben ir codificados (`%XX`). `make test` y las herramientas la ignoran y usan siempre el PostgreSQL local. |

La aplicación solo funciona con PostgreSQL: sin la configuración de la base no arranca, rechaza URLs de otros motores y no existe un respaldo en SQLite. El puerto 8000 se publica solo en `127.0.0.1`, porque la API no tiene autenticación.

### API y documentación

La API vive bajo `http://localhost:8000/api/`. Swagger UI está en [`/api/docs/`](http://localhost:8000/api/docs/) y el esquema OpenAPI 3, en [`/api/schema/`](http://localhost:8000/api/schema/).

- **La API responde antes de tener inventario.** `make up` termina cuando el healthcheck de `api` recibe 200 en `/api/docs/`. Eso confirma que Gunicorn y Django atienden HTTP, pero no consulta la base de datos. Las tablas y el dataset los carga `bootstrap`, y hasta entonces los endpoints del inventario responden 500 `INTERNAL_ERROR`. Para cargarlos: `docker compose exec api python src/manage.py bootstrap`. Repetirlo no cambia nada.
- **Swagger UI necesita acceso a internet.** La página carga sus archivos desde el CDN jsDelivr (`swagger-ui-dist@5`), así que sin ese acceso no se muestra. La API y el esquema `/api/schema/` no dependen del CDN.
- **Los ejemplos de Swagger** siguen una secuencia sobre el dataset recién importado, el 16-12-2026 desde las 16:00 (la descripción del esquema lo detalla). Con el reloj real, o después de otras operaciones, la API puede elegir otras unidades y los instantes cambian.

La integración continua (GitHub Actions) ejecuta `make lint`, `make test` y `make up` (construye la imagen de la aplicación y espera a que responda HTTP) en cada push a `main` y en cada pull request.

## Dataset del desafío

La carpeta [`02_banco_sangre/`](02_banco_sangre/) contiene el dataset original entregado por los organizadores del desafío «Problema 2 · Back-end e integraciones: Banco de sangre».

- **Carácter ficticio.** Según [`LEEME.txt`](02_banco_sangre/LEEME.txt), los datos son 100 % ficticios: no corresponden a personas, pacientes ni registros reales. Los códigos DEIS de los establecimientos (999001 en adelante) son inventados.
- **Reglas de ejemplo.** La vida útil de los componentes y las reglas de compatibilidad son ejemplos del desafío, no normas técnicas ni clínicas.
- **Catálogos N231.** La carpeta `codigos_n231/` contiene listas de la Norma Técnica N°231 del Ministerio de Salud (DEIS), versión v1.0.0, copiadas sin cambios. Su fuente y alcance se detallan en [`CODIGOS_N231.md`](02_banco_sangre/CODIGOS_N231.md). La norma no regula la sangre ni los hemocomponentes; los códigos de grupo sanguíneo y de componente son propios del desafío.
- **Propósito.** El dataset se incluye para que la solución sea reproducible: alimenta las pruebas de aceptación (CA1–CA7), la carga inicial de datos y la demostración del procesamiento de solicitudes. La fecha de referencia del dataset es el 16-12-2026.
- **Integridad.** Los archivos se conservan sin modificaciones. La solución los lee mediante una capa de integración que traduce su formato (columnas y valores en español) al modelo interno.

| Archivo | Contenido |
|---|---|
| `unidades.csv` | Inventario de unidades: grupo, componente, fecha de extracción y estado. |
| `solicitudes.jsonl` | Solicitudes de glóbulos rojos, incluidas repeticiones intencionales del mismo `request_id`. |
| `donantes.csv` | Donantes con grupo, fecha de última donación y condición de diferido. |
| `establecimientos.csv` | Establecimiento solicitante con códigos de región, comuna y servicio de salud. |
| `umbrales.json` | Stock mínimo de glóbulos rojos por grupo y días de alerta de vencimiento por componente. |
| `ejemplos_aceptacion.json` | Casos de los criterios de aceptación con su resultado esperado. |
| `LEEME.txt`, `CODIGOS_N231.md`, `codigos_n231/` | Aviso de datos ficticios, diccionario de columnas y catálogos N231. |

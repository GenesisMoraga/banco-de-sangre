# banco-de-sangre

Servicio back-end para el inventario de un banco de sangre ficticio: registra donaciones, reserva la unidad compatible para cada solicitud, descarta unidades vencidas, genera alertas y lista donantes elegibles para convocar.

> Proyecto en desarrollo. Las secciones de arquitectura, ejecución y pruebas se agregarán a medida que se implementen.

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

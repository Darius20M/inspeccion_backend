# Inspección, evidencias e informe

El flujo parte de una reserva confirmada, tanto de empresa como de un evaluador independiente. El evaluador asignado registra el checklist, sube las fotos y entrega el resultado. La API valida la entrega y el worker publica el informe PDF en Cloudflare R2.

## Preparación y ejecución

1. Un administrador de plataforma publica una plantilla para el tipo de servicio. La plantilla tiene título, campos obligatorios y cantidad mínima de fotos. El backend conserva cada versión. Las inspecciones iniciadas conservan su plantilla aunque se publique otra.
2. Desde la hora programada, el evaluador asignado inicia la inspección y el bloque pasa a `in_progress`. El backend comprueba la verificación profesional y el rol o membresía aplicable. Reintentar el inicio recupera la misma inspección.
3. El evaluador guarda borradores con la `revision` que recibió de la API. Si otra edición cambió esa revisión, el servidor devuelve `409 INSPECTION_REVISION_CHANGED` y la revisión vigente. La app puede mantener su copia y volver a aplicar los cambios después de consultar el estado.
4. Al entregar, el backend valida las respuestas obligatorias y las fotos requeridas. Si todavía hay una carga pendiente, el evaluador debe confirmarla o retirarla. La entrega congela el resultado, marca el bloque como completado y crea el trabajo del PDF en la misma transacción.
5. El cliente y el gestor de la empresa autorizada pueden consultar el checklist entregado y sus fotos. El PDF pasa de `pending` a `ready` cuando el worker termina. Ante un fallo temporal, el worker reintenta. Una vez agotados los reintentos, el evaluador asignado puede volver a encolarlo.

Al confirmar la entrega, el WebSocket del cliente actualiza `published_reports` con las entregas más recientes de su cuenta. El mismo dato está disponible en `GET /customer/active-state` al reconectar. La app usa el identificador de la cita para abrir el informe autenticado incluso mientras el PDF se prepara.

Durante la inspección, `GET /bookings/{booking_id}/journey` devuelve `inspection_progress` al cliente titular, con el número de puntos guardados (`recorded`) y el total de la plantilla (`total`). Las respuestas, notas y evidencias se consultan después de la entrega. La app actualiza el contador cada tres segundos mientras el seguimiento está abierto.

## Calificación del servicio

La migración `0023_inspection_ratings` guarda una calificación por cita. El cliente titular puede enviarla cuando el evaluador entrega la inspección. El PDF puede seguir pendiente. El servidor toma el evaluador del bloque de la cita, valida entre una y cinco estrellas y admite un comentario opcional de hasta 500 caracteres.

- `GET /bookings/{booking_id}/inspection-rating` devuelve la opinión guardada o `null` para una cita elegible.
- `PUT /bookings/{booking_id}/inspection-rating` guarda `stars` y `comment`. Un reintento con los mismos valores devuelve la calificación existente. Otro envío con valores distintos devuelve `409 INSPECTION_RATING_ALREADY_SUBMITTED`.
- `GET /me/evaluator/inspection-ratings` devuelve al evaluador su promedio, el total y hasta cinco comentarios recientes sin identificar al cliente.

En `GET /bookings`, `service_rating.stars` es `null` cuando la cita admite una calificación pendiente y contiene las estrellas cuando ya se ha enviado.

## Consultas de soporte

La migración `0024_booking_support` habilita las consultas asociadas a una cita. El cliente titular puede crearlas y consultarlas en `/bookings/{booking_id}/support-cases`. La app envía un UUID por consulta para que repetir el mismo envío recupere el caso existente. El panel privado **Soporte** usa `GET /admin/booking-support-cases` y `PUT /admin/booking-support-cases/{case_id}/response` para responder. La respuesta se registra en auditoría y aparece en la app del cliente.

Un campo de plantilla `check` acepta `pass`, `fail` o `not_applicable`. Un campo `text` acepta texto y `integer` acepta un número entero no negativo hasta 100 000 000. Cada respuesta puede llevar `note`. Para quitar una respuesta del borrador, envía `null` para su clave. El campo `notes` contiene observaciones generales. La API conserva el borrador en el servidor. La app puede encolar ediciones y cargas locales cuando implemente la sincronización sin conexión.

El borrador también admite `vin` y `odometer_km`, ambos opcionales e independientes de la plantilla. El VIN se guarda en mayúscula y debe tener 17 caracteres alfanuméricos sin I, O ni Q. El kilometraje admite enteros de 0 a 100 000 000. Enviar `null` borra el dato del borrador y omitirlo conserva su valor. Solo el evaluador asignado puede editar estos campos con la `revision` vigente. Al entregar, los valores quedan en el informe y se incorporan al PDF generado. La migración `0029_inspection_vehicle_data` deja los nuevos campos vacíos en inspecciones anteriores.

## Evidencias privadas en R2

Envía `client_id` (UUID generado por el cliente), `content_type`, `size_bytes`, `sha256` en hexadecimal y, si corresponde, `caption`. La API acepta JPEG, PNG y WebP estáticos de hasta 8 MiB y 20 megapíxeles. Cada inspección admite hasta 20 evidencias pendientes o verificadas. Reutilizar `client_id` con los mismos datos recupera la carga existente.

1. El backend emite una URL firmada de `PUT` para el objeto temporal. Usa el mismo `Content-Type` y el tamaño exacto indicados por la respuesta. En navegadores, el cliente HTTP genera `Content-Length` a partir de los bytes.
2. Tras subir, confirma la evidencia. El backend comprueba tamaño y SHA-256, abre la imagen, aplica la orientación, elimina metadatos y genera una copia JPEG de hasta 2048 píxeles por lado. Esa copia reside en una ruta distinta a la de carga y tiene su propio SHA-256.
3. Los clientes autorizados pueden solicitar una URL firmada de descarga para la copia verificada. El PDF incluye miniaturas de las fotos entregadas. Su descarga también requiere una URL firmada de corta duración. Trata las URL firmadas como credenciales mientras estén vigentes.

El worker retira los objetos temporales tras vencer sus permisos de carga y purga las cargas abandonadas después de 24 horas. Los reintentos de limpieza y generación usan el mismo espacio de nombres. Las fotos y los PDF se guardan bajo `inspeccion-vehicular/{ambiente}/` en el bucket configurado. La API firma los enlaces usando el endpoint S3 de R2. Si se va a cargar desde un navegador, configura los orígenes y métodos correspondientes en CORS del bucket compartido. [Documentación de URLs firmadas de Cloudflare R2](https://developers.cloudflare.com/r2/api/s3/presigned-urls/) · [CORS en R2](https://developers.cloudflare.com/r2/buckets/cors/)

## API

Prefijo `/api/v1`. Todas las rutas requieren `app-key` y Bearer vigente. Los usuarios reciben acceso según su relación con la reserva. Solo el evaluador asignado accede al borrador y ejecuta cambios.

| Ruta | Operación |
| --- | --- |
| `GET` y `POST /admin/service-types/{service_id}/inspection-templates` | Listar versiones o publicar una nueva. Requiere administrador web con TOTP. |
| `POST /bookings/{booking_id}/inspection/start` | Iniciar o recuperar la inspección de la reserva. |
| `GET /bookings/{booking_id}/inspection`, `GET /inspections/{id}` | Consultar checklist, estado y revisión. |
| `PATCH /inspections/{id}` | Guardar `answers` y `notes` del borrador con `revision`. |
| `POST /inspections/{id}/evidence/upload-url` | Crear o recuperar un permiso de carga. |
| `POST /inspections/{id}/evidence/{evidence_id}/confirm` | Validar y guardar la copia privada. |
| `GET /inspections/{id}/evidence` | Listar evidencias visibles para el actor. |
| `GET /inspections/{id}/evidence/{evidence_id}/download` | Obtener un enlace temporal para descargar la foto verificada. |
| `DELETE /inspections/{id}/evidence/{evidence_id}` | Retirar una evidencia del borrador. |
| `POST /inspections/{id}/submit` | Entregar con `revision` y encolar un único informe. |
| `GET /inspections/{id}/report` | Consultar estado y obtener enlace temporal cuando el PDF esté listo. |
| `GET /inspections/{id}/report/file` | Descargar el PDF listo con la sesión autorizada. La respuesta se entrega sin caché y conserva la verificación de integridad del archivo publicado. |
| `POST /inspections/{id}/report/retry` | Volver a encolar un informe que agotó sus reintentos. |

## Configuración y pruebas

Configura `OBJECT_STORAGE_ENDPOINT`, `OBJECT_STORAGE_BUCKET`, `OBJECT_STORAGE_ACCESS_KEY`, `OBJECT_STORAGE_SECRET_KEY` y `OBJECT_STORAGE_REGION` en el entorno privado. `STORAGE_URL_TTL_SECONDS` vale 300 por defecto. Aplica la revisión `0006_inspection_reports`. Docker Compose inicia `inspection-worker` para procesar informes y limpiar cargas temporales. Fuera de Compose, ejecútalo junto con la API:

```bash
python -m app.workers.inspection_tasks
```

Las pruebas de integración usan PostgreSQL temporal y almacenamiento simulado. Verifican permisos, revisiones de borrador, validación de archivos, protección contra sobrescrituras, PDF con fotos y reintentos. La validación operativa del bucket puede hacerse con una sonda firmada bajo el prefijo propio y eliminación del objeto al terminar.

## Inteligencia vehicular

El cliente puede enviar un VIN de 17 caracteres a `POST /api/v1/vehicle-intelligence/lookup` con su sesión. El backend consulta MCP.VIN, normaliza la información de NHTSA y EPA y devuelve el modelo del catálogo cuando encuentra una coincidencia única. Se admite elegir marca, modelo y año manualmente. La cotización admite los campos opcionales `vin` y `vehicle_details`.

Se reutilizan las consultas guardadas por VIN. Al cotizar se conserva la información disponible y el evaluador puede corregir el VIN al inspeccionar. Si lo introduce durante la inspección, el backend busca los datos al entregar. Cuando el servicio externo no responde, la reserva y el informe físico siguen su curso. La información incluida queda fijada en la inspección y se usa en la pantalla y el PDF.

La sección muestra fuentes y fecha de consulta. Las fotografías seleccionadas corresponden a vehículos de prueba antes del impacto. El consumo estimado conserva los rangos disponibles. Las campañas y las reclamaciones corresponden al modelo, y los hallazgos vinculados solo emplean controles físicos identificables del checklist. Se sigue utilizando la inspección física para la puntuación de CHEQUEALO.

La migración `0031_vehicle_intelligence` añade la caché y los datos guardados en la inspección. Aplica `alembic upgrade head` antes de desplegar la API y los workers que generan el PDF.

En **Inspección inteligente**, el evaluador puede reutilizar la ficha guardada con la reserva o consultar la misma ruta de VIN. El API consulta `GET https://mcp.vin/api/vin/{vin}` desde el servidor. `PATCH /inspections/{id}` acepta `smart_checks` con las claves de `vehicle_intelligence.recommendations` y los resultados `pass`, `fail` o `unverified`. La autorización y el control de revisión son los del borrador. Guardar otro VIN descarta las comprobaciones complementarias anteriores. La migración `0032_inspection_smart_checks` conserva estos resultados junto con la inspección.

El informe presenta la verificación física por separado de los antecedentes del modelo. Las referencias de neumáticos y presión indican el vehículo de prueba. El porcentaje sigue usando los controles de la plantilla. Una anomalía complementaria confirmada se señala en el resumen del informe y las campañas por sí solas quedan como contexto.

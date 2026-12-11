# APIs por rol y búsqueda del evaluador

Las entradas nuevas viven en `app/roles/evaluator/` y `app/roles/customer/`. Los contratos geográficos compartidos están en `app/roles/shared.py`. Los dominios existentes (`app/modules/auth`, `checkout`, `payments`, `bookings`, `calendar`, etc.) siguen siendo compartidos: no se copian modelos, reglas financieras ni reglas de asignación dentro de cada rol. Las URLs anteriores siguen disponibles para compatibilidad.

## Evaluador: implementación disponible

Las rutas HTTP de búsqueda usan `app-key` y `Authorization: Bearer <access_token>`. Iniciar y mantener una búsqueda del evaluador independiente requiere cuenta activa y verificada, rol activo, perfil aprobado y proveedor publicado. Si se desactiva el proveedor, se detiene la búsqueda y el evaluador debe iniciarla de nuevo al reactivar el perfil.

- `GET /api/v1/evaluator/search`: snapshot actual, solicitudes autorizadas y última asignación.
- `POST /api/v1/evaluator/search/start`: `{latitude, longitude, radius_km?: 10}`; radio permitido de 1 a 50 km.
- `POST /api/v1/evaluator/search/stop`: `{search_id}`. Un comando antiguo no detiene una búsqueda nueva ni la de otra sesión.
- `PUT /api/v1/evaluator/search/location`: `{search_id, latitude, longitude}`.
- `POST /api/v1/evaluator/realtime-ticket`: ticket de 30 segundos, de un solo uso, ligado al usuario y su sesión.
- `POST /api/v1/evaluator/requests/{id}/accept` recibe `{search_id}`. Calcula la ruta con la posición de la búsqueda activa. Repetir una aceptación exitosa devuelve la misma asignación.
- `POST /api/v1/evaluator/requests/{id}/decline`: `{search_id}`; rechaza la oferta con las reglas existentes.

### WebSocket

Abrir `wss://<api-host>/api/v1/evaluator/realtime` y enviar, antes de 10 segundos:

```json
{"type":"authenticate","ticket":"<ticket recién obtenido por HTTP>"}
```

No colocar credenciales en el URL. El socket valida el origen web, consume el ticket y comprueba de nuevo usuario, sesión y rol durante la conexión. Se permiten hasta tres sockets por usuario y proceso. Los clientes nativos pueden usar el origen de la propia API; los orígenes web externos deben estar en `AUTH_ALLOWED_ORIGINS`.

El servidor entrega snapshots completos y autoritativos:

```json
{
  "type":"snapshot",
  "server_time":"2026-12-01T12:00:00Z",
  "search_id":"<uuid>",
  "active":true,
  "position":{"latitude":18.478,"longitude":-69.933},
  "requests":[],
  "assignment":null,
  "test_requests_enabled":false
}
```

Reemplazar la lista por identificador; no añadir duplicados. El snapshot inicial también recupera cambios perdidos durante una desconexión. Solicitudes retiradas, canceladas o vencidas desaparecen del snapshot.

Enviar cada 20 segundos mientras la app esté en primer plano:

```json
{"type":"ping","search_id":"<uuid>","position":{"latitude":18.478,"longitude":-69.933}}
```

La disponibilidad vence tras `REALTIME_LEASE_SECONDS` (75 segundos por defecto) sin actividad. El modo de búsqueda no depende de la pestaña visible. Si el evaluador recibe una oferta elegible y tiene avisos activados, el worker push también puede entregarla al teléfono con la app en segundo plano. El plazo de búsqueda y el vencimiento de la oferta siguen aplicando.

El canal usa PostgreSQL `LISTEN/NOTIFY` para despertar a los sockets cuando cambian ofertas, checkouts o búsquedas desactivadas. Los triggers cubren cambios hechos por workers u otros procesos. Las notificaciones solo contienen una señal, sin información del cliente. Se reconcilia además cada `REALTIME_SNAPSHOT_SECONDS` (10 segundos) para vencimientos, revocaciones o cortes del listener. Cada snapshot abre una transacción corta y libera su conexión entre eventos.

El chat de la cita consulta `GET /bookings/{booking_id}/messages` y recibe `read_at` por mensaje. Con la conversación abierta, `POST /bookings/{booking_id}/messages/read` confirma la lectura hasta `through_message_id`. El servidor actualiza solamente los mensajes de la otra persona en esa cita y conserva la fecha de la primera lectura.

`LISTEN` utiliza una conexión de sesión; para Neon se evita el host `-pooler` únicamente en esa conexión. La base debe ser accesible desde el servidor. No usar una piscina de transacciones para el listener persistente.

### Ofertas reales y rutas

La bandeja incorpora ofertas automáticas `now` a domicilio. La primera ronda prioriza a los evaluadores independientes con una búsqueda vigente y dentro del radio. El worker revisa los cupos cada cinco segundos y los vuelve a ofrecer si un evaluador pausa la búsqueda, pierde su sesión, sale del radio o desactiva su proveedor. Las empresas elegibles siguen recibiendo ofertas por su canal cuando no hay independientes conectados. El checkout conserva su autorización, el plazo global, el calendario y la exclusión de doble ganador. La aceptación válida del evaluador confirma la cita y habilita el seguimiento del cliente.

Antes de asignar, el servidor consulta alternativas de conducción de Mapbox Directions (o Google Routes si no hay token de Mapbox), selecciona la de menor distancia y desempata por duración. Devuelve distancia, duración y geometría GeoJSON en orden `[longitud, latitud]`. Si el proveedor de mapas está indisponible, la cita se confirma y el seguimiento puede consultar una ruta cuando tenga datos suficientes.

La llamada externa se realiza sin bloquear filas ni retener una conexión de base de datos. Después se revalidan sesión, permisos, posición, búsqueda y vencimiento antes de confirmar. Un desplazamiento superior a 100 metros durante el cálculo devuelve `409 ROUTE_ORIGIN_CHANGED` para recalcular. La ubicación del cliente es aproximada antes de aceptar y exacta en la asignación autorizada.

Configurar `MAPBOX_ACCESS_TOKEN` o `MAPS_API_KEY` en el servidor. Nunca registrar tokens ni URLs con credenciales del proveedor.

## Evaluaciones activas del cliente

Inicio consulta `GET /api/v1/customer/active-state` y recibe los cambios siguientes por `/api/v1/customer/realtime`. La suscripción usa un ticket de un solo uso de `POST /api/v1/customer/realtime-ticket` con vigencia de 30 segundos. Los tickets de cliente y evaluador se validan por separado.

Cada mensaje `customer_snapshot` contiene la solicitud activa y las reservas confirmadas o en curso de la cuenta autenticada. Si ya no hay evaluaciones activas, se envían `flow: null` y `reservations: []`. Los eventos de PostgreSQL se publican después del commit. El mensaje omite coordenadas y datos de pago. Inicio consulta por HTTP si se interrumpe la conexión.

El campo opcional `journey_status` indica el avance de una reserva asignada. La primera salida y la llegada despiertan el canal. Las posiciones GPS intermedias se consultan en el seguimiento de la reserva.

### Contratos de búsqueda reservados

Estas rutas están en OpenAPI, comprueban autenticación y rol de cliente, y responden `501 CUSTOMER_REALTIME_NOT_IMPLEMENTED` sin escribir datos:

- `POST /api/v1/customer/searches`: `{checkout_id, position: {latitude, longitude}, vehicle_description}`.
- `GET /api/v1/customer/searches/{search_id}`.
- `POST /api/v1/customer/searches/{search_id}/cancel`.

El equipo de cliente debe conectar estos contratos al checkout cotizado y autorizado existente; el cliente nunca proporciona el precio ni el ingreso del evaluador. Las APIs de cliente anteriores no se reemplazaron por stubs.

## Arranque y validación

Aplicar `alembic upgrade head` antes de iniciar la API. Uvicorn requiere soporte WebSocket (dependencia `websockets` incluida). En un proxy inverso habilitar el upgrade WebSocket y conservar HTTPS/WSS.

Las pruebas de integración utilizan PostgreSQL aislado mediante `TEST_DATABASE_URL`. Cubren publicación del proveedor, desconexión, prioridad de evaluadores conectados, avance de rondas, entrega WebSocket, vencimiento, revocación y aceptación idempotente. Las pruebas unitarias validan alternativas de ruta y rechazan métricas o geometrías inválidas.

# APIs por rol y búsqueda del evaluador

Las entradas nuevas viven en `app/roles/evaluator/` y `app/roles/customer/`. Los contratos geográficos compartidos están en `app/roles/shared.py`. Los dominios existentes (`app/modules/auth`, `checkout`, `payments`, `bookings`, `calendar`, etc.) siguen siendo compartidos: no se copian modelos, reglas financieras ni reglas de asignación dentro de cada rol. Las URLs anteriores siguen disponibles para compatibilidad.

## Evaluador: implementación disponible

Todas las rutas HTTP usan `app-key` y `Authorization: Bearer <access_token>`. Requieren una cuenta activa y verificada, rol global `EVALUATOR` activo y perfil aprobado. Esta búsqueda es la del evaluador independiente; los equipos de empresas conservan su asignación administrada existente.

- `GET /api/v1/evaluator/search`: snapshot actual, solicitudes autorizadas y última asignación.
- `POST /api/v1/evaluator/search/start`: `{latitude, longitude, radius_km?: 10}`; radio permitido de 1 a 50 km.
- `POST /api/v1/evaluator/search/stop`: `{search_id}`. Un comando antiguo no detiene una búsqueda nueva ni la de otra sesión.
- `PUT /api/v1/evaluator/search/location`: `{search_id, latitude, longitude}`.
- `POST /api/v1/evaluator/realtime-ticket`: ticket de 30 segundos, de un solo uso, ligado al usuario y su sesión.
- `POST /api/v1/evaluator/requests/{id}/accept`: `{search_id}`. Devuelve la asignación y su ruta; repetir la aceptación devuelve la misma asignación.
- `POST /api/v1/evaluator/requests/{id}/decline`: `{search_id}`; rechaza la oferta con las reglas existentes.
- `POST /api/v1/evaluator/search/test-requests`: genera tres solicitudes **de prueba** exclusivamente para el evaluador autenticado. Solo existe funcionalmente con `REALTIME_TEST_REQUESTS_ENABLED=true` y `APP_ENV` diferente de `prod`; de otro modo responde `404`. Nunca crea clientes, reservas ni pagos.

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

La disponibilidad vence tras `REALTIME_LEASE_SECONDS` (75 segundos por defecto) sin actividad. El modo de búsqueda no depende de la pestaña visible. Las tarjetas dentro de la app no son notificaciones push del sistema: recibir con la app cerrada requeriría una integración de push separada.

El canal usa PostgreSQL `LISTEN/NOTIFY` para despertar a los sockets cuando cambian ofertas, checkouts o solicitudes de prueba. Los triggers de la migración `0009_evaluator_realtime` cubren también cambios hechos por workers u otros procesos. Las notificaciones solo contienen una señal, nunca información del cliente. Se reconcilia además cada `REALTIME_SNAPSHOT_SECONDS` (10 segundos) para vencimientos, revocaciones o cortes del listener. Cada snapshot abre una transacción corta y no retiene conexiones de la piscina entre eventos.

`LISTEN` utiliza una conexión de sesión; para Neon se evita el host `-pooler` únicamente en esa conexión. La base debe ser accesible desde el servidor. No usar una piscina de transacciones para el listener persistente.

### Ofertas reales y rutas

La bandeja incorpora ofertas automáticas `now` a domicilio del proveedor independiente del evaluador. Reutiliza el checkout existente y su autorización de pago, bloqueo de fila, calendario y exclusión de doble ganador. Las solicitudes de prueba están aisladas de ese circuito financiero.

Antes de asignar, el servidor obtiene alternativas de conducción de Mapbox Directions (o Google Routes si no hay token de Mapbox), selecciona la de menor distancia y desempata por duración. Devuelve distancia, duración y geometría GeoJSON en orden `[longitud, latitud]`. Es la ruta más corta **entre las alternativas disponibles del proveedor**, no una garantía de mínimo absoluto de toda la red vial. Si el proveedor falla, no se inventa una línea recta ni se acepta la solicitud.

La llamada externa se realiza sin bloquear filas ni retener una conexión de base de datos. Después se revalidan sesión, permisos, posición, búsqueda y vencimiento antes de confirmar. Un desplazamiento superior a 100 metros durante el cálculo devuelve `409 ROUTE_ORIGIN_CHANGED` para recalcular. La ubicación del cliente es aproximada antes de aceptar y exacta en la asignación autorizada.

Configurar `MAPBOX_ACCESS_TOKEN` o `MAPS_API_KEY` en el servidor. Nunca registrar tokens ni URLs con credenciales del proveedor.

## Cliente: contratos reservados, sin implementación

Estas rutas están en OpenAPI, comprueban autenticación y rol de cliente, y responden `501 CUSTOMER_REALTIME_NOT_IMPLEMENTED` sin escribir datos:

- `POST /api/v1/customer/searches`: `{checkout_id, position: {latitude, longitude}, vehicle_description}`.
- `GET /api/v1/customer/searches/{search_id}`.
- `POST /api/v1/customer/searches/{search_id}/cancel`.
- `POST /api/v1/customer/realtime-ticket`.

El equipo de cliente debe conectar estos contratos al checkout cotizado y autorizado existente; el cliente nunca proporciona el precio ni el ingreso del evaluador. Las APIs de cliente anteriores no se reemplazaron por stubs.

## Arranque y validación

Aplicar `alembic upgrade head` antes de iniciar la API. Uvicorn requiere soporte WebSocket (dependencia `websockets` incluida). En un proxy inverso habilitar el upgrade WebSocket y conservar HTTPS/WSS.

Las pruebas de integración utilizan PostgreSQL aislado mediante `TEST_DATABASE_URL`: permisos, tickets no reutilizables, entrega WebSocket, vencimiento, revocación, aislamiento de solicitudes de prueba, aceptación idempotente y carreras entre aceptaciones. Las pruebas unitarias validan alternativas de ruta y rechazan métricas o geometrías inválidas.

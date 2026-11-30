# Solicitudes programadas a evaluadores independientes

El cliente indica el mercado, el servicio, la categoría del vehículo, el horario y la modalidad. El backend busca evaluadores independientes aprobados y envía invitaciones a los que pueden prestar ese servicio. El cliente compara las propuestas vigentes y elige una para confirmar la reserva.

Este flujo admite inspecciones a domicilio y en local. Las alternativas de modalidad, zonas cercanas y búsqueda inmediata se gestionarán en otra etapa.

## Criterios y propuestas

- **A domicilio.** El cliente envía el punto de destino con coordenadas. El backend verifica la cobertura y la agenda. Antes de presentar una propuesta, calcula la distancia por carretera y devuelve al evaluador el desglose que enviaría.
- **En local.** El backend encuentra un local de ese proveedor que ofrece el servicio, está abierto y tiene cupo. La propuesta incluye el nombre, dirección y coordenadas públicas del local. El recargo de desplazamiento es cero.
- **Precio.** El evaluador ve una cotización provisional calculada por el servidor. Al enviarla, referencia su ID. La solicitud conserva exactamente ese precio, duración, modalidad y, cuando corresponde, la dirección pública del local. El evaluador nunca envía un importe en la petición.
- **Privacidad.** La invitación muestra el mercado, el tipo de inspección, la categoría del vehículo, el horario y la modalidad. El domicilio preciso queda disponible para el evaluador seleccionado mientras su reserva esté activa. Los gestores de empresas reciben sus solicitudes por el flujo empresarial.

## Ventana y cupos

Cada solicitud recoge propuestas hasta la hora de inicio o por un máximo de 45 minutos por defecto. Las invitaciones duran hasta 10 minutos y las propuestas hasta 15 minutos, sujetas al vencimiento de la cotización provisional y de la solicitud.

Se envían invitaciones en rondas. Hay un máximo de cinco cupos entre invitaciones pendientes y propuestas activas. Un mismo evaluador solo recibe una invitación por solicitud. Si el evaluador rechaza la invitación o vence el plazo de una propuesta, se libera el cupo. El cliente también puede descartar una propuesta y deja libre ese lugar para otro evaluador. Las propuestas descartadas o vencidas se conservan en el historial.

La selección vuelve a verificar la habilitación del proveedor, el horario, la ubicación y el cupo del local según corresponda. El importe se toma de la cotización ya aceptada. Si el horario dejó de estar disponible, la propuesta queda como `unavailable` y su cupo se libera. El cliente puede elegir otra propuesta vigente. La reserva elegida se confirma y bloquea la agenda en la misma transacción; las demás propuestas se cierran. El flujo de esta etapa confirma el horario y los pagos se integran por separado.

## API

Todas las rutas llevan el prefijo `/api/v1` y requieren `app-key` y Bearer vigente.

| Ruta | Operación |
| --- | --- |
| `POST /independent-requests` | Recibe `market_id`, `service_type_id`, `vehicle_class_id`, `starts_at` con offset y `modality` (`home` o `center`). Para `home` exige `destination.latitude` y `destination.longitude`. Requiere el encabezado `Idempotency-Key`. |
| `GET /independent-requests`, `GET /independent-requests/{id}` | El cliente consulta sus solicitudes. El listado admite `before` y `limit`. |
| `POST /independent-requests/{id}/cancel` | El cliente cancela con un `reason` opcional. Si ya eligió una propuesta y la inspección sigue pendiente de iniciar, se libera la agenda. |
| `GET /me/dispatch-invitations` | El evaluador consulta sus invitaciones vigentes. Admite `after` y `limit`. |
| `POST /dispatch-invitations/{id}/preview` | El evaluador invitado consulta el desglose del precio y obtiene el `id` de la cotización provisional. |
| `POST /dispatch-invitations/{id}/proposals` | Envía la propuesta con `quote_id`. Repetir el mismo envío devuelve la propuesta existente. |
| `POST /dispatch-invitations/{id}/decline` | El evaluador rechaza una invitación sin enviar propuesta. |
| `GET /independent-requests/{id}/proposals` | El cliente compara las propuestas activas. Con `include_history=true` también ve las terminales. |
| `POST /independent-requests/{id}/proposals/{proposal_id}/discard` | El cliente descarta la propuesta y libera el cupo. |
| `POST /independent-requests/{id}/proposals/{proposal_id}/select` | Confirma una propuesta vigente y devuelve la reserva. |
| `GET /bookings/{id}`, `GET /me/assigned-bookings` | Consulta de la reserva con permisos según el actor y su relación con ella. |

Reutilizar la clave de idempotencia con los mismos datos devuelve la solicitud existente. Reutilizarla con otros datos devuelve `409`. La fase de confirmación admite reintentar la selección ganadora y devuelve la misma reserva.

## Operación y pruebas

La migración `0005_independent_dispatch` añade solicitudes, invitaciones y propuestas independientes y conserva las solicitudes de empresas. PostgreSQL serializa los cambios sobre la solicitud y aplica un índice único para cada uno de los cinco cupos activos. La agenda conserva su restricción global de solapamiento.

Docker Compose incluye el proceso `dispatch-worker` que avanza el vencimiento y la reposición de invitaciones en segundo plano. Si ejecutas la API fuera de Compose, ejecuta también:

```bash
python -m app.workers.dispatch_tasks
```

Las invitaciones se consultan desde la API. El proceso funciona con PostgreSQL y puede repetirse en varias instancias, que adquieren solicitudes distintas con `SKIP LOCKED`. Los tiempos se ajustan con `DISPATCH_WINDOW_MINUTES`, `INVITATION_TTL_MINUTES` y `PROPOSAL_TTL_MINUTES`. Para domicilio, configura `MAPS_API_KEY` en el entorno privado.

Las pruebas de integración usan datos sintéticos y PostgreSQL temporal. Cubren alcance por actor, precio, privacidad, idempotencia, vencimiento, reposición, concurrencia y bloqueo de agenda.

```bash
TEST_DATABASE_URL='postgresql://localhost/inspeccion_independent_test' \
  python -m pytest tests/integration/test_independent_dispatch.py
```

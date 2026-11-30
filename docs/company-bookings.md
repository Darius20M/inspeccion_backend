# Reservas programadas con empresa

El cliente envía una solicitud a partir de una cotización de una empresa. La empresa asigna un evaluador aprobado y el backend confirma la reserva en una transacción. El flujo admite inspecciones a domicilio o en un local de la empresa.

## Flujo

1. El cliente obtiene una cotización en `POST /quotes` y envía su `quote_id` a `POST /inspection-requests` antes de que venza.
2. La solicitud queda en `awaiting_assignment`. El cliente puede consultar su estado. El propietario o administrador de la empresa ve la solicitud en su bandeja y consulta los evaluadores elegibles.
3. La empresa envía un `evaluator_id` a la ruta de asignación. El backend vuelve a comprobar el estado del proveedor y el servicio, la membresía activa del evaluador, su verificación y su agenda. Para un local, comprueba que siga ofreciendo el servicio, su horario, su cupo y la dirección exacta cotizada. A domicilio valida que el proveedor conserve cobertura para la distancia cotizada.
4. Se confirma una sola reserva y se registra el bloqueo de agenda. El cliente ve el evaluador asignado. La empresa y el evaluador autorizado pueden consultar la información que necesitan para ejecutar la reserva.
5. Antes de la hora acordada, el cliente o la empresa pueden cancelar. La cancelación registra quién actuó, cuándo y el motivo si se suministra. Si había una reserva, libera el horario y el cupo en la misma transacción.

El precio, los impuestos, la modalidad y el local o destino provienen de la cotización. Los cambios posteriores de tarifa no alteran esos importes. Si cambia la dirección del local antes de la asignación, se requiere una nueva cotización para que el cliente confirme el nuevo lugar.

El plazo para enviar la solicitud es el vencimiento de la cotización. Una vez enviada, la empresa puede asignarla hasta la hora prevista de inicio, aunque la cotización ya haya vencido. Una solicitud que llega al inicio sin asignación se muestra como `expired`. La asignación y la cancelación cierran al comenzar la inspección. El flujo actual confirma el horario al asignar y no efectúa cobros.

## API

Todas las rutas llevan el prefijo `/api/v1` y requieren `app-key` y Bearer vigente.

| Ruta | Operación |
| --- | --- |
| `POST /inspection-requests` | El cliente envía únicamente `quote_id`. Devuelve `201` al crear la solicitud y `200` al repetir la misma cotización. |
| `GET /inspection-requests` y `GET /inspection-requests/{id}` | El cliente consulta sus solicitudes, incluidas las pendientes, vencidas y canceladas. |
| `POST /inspection-requests/{id}/cancel` | El cliente cancela su solicitud. Acepta un cuerpo opcional con `reason`. |
| `GET /companies/{company_id}/inspection-requests` y `GET /companies/{company_id}/inspection-requests/{id}` | El propietario o administrador consulta la bandeja de su empresa. |
| `GET /companies/{company_id}/inspection-requests/{id}/eligible-evaluators` | Obtiene los evaluadores de esa empresa que pueden cubrir el intervalo. Una ocupación posterior se comprueba al asignar. |
| `POST /companies/{company_id}/inspection-requests/{id}/assign` | Recibe `evaluator_id`. Devuelve `201` al confirmar o `200` al repetir la misma asignación vigente. Una asignación diferente en una solicitud ya confirmada devuelve `409`. |
| `POST /companies/{company_id}/inspection-requests/{id}/cancel` | El propietario o administrador cancela con un `reason` opcional. |
| `GET /bookings` | El cliente consulta sus reservas confirmadas y canceladas. |
| `GET /bookings/{id}` | Consulta para el cliente titular, un gestor de la empresa o el evaluador autorizado mientras mantiene la asignación activa. |
| `POST /bookings/{id}/cancel` | El cliente cancela su reserva. Acepta un `reason` opcional. |
| `GET /me/assigned-bookings` | El evaluador consulta sus asignaciones vigentes. |

Los listados ordenan por solicitud más reciente y admiten `before` y `limit`. Usa el ID del último elemento del listado correspondiente como cursor. Una cuenta ajena recibe `404` al intentar consultar o cancelar una solicitud o reserva. Una cotización vencida, un evaluador ocupado, un local lleno o una transición inválida devuelven `409` con un código específico.

## Consistencia y pruebas

La base admite una solicitud por cotización, una reserva por solicitud y un bloqueo por reserva. La asignación bloquea la solicitud y, para un local, serializa la comprobación de capacidad. También bloquea el perfil profesional al revalidar su horario. PostgreSQL protege la agenda global con una restricción de exclusión entre intervalos. Una operación fallida revierte toda la asignación. Los eventos de creación, confirmación y cancelación quedan en la auditoría.

Aplica la migración `0004_company_bookings` con `alembic upgrade head`. Las pruebas usan PostgreSQL temporal, datos sintéticos y transporte de mapas simulado. Cubren propiedad de cotización y reserva, permisos de empresa, idempotencia, vencimiento, concurrencia, cupo y liberación de agenda.

```bash
TEST_DATABASE_URL='postgresql://localhost/inspeccion_bookings_test' \
  python -m pytest tests/integration/test_company_bookings.py
```

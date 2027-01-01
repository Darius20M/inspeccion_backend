# Contratación, asignación y pagos simulados

CHEQUEAO ofrece asignación automática y selección directa. Cada modalidad admite una cita inmediata o programada, a domicilio o en un local. Los importes de la API se expresan en unidades menores de la moneda del mercado. Las fechas programadas requieren zona horaria u offset.

## Habilitar un entorno de prueba

Aplica `alembic upgrade head` en la base de pruebas. Activa `PAYMENT_SIMULATION_ENABLED=true` con `APP_ENV=dev` o `qa`, y ejecuta `python -m app.workers.dispatch_tasks` o el servicio `dispatch-worker` en Docker Compose. Con Compose, exporta la opción en `.env` y recrea los contenedores. Configura `MAPS_API_KEY` o `MAPBOX_ACCESS_TOKEN` para calcular recorridos a domicilio. La selección en local usa la distancia geográfica al local.

Las rutas usan el prefijo `/api/v1`, una clave de aplicación y un token de acceso. Las operaciones administrativas requieren sesión web con TOTP y rol de plataforma. El simulador recibe `sim_approved` (Visa), `sim_mastercard` (Mastercard) o `sim_declined`. Producción bloquea la autorización simulada incluso si la opción de entorno está activa.

El worker conserva las rondas inmediatas aunque el cliente cierre la app. Al volver, `/customer/active-state` devuelve la solicitud activa o la cita asignada. Si el proveedor cancela una asignación inmediata antes de iniciar la inspección, el despacho vuelve a ofrecerla a otros candidatos cubiertos por la cotización y conserva la autorización original. Si se agota el plazo o se terminan los candidatos, el despacho libera la autorización. El cliente puede elegir otro horario y revisar una cotización nueva.

## Publicar reglas

`PUT /admin/checkout-policies/{market_id}/{service_id}/{vehicle_id}/{modality}` publica una versión para esa combinación. `GET` en la misma ruta devuelve la versión vigente. Cada publicación mantiene las reglas anteriores y las cotizaciones emitidas conservan su versión. Este es un ejemplo de configuración para el piloto.

```json
{
  "base_minor": 200000,
  "variation_bps": 2000,
  "commission_bps": 1500,
  "service_minor": 12000,
  "extras": {"scan": 3000},
  "included_meters": 2000,
  "per_km_minor": 7000,
  "automatic_billable_meters": 4000,
  "tax_bps": 0,
  "processing_bps": 300,
  "processing_fixed_minor": 50,
  "cancellation_window_minutes": 30,
  "cancellation_fee_bps": 1000,
  "duration_minutes": 60,
  "now_lead_minutes": 10,
  "search_minutes": 20,
  "round_seconds": 20,
  "round_size": 2,
  "radii_km": [10, 20, 40],
  "required_capabilities": [],
  "required_technician_capabilities": [],
  "weights": {
    "proximity": 3500,
    "reputation": 2000,
    "fulfillment": 1500,
    "availability": 1000,
    "experience": 1000,
    "fairness": 1000
  }
}
```

Los pesos y porcentajes se expresan en puntos básicos. La banda del marketplace se aplica a la tarifa de evaluación publicada por el proveedor. Las nuevas tarifas activas fuera de banda se rechazan y las tarifas existentes fuera de la banda vigente se ocultan de las opciones de compra. El perfil administrativo de despacho, en `PUT /admin/providers/{provider_id}/dispatch-profile`, mantiene solo `capabilities`. `reputation_bps`, `fulfillment_bps` y `experience_bps` se calculan en `services/reputation.py` con las estrellas de los clientes (mínimo 5), las últimas 30 citas aceptadas que el proveedor no canceló (mínimo 10) y las inspecciones terminadas (de 50 % a 100 % al llegar a 100). Sin historial suficiente, la señal tiene valor neutral en el ranking. Las capacidades técnicas personales se verifican en el perfil del técnico mediante `PUT /admin/evaluators/{evaluator_id}/checkout-capabilities`. Las capacidades requeridas pueden quedar vacías para un servicio que no exige certificación adicional.

Para habilitar **En centro**, publica una política `center` por mercado, servicio y categoría de vehículo. El proveedor también debe publicar su tarifa para esa combinación y tener un local activo que ofrezca el servicio, con personal y horario disponibles. Una tarifa para sedán cubre esa categoría. Para admitir SUV, configura también `suv`. La cotización inmediata y la programada toman la tarifa del proveedor.

## Tarifas piloto del mercado nacional

El entorno de pruebas de CHEQUEAO usa un mercado activo `DO/republica-dominicana` en DOP y asistencia según la ubicación de cada solicitud. Las 18 políticas de Inspección precompra cubren nueve categorías y las modalidades a domicilio y en local. Cada precio base aplica a ambas modalidades como referencia. En local, la cotización usa la tarifa publicada por el proveedor dentro de la banda permitida.

| Categoría | Base piloto en RD$ |
| --- | ---: |
| Hatchback | 2,300 |
| Sedán | 2,500 |
| Familiar | 2,700 |
| Deportivo | 3,500 |
| Miniván | 3,500 |
| Utilitario | 4,000 |
| Pickup | 4,500 |
| Furgoneta | 4,500 |
| SUV | 5,000 |

- Cargo de servicio de RD$120, comisión del 15% sobre la evaluación y banda del ±20% para las tarifas publicadas por proveedores. El escaneo opcional cuesta RD$30.
- A domicilio se incluyen 2 km y se cobran RD$70 por kilómetro adicional. La asignación automática usa una referencia de 4 km para fijar el total antes de confirmar. En contratación directa se usa la ruta efectiva. En local el desplazamiento cuesta RD$0.
- El procesamiento simulado aplica 3% más RD$0.50, absorbidos por la plataforma. El piloto tiene impuestos y penalidad de cancelación en cero. La evaluación dura 60 minutos.
- Las rondas de búsqueda usan 10, 20 y 40 km. Con `enforce_home_coverage: true`, los candidatos a domicilio necesitan base operativa, cobertura vial y horario. Los independientes que reciben ofertas inmediatas también deben estar en línea y dentro de su radio de búsqueda desde su posición actual.
- Las políticas se almacenan por mercado, servicio, vehículo y modalidad. La carga inicial de desarrollo queda registrada como publicación del sistema. Un administrador publica versiones posteriores por la API administrativa. Las tarifas del piloto se aplican a preautorizaciones simuladas.

## Estimación y métodos de pago

`POST /checkout-base-estimate` recibe los criterios de búsqueda y devuelve la tarifa base del mercado en unidades menores. Para la precompra SUV a domicilio en Santo Domingo, `SANTO_DOMINGO_HOME_SUV_BASE_MINOR=500000` permite mostrar RD$5,000 antes de publicar la política de contratación. Una política publicada tiene prioridad. El total reservable requiere una cotización vigente con disponibilidad.

`GET /me/payment-methods` devuelve los métodos que ofrece el adaptador instalado. En desarrollo y QA, con `PAYMENT_SIMULATION_ENABLED=true`, los clientes pueden seleccionar Visa 4242 o Mastercard 4444. La API preautoriza el importe de prueba al confirmar la reserva y lo registra al entregar la evaluación. Para aceptar tarjetas reales se necesita una pasarela de pago.

## Historial del cliente

`GET /me/activity-checkouts?updated_at_desc=true` ordena las evaluaciones por su última actividad y pagina con `before`. La fecha incluye los cambios de la reserva, la entrega del informe, la calificación y los movimientos de pago. `/bookings`, `/inspection-requests` y `/me/scheduled-requests` aceptan la misma opción de orden. Las consultas devuelven `updated_at` para combinar las fuentes en el historial.

El resumen de checkout incluye la categoría del vehículo y, cuando hay un pago registrado, su estado, moneda e importes autorizado y capturado. La respuesta queda limitada a la cuenta que hizo la reserva. El historial usa el importe capturado para los cobros y reembolsos simulados, incluida una posible penalidad de cancelación.

`GET /me/activity-checkouts/{id}/payment` devuelve la referencia, el estado, los importes y los movimientos del pago simulado al cliente que hizo la solicitud. La migración `0034_payment_card_display` permite guardar la marca y los últimos cuatro dígitos de la tarjeta de prueba en nuevas autorizaciones. El método se muestra como «Tarjeta de prueba» si el registro anterior carece de esos datos.

`GET /me/activity-checkouts/{id}/payment/receipt` devuelve un comprobante PDF de prueba tras un cobro o un cargo de cancelación. El comprobante incluye el reembolso cuando consta en el registro. Para pagos autorizados o liberados sin cobro, el endpoint devuelve `409 PAYMENT_RECEIPT_UNAVAILABLE`.

## Cotizar y confirmar

Una solicitud automática puede cotizarse y preautorizarse aunque aún no haya candidatos. A domicilio usa el total de la política vigente y en local muestra un máximo calculado con la banda publicada. El trabajador vuelve a buscar dentro del plazo de la solicitud y solo envía ofertas que cumplen la cobertura, el horario y el importe autorizado. Si la búsqueda vence, libera la preautorización. Al seleccionar un proveedor específico, la app ofrece pasar a asignación automática cuando ese proveedor no está disponible.

### Directorio para reserva directa

- `GET /providers?market_id=…&kind=independent&q=…` lista proveedores publicados por mercado. `q` busca coincidencias parciales por nombre sin distinguir mayúsculas. `kind` acepta `independent` o `company`. Usa `after` y `limit` para paginar.
- `GET /provider-directory` usa los mismos filtros y devuelve `items` y `next_cursor` para las fichas de Explorar. Incluye la miniatura de la foto pública cuando existe, la ciudad, las calificaciones y las modalidades y tarifa base derivadas de las tarifas publicadas. La disponibilidad para una cita se consulta por separado.
- `GET /providers/{id}/profile` muestra el perfil público y la calificación agregada del proveedor. `GET /providers/{id}/rates` y `GET /providers/{id}/centers` permiten consultar sus tarifas y centros publicados.
- La pestaña **Explorar** usa el checkout directo con `timing=scheduled` y conserva el `provider_id` elegido. Para reservar en centro envía el `center_id` de la sucursal seleccionada. La cotización valida el horario, la categoría del vehículo y la cobertura antes de confirmar.
- `POST /providers/{id}/checkout-slots` consulta una fecha `day` (`YYYY-MM-DD`) en la zona horaria del mercado. Recibe el servicio, la categoría, la modalidad, la ubicación y, para centro, la sucursal. Devuelve intervalos de inicio cada 30 minutos según el horario, la duración, los bloqueos y el cupo. La API vuelve a validar el horario al cotizar y antes de autorizar el pago de una reserva directa programada.
- En reservas a domicilio, `meeting_address` se guarda al confirmar en la reserva. Aplica las migraciones con `alembic upgrade head` antes de iniciar esta versión de la API.

| Acción | Ruta |
| --- | --- |
| Buscar y sugerir alternativas | `POST /checkout-search` |
| Comparar independientes o empresas | `POST /checkout-options` |
| Obtener el precio definitivo | `POST /checkout-quotes` |
| Cotizar a partir de una propuesta activa | `POST /independent-requests/{request_id}/proposals/{proposal_id}/checkout-quote` |
| Confirmar el precio y simular la autorización | `POST /checkout-quotes/{id}/confirm` |
| Consultar el estado y obtener la reserva | `GET /checkouts/{id}` |
| Cancelar | `POST /checkouts/{id}/cancel` |

Usa `market_id`, `service_type_id`, `vehicle_class_id`, `modality` (`home` o `center`), `location` (latitud y longitud) y `timing` (`now` o `scheduled`). Para `scheduled` envía `starts_at`. En `now` el servidor calcula la primera hora de inicio tras el plazo operativo configurado y la comunica antes de confirmar. A domicilio, `location` es el destino. En local, es la referencia para buscar locales cercanos.

Una cita programada aparece en `GET /api/v1/me/scheduled-checkouts` al autorizar el pago. Las ofertas automáticas quedan disponibles desde la confirmación hasta el inicio reservado, aunque el evaluador tenga pausada la búsqueda inmediata. El evaluador consulta sus ofertas en `GET /api/v1/evaluator/scheduled-checkout-offers` y acepta mediante la ruta existente de ofertas. La asignación bloquea el horario de la agenda. Si el plazo vence sin asignación, el worker libera la retención.

Para buscar un local, cotiza con `modality=center`, `channel=automatic` y la ubicación de referencia. La cotización inicial omite los locales. La búsqueda se abre al autorizar el pago y puede ofrecerse a empresas con personal disponible y a independientes con local propio. Cada oferta conserva la tarifa y duración publicadas por el proveedor para el servicio y categoría. Si los totales difieren, la cotización marca `price_is_maximum` y autoriza el mayor candidato elegible. La aceptación del proveedor confirma la cita y muestra al cliente el local, su tarifa y la ruta. El servidor valida el importe contra la autorización antes de asignar. Al entregar la evaluación, el cobro usa la tarifa asignada y libera cualquier diferencia de la retención. El cliente puede calcular la ruta hacia el centro incluso antes del día de una cita futura.

Durante una solicitud inmediata, `GET /api/v1/checkouts/{id}/availability` devuelve los centros que conservan disponibilidad o las zonas redondeadas de evaluadores a domicilio. Solo el cliente titular puede consultar el radar de su solicitud.

Para cotizar, añade `channel` (`automatic` o `direct`) y los códigos opcionales de `extras`. El canal directo requiere `provider_id`. En ambas modalidades de contratación se puede elegir un `center_id` cuando la inspección es en local. Si se reserva una empresa directamente, su gestor recibe la solicitud y asigna un técnico autorizado usando el flujo de [reservas empresariales](company-bookings.md). Los clientes que buscan propuestas todavía pueden comparar hasta cinco propuestas vigentes y pasar la ganadora al checkout. Cuando existe una política administrativa, las rutas antiguas de confirmación devuelven `USE_MANAGED_CHECKOUT` para exigir la autorización.

El cliente paga evaluación, desplazamiento, cargo de servicio, extras elegidos e impuestos aplicables. La comisión se calcula sobre la evaluación y se resta del neto del proveedor. El proveedor recibe el desplazamiento y los extras. La plataforma absorbe el procesamiento simulado. La tarifa automática a domicilio usa la distancia facturable de la política, común a todos los candidatos. La selección directa usa el recorrido del proveedor. En local el desplazamiento facturado es cero. El importe confirmado queda fijo durante asignación y reasignación. Un cambio de importe exige una nueva cotización y una nueva confirmación del cliente.

## Búsqueda y alternativas

`POST /checkout-search` recibe los mismos criterios de `POST /checkout-options` más `channel` (`automatic` o `direct`). En selección directa, usa `company_only: true` para buscar exclusivamente empresas en todas las etapas. Devuelve la primera etapa con resultados y hasta cinco opciones.

| `stage` | Resultado |
| --- | --- |
| `exact` | Coincide la modalidad y el horario dentro del primer radio de la política. |
| `nearby_center` | Para una solicitud a domicilio, muestra locales cercanos con el mismo servicio y categoría. |
| `wider_radius` | Conserva la modalidad y considera los radios siguientes del mismo mercado. A domicilio, el proveedor debe cubrir la dirección del cliente por carretera. |
| `wider_center` | Para una solicitud a domicilio, muestra locales de los radios siguientes cuando las opciones anteriores no están disponibles. |
| `next_slot` | Muestra el primer intervalo encontrado en una cuadrícula de 30 minutos, hasta siete días después y dentro del horizonte de cotización. Prefiere la modalidad solicitada y puede sugerir un local para una búsqueda a domicilio. |
| `unavailable` | La búsqueda no encontró opciones en ese alcance. |

La respuesta incluye el horario, la distancia, el precio estimado y un objeto `quote_input` por opción. La app debe mostrar cualquier cambio de modalidad u horario y esperar a que el cliente elija. Después puede enviar el objeto a `POST /checkout-quotes`. La selección directa conserva el proveedor elegido. Cualquier opción en local conserva el establecimiento elegido. La asignación automática a domicilio devuelve una sola opción por etapa y el proveedor mostrado es un candidato. El despacho decide la asignación. Para `now`, el servidor vuelve a calcular la hora al cotizar.

La búsqueda conserva el mercado, el servicio y la categoría. Los horarios se comprueban contra la agenda de los evaluadores y, en local, también contra el horario y la capacidad del establecimiento. Consultar alternativas no crea una cotización, no bloquea agenda y no autoriza pagos. La cotización posterior vuelve a validar disponibilidad y precio. El precio mostrado en la búsqueda excluye extras opcionales, que pueden añadirse al cotizar.

## Asignación automática

La preautorización habilita las rondas de ofertas. La búsqueda verifica cuenta, disponibilidad, capacidad, cobertura, servicio, vehículo y capacidades. Ordena por radio y puntaje dentro del radio. La equidad considera asignaciones recientes de checkout, y la disponibilidad considera técnicos elegibles para el horario. El conjunto de candidatos se obtiene al cotizar. La reserva vuelve a verificar las condiciones y el calendario al aceptar.

En solicitudes inmediatas a domicilio, un proveedor independiente ocupa un cupo de oferta mientras mantiene una búsqueda activa dentro del radio. El worker revisa los cupos cada cinco segundos y da prioridad a los independientes conectados en cada ronda. Al vencer el plazo global sin asignación, libera la preautorización.

La bandeja `GET /me/checkout-offers` muestra las ofertas vigentes con distancia, duración, vehículo, zona aproximada y ganancia neta. Los gestores pueden consultar `GET /checkout-offers/{id}/eligible-evaluators` para elegir un técnico. El primer intento válido de `POST /checkout-offers/{id}/accept` reserva en la misma transacción. Las ofertas permiten `/decline` y el ganador puede usar `/withdraw` antes de la cita. La retirada del ganador vuelve a abrir la búsqueda para ese horario y conserva la autorización. Si se agotan los candidatos o vence el plazo, la retención se libera. Cambiar modalidad, fecha o ubicación requiere una nueva elección del cliente.

En checkout, la cita queda asignada al aceptar el evaluador o al asignar el técnico de empresa. `POST /checkouts/{id}/accept-evaluator` sigue disponible para asignaciones que quedaron pendientes con el flujo anterior. Una cancelación de búsqueda que envía `pending_only: true` devuelve la cita confirmada si el evaluador aceptó primero. Así el cliente puede revisar la cita antes de cancelarla.

## Ciclo del pago

La confirmación aprobada crea una sola retención simulada por cotización. La entrega de la inspección captura el pago y registra el asiento. El simulador conserva la retención de una reserva asignada hasta la entrega o cancelación, incluso en citas futuras. Para cancelaciones del cliente dentro de la ventana configurada, el sistema puede capturar el cargo previsto y liberar el remanente. La falta de asignación, el desistimiento del proveedor y la cancelación fuera de ventana liberan la retención tras agotarse cualquier reasignación aplicable.

- `GET /admin/simulated-payments/{checkout_id}` devuelve el desglose y los asientos.
- `POST /admin/simulated-payments/{checkout_id}/reconcile` compara `reference`, `currency` y `captured_minor` del resultado externo simulado con el saldo neto recibido.
- `POST /admin/simulated-payments/{checkout_id}/refund` registra un reembolso total. Si ya se simuló la liquidación, registra también su reverso.
- `GET /providers/{provider_id}/simulated-balance/{currency}` muestra el saldo pendiente al gestor autorizado.
- `POST /admin/providers/{provider_id}/simulated-settlements/{currency}` agrupa las capturas conciliadas pendientes de ese proveedor y moneda. Si el proveedor es una empresa, el saldo pertenece a la empresa.

La API entrega ofertas en la bandeja y encola un aviso push si hay dispositivos registrados y el canal está habilitado. El procesador real deberá definir vencimiento de autorizaciones, confirmación por webhooks y costos efectivos de liquidación.

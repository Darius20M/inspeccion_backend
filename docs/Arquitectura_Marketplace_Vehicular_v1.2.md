# Arquitectura del marketplace de evaluación vehicular

La implementación de contratación automática y directa, reglas administrativas y pagos simulados se describe en la [guía de contratación y pagos](checkout.md).

**Versión 1.2 · 28 de noviembre de 2026 · Especificación para el MVP**

Basada en la especificación funcional y técnica v1.1. La app móvil y el portal comparten una API central para contratar, ejecutar y pagar inspecciones vehiculares a domicilio o en centros autorizados. Este documento incorpora tarifas configuradas por los proveedores, un estimado zonal y un flujo de selección entre hasta cinco propuestas activas.

## 1. Modelo de negocio

| Canal | Quién fija la tarifa base | Quién selecciona al evaluador | Beneficiario de la liquidación |
| --- | --- | --- | --- |
| Marketplace independiente | El evaluador independiente | El cliente elige una propuesta | El evaluador independiente |
| Empresa seleccionada | La empresa | Un administrador autorizado de la empresa asigna a un miembro | La empresa |

Un evaluador puede operar como independiente y pertenecer a varias empresas. Tiene una agenda global y puede declarar disponibilidad por canal. El proveedor comercial, el profesional asignado y la cuenta que recibe la liquidación se modelan por separado. La empresa gestiona la remuneración interna de su equipo.

El diseño contempla servicios inmediatos y programados. El primer piloto propuesto usa una ciudad, un catálogo reducido e inspecciones programadas a domicilio o en local según las modalidades que publique cada proveedor. La atención inmediata y el despliegue en otros mercados se incorporan conforme se validen sus reglas operativas.

## 2. Identidad, permisos y verificación

- Una identidad personal puede tener los roles globales de cliente y evaluador. El perfil profesional se activa tras la verificación. Los administradores de plataforma operan desde el portal con MFA.
- Las empresas tienen membresías `OWNER`, `ADMIN` y `EVALUATOR`. Un propietario puede gestionar su organización y un administrador ejerce las facultades asignadas dentro de ella. Las invitaciones caducan, se vinculan al destinatario y se consumen una sola vez.
- El backend comprueba rol, ámbito, estado de verificación y relación con cada recurso. Un empresario puede consultar sus reservas y la disponibilidad necesaria para asignar, sin ver detalles ni tarifas independientes de su equipo o de otras empresas.
- El alta progresa por `draft`, `pending`, `approved`, `rejected` y `suspended`. Suspender una membresía afecta a esa organización. El cambio de espacio visual deja intactos los permisos efectivos y la disponibilidad del evaluador.

## 3. Tarifas y estimado zonal

### Tarifa base y desplazamiento

Cada proveedor configura su tarifa base por tipo de inspección, categoría de vehículo y modalidad, en la moneda del mercado. Puede definir tarifas distintas para sedanes, SUV o camionetas. La plataforma administra las categorías, la política de desplazamiento y las condiciones por mercado. Las tarifas y políticas tienen versión y vigencia.

Para el piloto se propone una regla de desplazamiento común por mercado. La política admite kilómetros incluidos, importe por kilómetro adicional y redondeo. Los importes concretos se deciden al configurar el piloto.

```text
distancia cobrable = máximo(0, distancia calculada − distancia incluida)
recargo = redondeo(distancia cobrable × tarifa por kilómetro)
total = tarifa base + recargo + impuestos o cargos aplicables
```

- Para servicios programados a domicilio, la distancia se calcula desde la base operativa registrada por el proveedor hasta el destino de la inspección. El motor de rutas aporta la distancia del trayecto. Si el cálculo falla, la propuesta queda pendiente de cálculo y el cliente recibe un total únicamente cuando el sistema pueda determinarlo.
- En centros autorizados, el recargo de desplazamiento del evaluador es cero. La disponibilidad considera el horario y la capacidad del centro, además de la agenda del evaluador.
- Para atención inmediata queda por definir el origen del cálculo. Si se usa la ubicación del evaluador, se exige consentimiento y vigencia de la muestra y se protege la ubicación de origen.
- Los importes se guardan en unidades monetarias menores. El evaluador ve el desglose antes de enviar la propuesta. En el MVP, ajusta sus tarifas en el catálogo y envía propuestas con precios calculados por el backend.
- Cada propuesta guarda una copia del total, el desglose, la moneda, la distancia, la versión de la tarifa y la versión de la política aplicada. Un cambio posterior en el catálogo afecta las propuestas futuras. Al seleccionar una propuesta, se toma esa copia como base de la reserva y del pago.

Ejemplo ilustrativo. Una inspección de sedán de RD$2,500 y un desplazamiento de RD$300 dan un total de RD$2,800. Una SUV con tarifa base de RD$3,200 y el mismo desplazamiento da un total de RD$3,500. El ejemplo supone que los otros cargos aplicables son cero.

### Estimado para el cliente

El cliente indica tipo de inspección, vehículo, ubicación y horario. El backend busca evaluadores elegibles por cobertura, modalidad, verificación, tarifa vigente y disponibilidad conocida. Calcula un total por evaluador con la misma política de precios que aplica a las propuestas y muestra un rango orientativo con los totales calculables.

Para el piloto se propone usar el mínimo y máximo cuando se alcance un mínimo configurable de evaluadores. Con datos insuficientes, la app muestra «Recibir propuestas» sin rango. El estimado lleva moneda, hora de cálculo y vigencia. Se recalcula cuando cambian los datos de la inspección. Cuando el cliente elige una empresa, se cotiza directamente con el catálogo de esa empresa.

## 4. Solicitudes y propuestas del marketplace

1. **Crear solicitud.** El cliente indica el servicio, vehículo, modalidad, destino y horario. El backend guarda la solicitud, establece un plazo general y genera invitaciones para evaluadores elegibles.
2. **Enviar una propuesta.** El evaluador ve el importe calculado y decide si ofrece el servicio. El backend comprueba que la invitación siga vigente, que el evaluador aún sea elegible y que haya un cupo. Guarda una propuesta con horario, precio y fecha de vencimiento.
3. **Comparar.** El cliente puede elegir desde que recibe la primera propuesta. Puede tener hasta cinco activas simultáneamente. La app muestra el proveedor, horario, reputación cuando esté disponible y el desglose del precio.
4. **Descartar o dejar vencer.** Cada descarte o vencimiento libera un cupo. Mientras la solicitud esté abierta, el sistema puede invitar a otro evaluador elegible. Un evaluador descartado queda fuera de la misma solicitud. El origen de la propuesta queda disponible para auditoría.
5. **Elegir.** El backend valida la propuesta, vuelve a comprobar la agenda y crea un bloqueo temporal. Las demás propuestas vigentes quedan disponibles como alternativas hasta que se confirme la reserva, pero se pausa la recepción de nuevas propuestas durante la selección.
6. **Confirmar o reabrir.** Si la validación de pago aplicable termina dentro del plazo del bloqueo, el backend confirma la reserva y cierra las propuestas restantes. Si el servicio no exige pago previo, la selección y la confirmación pueden resolverse en una transacción. Si el horario ya se ocupó, el backend marca la propuesta como no disponible, libera su cupo y devuelve un conflicto. Si vence el bloqueo, se libera la agenda y se reabre la solicitud cuando su plazo general lo permita. En caso contrario, la solicitud expira.

Una invitación habilita a presentar una propuesta. Una propuesta activa consume un cupo y su horario está sujeto a disponibilidad. El bloqueo de agenda empieza al seleccionar la propuesta. El máximo de cinco se aplica a propuestas activas y puede haber más en el historial de la solicitud.

### Concurrencia

- La creación, el descarte, el vencimiento y la selección de propuestas adquieren un bloqueo sobre la misma solicitud antes de cambiar su estado. Se comprueba la vigencia en la transacción, se depuran vencimientos y se cuenta el número activo antes de insertar.
- Se admite una propuesta por evaluador y solicitud en el MVP. Los reintentos de la misma operación usan una clave de idempotencia. Si varios evaluadores envían a la vez y queda un cupo, solo se admite una propuesta adicional.
- Selección, confirmación, cancelación y vencimiento bloquean la fila de la solicitud en el mismo orden que los demás recursos compartidos. La base de datos impide solapamientos activos de agenda y protege el límite de una selección vigente y una asignación activa por solicitud.
- La selección valida una propuesta activa y no vencida, registra el bloqueo de agenda y guarda el evento en la misma transacción. Un worker maneja las expiraciones y los reintentos. Los efectos externos se ejecutan después del commit.

## 5. Flujo de empresa seleccionada

1. El cliente elige una empresa y un servicio. La API calcula el precio con la tarifa y condiciones de esa empresa y conserva el desglose.
2. La empresa recibe la solicitud y un administrador asigna manualmente a un miembro autorizado. El backend comprueba membresía, verificación y disponibilidad y bloquea temporalmente el horario.
3. Se valida el pago según la política del mercado y se confirma la reserva. El cliente ve la marca y el profesional asignado.
4. Una sustitución antes del inicio vuelve a validar agenda y permisos. Cambia la asignación, conserva el proveedor comercial y el precio acordado y notifica al cliente. Una inspección en curso requiere intervención autorizada.

Las cinco propuestas se aplican al marketplace independiente. La empresa elige al miembro de su equipo en su propio flujo.

## 6. Estados, agenda y pagos pendientes

| Registro | Estados iniciales |
| --- | --- |
| Solicitud | `collecting`, `awaiting_company`, `awaiting_payment`, `confirmed`, `cancelled`, `expired` |
| Propuesta | `active`, `discarded`, `expired`, `selected`, `accepted`, `unavailable`, `closed` |
| Bloque de agenda | `held`, `confirmed`, `in_progress`, `released`, `expired`, `completed` |
| Reserva | `confirmed`, `in_progress`, `completed`, `cancelled` |
| Pago | `pending`, `authorized`, `captured`, `failed`, `partially_refunded`, `refunded`, `disputed` |
| Liquidación | `pending`, `processing`, `paid`, `failed`, `reversed` |

La solicitud concentra la conversación comercial previa a la confirmación. Al confirmar se crea una reserva vinculada de forma única a la solicitud, se cambia el bloqueo a `confirmed`, se marca la propuesta elegida como `accepted` cuando corresponda y se cierran las demás. Un intento de pago referencia la solicitud antes de que exista la reserva.

| Operación | Validación y efecto |
| --- | --- |
| Enviar propuesta | Solicitud en `collecting`; invitación vigente y cupo disponible. Crea propuesta activa. |
| Descartar | Cliente titular; propuesta activa y solicitud en `collecting`. Libera cupo. |
| Elegir propuesta | Cliente titular; solicitud abierta, propuesta vigente y agenda disponible. Marca propuesta como seleccionada y crea bloqueo. |
| Asignar en empresa | Administrador autorizado; solicitud en `awaiting_company` y miembro elegible. Crea bloqueo. |
| Confirmar reserva | Selección o asignación vigente, bloqueo activo y condición de pago satisfecha. Crea reserva y asignación. |
| Fallar o vencer el intento | Libera el bloqueo al agotar el plazo o ante fallo definitivo. Permite reabrir la solicitud según su plazo y reactivar la propuesta seleccionada si sigue vigente y resulta elegible. |
| Cancelar | Actor autorizado y estado que admite cancelación. Cierra el flujo, libera agenda y aplica la política de reverso o reembolso. |
| Iniciar y completar | Evaluador asignado o actor autorizado; valida estado previo. Completar exige los datos y evidencias de la inspección requeridos. |

Se distingue el plazo general de la solicitud, el vencimiento de cada propuesta y el plazo de pago. Una selección iniciada a tiempo conserva su bloqueo hasta el plazo de pago. Si ese bloqueo vence después de que terminó el plazo general, la solicitud expira. Un webhook tardío no recupera un horario liberado. El backend identifica el intento afectado y aplica anulación o reembolso según el estado y las capacidades del procesador.

La agenda conserva horarios recurrentes, excepciones, ausencias y bloques ocupados. Usa UTC para los instantes, zona IANA para la hora local e intervalos `tstzrange` semiabiertos. El intervalo bloqueado incluye los márgenes de desplazamiento aplicables. Una restricción de exclusión GiST con `btree_gist` impide intervalos superpuestos para el mismo evaluador en estados `held`, `confirmed` e `in_progress`. Los bloqueos vencidos pasan a estado terminal por una operación transaccional. Si un bloqueo vencido de otra solicitud todavía ocupa un horario, se resuelve su expiración en una transacción independiente antes de reintentar la selección.

## 7. Arquitectura y stack

| Capa | Tecnología y responsabilidad |
| --- | --- |
| Backend | FastAPI, Uvicorn, Pydantic, SQLAlchemy y Alembic. REST para comandos y consultas duraderas. |
| Persistencia | PostgreSQL con PostGIS para cobertura y búsqueda. PostgreSQL conserva las decisiones de agenda, precios y saldos. |
| Tareas | Celery y Redis para procesamiento en segundo plano, vencimientos, informes, avisos y conciliación. |
| Eventos | Outbox transaccional, Redis Pub/Sub para difundir a instancias ASGI, WebSocket para sesiones activas y push para segundo plano. |
| Archivos | S3 o Cloudflare R2 privado, con URLs firmadas. Los informes PDF se generan en un worker. |
| Clientes | React Native con Expo y TypeScript en móvil, Next.js con TypeScript en el portal. Cliente de API generado a partir de OpenAPI. |
| Operación | Docker y CI, entornos separados de desarrollo, staging y producción. Logs estructurados, Sentry y OpenTelemetry. |

El backend es un monolito modular. Cada operación usa un servicio de aplicación y una transacción por caso de uso. Los módulos principales son identidad, empresas, catálogo, tarifas, elegibilidad, agenda, solicitudes, propuestas, reservas, inspecciones, pagos, contabilidad, liquidaciones, notificaciones, auditoría y mercados. Los consumidores de eventos son idempotentes.

## 8. Modelo de datos

| Entidad | Datos y restricciones principales |
| --- | --- |
| `users`, `user_roles`, `evaluator_profiles` | Identidad, roles globales, verificación y cualificaciones. Un perfil de evaluador por usuario. |
| `companies`, `company_memberships` | Organización, país, verificación, rol y estado. Una membresía por usuario y empresa. |
| `providers` | Tipo de proveedor y referencia exclusiva a perfil independiente o empresa. |
| `service_types`, `vehicle_classes`, `provider_rates` | Catálogo, categoría, modalidad, proveedor, precio base, moneda, vigencia y versión. |
| `markets`, `travel_policies` | País, ciudad, moneda y zona horaria, política de distancia, plazos e impuestos aplicables. |
| `vehicles`, `centers`, `coverage_zones` | Vehículo del cliente, centros y capacidad, cobertura y base operativa. |
| `inspection_requests` | Cliente, vehículo, servicio, canal, mercado, ubicación, horario solicitado, empresa si aplica, estado y vencimiento. |
| `dispatch_invitations` | Solicitud y evaluador elegible, estado y vigencia. Unicidad por solicitud y evaluador. |
| `proposals` | Solicitud, proveedor, evaluador, horario, desglose inmutable, vigencia y estado. Unicidad por solicitud y evaluador. |
| `request_selections` | Intento de selección o asignación provisional, evaluador, propuesta si aplica, bloqueo y plazo de confirmación. Una selección activa por solicitud. |
| `availability`, `calendar_blocks` | Disponibilidad por canal y bloques globales vinculados a la selección o reserva. |
| `bookings`, `assignments` | Reserva confirmada, solicitud única, proveedor, precio acordado y estado. Asignación vigente e historial de sustituciones. |
| `inspections`, `inspection_answers`, `evidence`, `reports` | Plantilla, respuestas, archivo privado, checksum, tamaño, MIME y versión del informe. |
| `payment_attempts`, `processor_events`, `refunds`, `disputes` | Importe, moneda, referencia externa, solicitud, selección e historial financiero. Eventos externos deduplicados. |
| `ledger_accounts`, `ledger_entries`, `payout_accounts`, `payouts` | Cuentas por moneda, asientos equilibrados e inmutables, destinatario y estado de liquidación. |
| `reviews`, `audit_logs`, `domain_events`, `outbox` | Reputación, trazabilidad de acciones y publicación de eventos. |

Usar claves foráneas, restricciones `CHECK`, índices GiST para geografía y agenda, e índices B-tree según las consultas de estado, vigencia, proveedor y cliente. Las versiones de precio referenciadas quedan disponibles para auditoría. El precio, las condiciones y el beneficiario comercial quedan congelados al confirmar.

## 9. Contrato REST

Prefijo `/api/v1`. JSON, OpenAPI, paginación por cursor, autenticación y errores con `code`, `message` y `request_id`. Las rutas son propuestas para el contrato inicial.

| Método y ruta | Finalidad |
| --- | --- |
| `POST /auth/register`, `POST /auth/login`, `POST /auth/refresh` | Registro e inicio o renovación de sesión. |
| `GET /me`, `POST /me/evaluator-application` | Identidad, perfiles y solicitud profesional. |
| `POST /companies`, `GET /companies/{id}`, `POST /companies/{id}/invitations`, `PATCH /companies/{id}/members/{uid}` | Alta, consulta y administración de empresa. |
| `GET /providers`, `GET /service-types`, `GET /vehicle-classes` | Catálogo y búsqueda. |
| `GET /providers/{id}/rates`, `PUT /providers/{id}/rates/{rate_id}` | Consulta y modificación de tarifas con autorización por proveedor. |
| `PUT /me/availability`, `GET /me/calendar` | Disponibilidad y agenda. |
| `POST /price-estimates`, `POST /quotes` | Estimado zonal independiente y cotización de empresa elegida. |
| `POST /inspection-requests`, `GET /inspection-requests/{id}`, `POST /inspection-requests/{id}/cancel` | Crear, consultar y cancelar una solicitud. |
| `GET /me/dispatch-invitations`, `POST /dispatch-invitations/{id}/proposals` | Listar invitaciones y enviar propuesta. |
| `GET /inspection-requests/{id}/proposals`, `POST /inspection-requests/{id}/proposals/{proposal_id}/discard`, `POST /inspection-requests/{id}/proposals/{proposal_id}/select` | Comparar, descartar y elegir como cliente titular. |
| `POST /companies/{id}/inspection-requests/{request_id}/assign` | Asignación inicial por la empresa. |
| `GET /bookings/{id}`, `POST /bookings/{id}/cancel`, `POST /bookings/{id}/transitions`, `POST /bookings/{id}/reassign` | Consulta y operación de reserva confirmada. |
| `POST /inspections/{id}/evidence/upload-url`, `POST /inspections/{id}/evidence/{evidence_id}/confirm` | Subir y verificar evidencia privada. |
| `PATCH /inspections/{id}`, `POST /inspections/{id}/submit`, `GET /inspections/{id}/report` | Borrador, entrega e informe autorizado. |
| `POST /payments/checkout`, `POST /webhooks/{processor}` | Crear checkout para la selección vigente y recibir confirmación externa. |
| `GET /me/earnings`, `GET /providers/{id}/payouts` | Consultar ganancias y liquidaciones autorizadas. |

Usar `Idempotency-Key` en operaciones que puedan repetirse y producir cambios, como crear la solicitud, enviar, descartar o elegir una propuesta, asignar y crear el pago o el reembolso. La clave se vincula al actor, la operación y la carga útil. Respuestas típicas incluyen `401` por falta de sesión, `403` por permisos, `409` por conflicto de agenda, plazo o cupo y `422` por datos inválidos.

## 10. Eventos, notificaciones y ubicación

- Eventos operativos iniciales de solicitud, invitación, propuesta y reserva incluyen `invitation.created`, `proposal.created`, `proposal.expired`, `request.selection_started`, `request.reopened`, `booking.confirmed` y `inspection.report.ready`. Los eventos financieros se entregan a titulares autorizados.
- Cada evento incluye un identificador, tipo, versión del agregado, fecha UTC y datos mínimos autorizados. Un ticket autenticado, breve y de un solo uso habilita la conexión WSS. El servidor controla suscripciones por recurso y organización.
- Los workers leen el outbox después del commit. Redis distribuye los avisos en vivo y el push los extiende a segundo plano. Tras reconectar, el cliente consulta REST para recuperar la información vigente y descarta duplicados.
- La ubicación en vivo se habilita con consentimiento y durante los periodos definidos. La última posición puede conservarse con TTL en Redis y persistirse en PostgreSQL solo cuando la finalidad lo requiera. El flujo de propuestas y reservas funciona vía REST y push durante el piloto.

## 11. Inspección, evidencias e informe

1. El evaluador asignado inicia la inspección y completa una plantilla versionada según el servicio contratado.
2. La app conserva borradores en SQLite y reintenta cargas con identificadores estables. El backend autoriza la carga privada, valida tamaño, MIME y checksum y confirma la evidencia tras verificar el objeto.
3. La entrega valida las respuestas y evidencias obligatorias. El backend congela la versión y agenda la generación del PDF.
4. El cliente autorizado recibe el informe con proveedor, evaluador, fecha, alcance y limitaciones. Las correcciones crean una versión nueva con auditoría y conservación según la política del mercado.

## 12. Cobro, conciliación y liquidaciones

- El checkout se habilita para la selección o asignación vigente. El adaptador procesa autorización, captura, devolución y liquidación cuando la integración lo permite. El mercado define el momento de cobro y el tratamiento de reservas lejanas.
- El backend verifica firmas, deduplica webhooks y valida referencias, importes y moneda contra el intento local. Aplica cambios teniendo en cuenta eventos repetidos, tardíos o fuera de orden. La app consulta el resultado confirmado por el backend.
- Ante un pago tardío de una selección vencida o cancelada, se registra el resultado y se encola una anulación o un reembolso idempotente según el caso. La conciliación detecta operaciones pendientes y diferencias con el procesador.
- Los asientos de doble partida registran los movimientos una vez por operación económica. Reembolsos, disputas y reversos conservan un historial. El precio guarda el tratamiento de impuestos y cargos aplicables, y las condiciones financieras registran la comisión de la plataforma según el mercado.
- La liquidación corresponde al proveedor comercial. Antes de cobros reales, se valida con el procesador la capacidad de liquidar a terceros, los reembolsos y la conciliación del mercado piloto. AZUL y CardNet quedan como candidatos del documento base para RD y Stripe Connect como opción por evaluar en mercados aplicables. El piloto técnico emplea sandbox.

## 13. Experiencia móvil, portal y seguridad

- El cliente puede solicitar, ver el estimado, comparar hasta cinco propuestas, descartarlas, elegir, pagar y consultar informe e historial. Los deep links llevan al recurso y el servidor vuelve a validar los permisos.
- El evaluador gestiona cobertura, tarifas, disponibilidad, invitaciones, propuestas, agenda e inspecciones. La empresa gestiona catálogo, tarifas, equipo, solicitudes, asignaciones y liquidaciones. El portal administrativo centraliza verificación, mercados, auditoría, disputas e indicadores.
- Usar tokens de acceso breves, refresh rotativo revocable, Argon2id si se gestionan contraseñas, almacenamiento seguro en móvil y cookies HttpOnly cuando corresponda en web. Aplicar MFA en administración y acciones financieras sensibles.
- Autorizar por objeto y organización también en WebSockets y archivos. Usar TLS, cifrado en reposo, secretos fuera del repositorio, limitación de peticiones y logs sin datos sensibles. Restringir a destinatarios autorizados el acceso a coordenadas precisas, evidencias y documentos de verificación.
- Cada mercado configura idioma, moneda, zona horaria, reglas de precios, verificación, privacidad, pagos y retención. La activación comercial exige validación operativa. Registrar cambios de permisos, tarifas, propuestas, asignaciones e importes en auditoría.

## 14. Repositorio, despliegue y operación

La estructura propuesta del monorepo conserva `apps/api`, `apps/mobile`, `apps/web`, `packages/api-client`, `packages/design-tokens`, `infra` y `docs`. El repositorio del backend puede alojar inicialmente la API, migraciones, pruebas y dependencias fijadas.

- CI ejecuta lint, comprobación de tipos, pruebas unitarias e integración y build. Staging verifica migraciones y pruebas de humo antes de producción. La API y los workers pueden escalar de forma independiente.
- PostgreSQL requiere backups y ensayos de restauración. La operación mide errores, latencia, edad de outbox, vencimientos, tiempo hasta la primera propuesta, tasa de descarte, selección, fallos de pago y diferencias de conciliación.
- La estrategia de pruebas cubre PostgreSQL real para transacciones concurrentes, el sandbox de pagos y las cargas privadas con reintentos.

## 15. Plan de implementación

| Fase | Entregable verificable |
| --- | --- |
| 1. Fundamentos | Identidad, permisos por organización, perfiles, catálogo, tarifas versionadas, cobertura y agenda global. |
| 2. Primer flujo operativo | Una empresa asigna manualmente una inspección programada a domicilio o en local y el cliente obtiene el informe. Pago técnico en sandbox. |
| 3. Marketplace independiente | Estimado zonal, invitaciones, cinco propuestas activas, reemplazo por descarte o vencimiento y elección con bloqueo temporal. |
| 4. Finanzas y lanzamiento | Procesador definido, confirmaciones y reversos, ledger, conciliación, liquidación, administración y piloto comercial. |
| 5. Evolución | Atención inmediata, GPS en vivo, otros mercados y asignación interna avanzada según operación. |

## 16. Criterios de aceptación

- Cambiar la categoría de vehículo recalcula el estimado y la tarifa base. El recargo usa la política vigente y un redondeo reproducible.
- Cuando hay suficientes evaluadores elegibles, el rango se calcula sobre totales con desplazamiento. Cuando no se alcanza el mínimo, la solicitud todavía se puede crear.
- Con cuatro propuestas activas y dos envíos concurrentes, solo una ocupa el quinto cupo. Reintentar un envío devuelve su resultado original.
- Descartar o vencer una propuesta libera su cupo. Otro evaluador puede ocuparlo antes del cierre y el descartado no vuelve a entrar en esa solicitud.
- Una nueva tarifa no cambia el importe de una propuesta activa. El checkout usa el precio guardado en la selección y la reserva.
- Dos selecciones simultáneas de una misma solicitud producen una sola selección activa. Una reserva independiente y una empresarial solapadas para el mismo evaluador producen un solo bloqueo activo.
- Si vence el bloqueo de pago, se libera el horario y se reabre o expira la solicitud según el plazo general. Un webhook tardío no confirma una reserva y queda reflejado para reverso o conciliación.
- Tras la confirmación se cierran las demás propuestas, se conserva el precio y se emite un evento idempotente. Repetir un webhook no duplica cobros ni asientos.
- Una empresa solo accede a sus recursos. Reconectar recupera el estado por REST. Una carga interrumpida puede retomarse sin duplicar evidencias.

## 17. Decisiones de piloto pendientes

- Valores de tarifas, cargos al cliente y comisión de la plataforma. Kilómetros incluidos, recargo y redondeo por mercado.
- Mínimo de evaluadores para mostrar el rango, vigencia del estimado, plazos de solicitud y propuesta y duración del bloqueo de pago.
- Política de invitaciones por zona, prioridad, tamaño de cada grupo y reposición de cupos.
- Origen del desplazamiento en servicios inmediatos y tratamiento de rutas fuera de cobertura.
- Procesador, momento de autorización y captura, política de cancelación y reembolso, liquidación, fiscalidad y facturación.
- Ciudad piloto, cobertura, categorías iniciales, evidencias requeridas, verificación, retención y niveles de servicio.

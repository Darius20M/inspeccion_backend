# Backend de inspección vehicular

API para un marketplace de inspecciones vehiculares. El cliente puede solicitar asignación automática, contratar a un evaluador o empresa por selección directa o comparar propuestas. Las reservas admiten atención inmediata y programada. La reserva confirmada vincula el proveedor comercial, el evaluador asignado, el horario y el precio acordado.

**Estado actual.** FastAPI expone identidad y autenticación en `/api/v1`. Están implementados los tres registros, la verificación de correo, el OTP de recuperación, MFA por correo o TOTP, JWT, sesiones y permisos de empresa. La migración inicial crea las tablas de identidad y el worker SMTP procesa el correo cifrado. [Guía de autenticación](docs/auth.md). [Arquitectura vigente v1.2](docs/Arquitectura_Marketplace_Vehicular_v1.2.md) · [Documento original v1.1 en Word](docs/Arquitectura_Marketplace_Vehicular_v1.1.docx)

**Catálogo y tarifas.** Ya se pueden configurar mercados, servicios, categorías de vehículo, cobertura, locales y horarios. La API cotiza inspecciones programadas a domicilio o en local y calcula estimados del canal independiente. [Guía de catálogo y tarifas](docs/catalog-pricing.md).

**Reservas programadas.** El cliente puede enviar una solicitud desde una cotización propia. La empresa puede asignar un evaluador, confirmar el horario y cancelar. [Guía de reservas con empresa](docs/company-bookings.md).

**Equipo de empresa.** Los gestores pueden consultar miembros e invitaciones, reenviar o revocar invitaciones pendientes y asignar a los evaluadores elegibles desde la bandeja de reservas. [Guía de equipo](docs/company-bookings.md#equipo-de-la-empresa).

**Evaluadores independientes.** El cliente puede solicitar una inspección programada, comparar hasta cinco propuestas vigentes y elegir una para confirmar. [Guía de solicitudes independientes](docs/independent-dispatch.md).

**Inspección e informe.** El evaluador asignado puede iniciar una reserva, guardar el checklist y subir evidencias privadas a R2. Tras la entrega, el cliente puede descargar el PDF y enviar una calificación. [Guía de inspecciones](docs/inspections.md).

**Contratación y pagos simulados.** Las reglas administrativas generan cotizaciones con precio fijo, rondas de asignación, retenciones, cobro al entregar la inspección, conciliación, reembolso y liquidación simulada. El cliente puede consultar sus movimientos y descargar un comprobante PDF de prueba cuando se registra un cobro. La búsqueda puede sugerir locales, radios más amplios u horarios posteriores para que el cliente elija antes de cotizar. [Guía de contratación y pagos](docs/checkout.md).

## Alcance del MVP

- Identidad, perfiles y verificación. Empresas con membresías y permisos por organización.
- Catálogo y tarifas por proveedor, servicio y tipo de vehículo, con recargo de desplazamiento y estimado zonal.
- Solicitudes independientes con hasta cinco propuestas activas. Cada descarte o vencimiento libera un cupo. La confirmación de una propuesta reserva la agenda en una transacción.
- Empresas con asignación manual a miembros autorizados y una agenda global compartida por ambos canales.
- Inspección con checklist, evidencias privadas e informe. Cobro, conciliación y liquidación simulados en desarrollo y QA.

## Organización

El repositorio sigue la distribución de e-CF. Los módulos de negocio se agrupan por funcionalidad y cada módulo distribuye su código por responsabilidad.

```text
inspeccion_backend/
├── app/
│   ├── main.py
│   ├── api/                  # Salud, dependencias y router /api/v1
│   ├── core/                 # Configuración, seguridad y ámbito de empresa
│   ├── db/                   # Base declarativa, conexión y salud de PostgreSQL
│   ├── modules/
│   │   └── proposals/        # Ejemplo de estructura de un módulo
│   │       ├── models/
│   │       ├── schemas/
│   │       ├── repositories/
│   │       ├── services/
│   │       └── routers/
│   ├── integrations/        # Mapas, pagos, push y almacenamiento
│   ├── commands/            # Comandos administrativos
│   └── workers/             # Celery y publicación de eventos
├── alembic/versions/        # Revisiones de base de datos
├── tests/
│   ├── unit/
│   └── integration/
├── docs/
├── infrastructure/docker/
├── scripts/
├── .env*.example            # Plantillas de configuración por entorno
├── alembic.ini
├── Dockerfile
├── docker-compose.yml
└── pyproject.toml
```

Los `routers` reciben peticiones y aplican autorización. Los `schemas` definen los contratos de entrada y salida. Los `services` coordinan los casos de uso y sus transacciones. Los `repositories` consultan y persisten datos usando los `models` de SQLAlchemy. Los routers se incorporan a `app/api/v1/router.py` cuando estén implementados.

| Área | Módulos |
| --- | --- |
| Identidad y organizaciones | `auth`, `users`, `evaluators`, `companies`, `memberships`, `providers` |
| Oferta y cobertura | `catalog`, `vehicles`, `pricing`, `eligibility`, `markets` |
| Contratación | `availability`, `calendar`, `requests`, `dispatch`, `proposals`, `bookings`, `checkout` |
| Ejecución y comunicación | `inspections`, `storage`, `notifications`, `reviews` |
| Finanzas y auditoría | `payments`, `ledger`, `payouts`, `audit` |

## Ejecutar con Docker

```bash
test -f .env || cp .env.example .env
docker compose up --build
```

La API escucha en el puerto 8000 y lee la conexión a PostgreSQL directamente de `.env`. Con los datos de Neon en ese archivo, `docker compose up --build` arranca la API usando Neon. El perfil `local-db` permite levantar PostGIS cuando necesites una base local. Junto a la API se inician `dispatch-worker` para invitaciones, ofertas automáticas y vencimientos, e `inspection-worker` para informes y limpieza de cargas. El perfil `workers` permite levantar Redis cuando empiece el trabajo de integración con Celery.

```bash
docker compose --profile workers up -d redis
```

## Ejecutar la API en local

Requiere Python 3.11 o superior y una conexión a PostgreSQL. Para trabajar con PostgreSQL local, levanta la base con `docker compose up -d db` y usa los valores de `.env.dev.example`. Si también ejecutas la API en Compose, configura `DB_HOST=db` en `.env`.

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --prefer-binary -e '.[test]'
test -f .env || cp .env.example .env
uvicorn app.main:app --reload
```

En Windows, inicia Uvicorn con `SelectorEventLoop` para que psycopg pueda abrir conexiones asíncronas. El siguiente comando usa el puerto 8009 para convivir con otro servicio local.

```powershell
.\.venv\Scripts\python.exe -m uvicorn app.main:app --loop asyncio:SelectorEventLoop --host 127.0.0.1 --port 8009
```

Verifica que `http://127.0.0.1:8009/health/ready` responda con HTTP 200 antes de abrir Expo.

En entornos con el simulador activo, el cliente puede consultar y añadir tarjetas de práctica en `/api/v1/me/payment-methods/test-cards`. El alta solo recibe el identificador del ejemplo y guarda su asociación con la cuenta. La revisión `0026_customer_test_cards` crea esa asociación. Las tarjetas de práctica quedan disponibles para las reservas simuladas del mismo cliente.

### PayPal Sandbox

En desarrollo y QA, PayPal Sandbox aparece como método para evaluaciones inmediatas a domicilio o en centro con cotización en DOP. Configura estas variables en la API y en el proceso de despacho mediante el entorno o un archivo local ignorado por Git.

| Variable | Valor |
| --- | --- |
| `PAYPAL_SANDBOX_ENABLED` | `true` |
| `PAYPAL_SANDBOX_CLIENT_ID` | Identificador de la aplicación REST Sandbox del comercio |
| `PAYPAL_SANDBOX_CLIENT_SECRET` | Secreto Sandbox de la misma aplicación |
| `PAYPAL_SANDBOX_PUBLIC_ORIGIN` | Origen HTTPS de la API. Para pruebas web en el equipo que ejecuta la API, `dev` también admite HTTP en loopback |
| `PAYPAL_SANDBOX_WEB_ORIGIN` | Origen de la app web donde el cliente empezó el pago, por ejemplo `http://localhost:8082` en desarrollo |
| `PAYPAL_SANDBOX_DOP_PER_USD` | Tasa de prueba, expresada como pesos dominicanos por dólar |

Ejecuta `python -m alembic upgrade head` para aplicar la revisión `0037_paypal_sandbox` y ejecuta `python -m app.workers.dispatch_tasks` para procesar liberaciones y cargos de cancelación. PayPal recibe el importe en USD y la cotización conserva DOP. La tasa se fija al crear la orden. La aprobación ocurre en el sitio de PayPal con una cuenta personal Sandbox. El retorno reabre CHEQUEAO y la sesión del cliente solicita automáticamente la verificación. La API consulta PayPal y registra la retención antes de iniciar la búsqueda. Al entregar la evaluación se captura el importe acordado. Si la solicitud termina sin servicio, el despacho procesa la liberación o el cargo de cancelación según las reglas de la cita.

Los pagos aparecen en Actividad como PayPal Sandbox. El PDF del simulador, su conciliación y sus liquidaciones se reservan para las tarjetas de prueba del simulador. La integración utiliza exclusivamente el host Sandbox de PayPal. [PayPal Sandbox](https://developer.paypal.com/tools/sandbox/) · [Orders v2](https://developer.paypal.com/docs/api/orders/v2/)

### dLocal Go y selección de pasarela

Aplica `0038_dlocal_go_sandbox` con `python -m alembic upgrade head` y ejecuta el proceso `python -m app.workers.dispatch_tasks`. Configura la API y el proceso de despacho con el mismo entorno.

| Variable | Valor |
| --- | --- |
| `DLOCAL_GO_SANDBOX_ENABLED` | `true` |
| `DLOCAL_GO_SANDBOX_API_KEY` | API Key de dLocal Go Sandbox |
| `DLOCAL_GO_SANDBOX_SECRET_KEY` | Secret Key de la misma cuenta de prueba |
| `DLOCAL_GO_SANDBOX_PUBLIC_ORIGIN` | Origen público HTTPS de la API. Para retorno local en `dev` se admite `http://127.0.0.1:8010` |
| `DLOCAL_GO_SANDBOX_WEB_ORIGIN` | Origen de la app web, por ejemplo `http://localhost:8082` |
| `DLOCAL_GO_SMARTFIELDS_KEY` | Clave pública de SmartFields de la cuenta Sandbox, separada de las credenciales de la API |
| `DLOCAL_GO_CARD_ENCRYPTION_KEY` | Clave Fernet del servidor para cifrar los tokens persistentes de las tarjetas |

dLocal Go abre su checkout alojado para las evaluaciones inmediatas en DOP. El backend verifica el identificador, importe, moneda y autorización antes de crear la solicitud. La captura al entregar la evaluación y la liberación al cancelar usan la pasarela de la orden original. Mantén las credenciales de cada pasarela activa mientras queden operaciones por resolver. El webhook de dLocal Go requiere HTTPS público y verifica la firma HMAC. La API de la pasarela confirma los cambios financieros.

La sección **Pagos** del panel administrativo (carpeta `admin` del repositorio `inspeccion_app`) permite elegir la pasarela principal para tarjetas y habilitar opciones Sandbox. También está disponible mediante `GET /api/v1/admin/payment-routing` y `PUT /api/v1/admin/payment-routing` con una sesión administrativa web con MFA. Envía `primary_card` con `simulated` o `dlocal_go_sandbox`, y `paypal_enabled` y `dlocal_go_enabled` para habilitar nuevas órdenes. La configuración afecta las cotizaciones nuevas. Se conservan las órdenes existentes y sus referencias.

Al capturar una evaluación Sandbox, se registra en `GET /api/v1/admin/test-payment-settlements` el importe de prueba del evaluador o empresa. Aprueba mediante `POST /api/v1/admin/test-payment-settlements/{checkout_id}/approve` y registra una referencia de transferencia ficticia mediante `POST /api/v1/admin/test-payment-settlements/{checkout_id}/record-transfer` con `{"reference":"QA-001"}`. La billetera del evaluador independiente muestra el estado de la liquidación de prueba. Estas operaciones registran el estado en CHEQUEAO y se mantienen fuera del saldo retirable.

La integración de dLocal Go es exclusiva de Sandbox. Las pruebas de reembolso en órdenes preautorizadas siguen pendientes de confirmación del proveedor. [Autorización y captura](https://docs.dlocalgo.com/integration-api/accept-payments/authorization-and-capture.md) · [Notificaciones](https://docs.dlocalgo.com/integration-api/get-started/notifications.md)

### Cancelación y cargos por etapa

Aplica la migración `0043_cancellation_policy` antes de actualizar la API y el worker. En desarrollo o QA, habilita `CANCELLATION_FEES_TEST_ENABLED=true` en ambos procesos y publica una versión de la política con `cancellation` desde el panel de pagos o `PUT /admin/checkout-policies/{market_id}/{service_id}/{vehicle_id}/{modality}`. El tope `cap_minor` se configura en centavos de la moneda del mercado. Los valores iniciales son cinco minutos de gracia, 10% asignado, 20% en camino verificado, 30% llegada verificada y 50% con controles registrados. En citas programadas y centros sin traslado verificable se aplica la ventana reservada (60 minutos y 10% por defecto). Con el informe entregado, el cliente puede reportar una incidencia por el flujo de ayuda.

La política vigente queda en la cotización. La aceptación expresa registra el identificador de esa política y la fecha. El cliente consulta el cargo y el saldo por liberar antes de confirmar. El servidor vuelve a calcular el cargo bajo bloqueo y requiere una nueva confirmación si cambia. Una llegada marcada manualmente no cuenta como prueba de GPS. El flujo no genera cargos por inasistencia automáticamente. Durante la búsqueda de reemplazo no hay penalización y las ofertas mantienen el importe máximo autorizado.

El reparto inicial es 80% para el proveedor y 20% para CHEQUEAO, sobre el cargo confirmado y antes de comisiones. Simulación lo registra en el libro. En PayPal y dLocal Go Sandbox la parte del proveedor entra en **Liquidaciones de prueba** tras la captura confirmada. La aprobación administrativa y la referencia bancaria documentan el desembolso de prueba. Las exenciones administrativas se registran con motivo y el historial de reincidencia recomienda revisión a partir de diez asignaciones. Las sanciones quedan a criterio de administración. Un cargo externo capturado o pendiente de conciliación requiere revisión con la pasarela antes del reembolso.

Los cargos nuevos quedan desactivados en producción. Antes de activarlos en un futuro, valida las condiciones y los topes con asesoría local y gestiona el registro que corresponda del contrato de adhesión. Verifica con cada comercio de pago que la captura parcial y la liberación del remanente se reflejen correctamente en la cuenta del cliente. [Pro Consumidor, artículos 81 y 83 de la Ley 358-05](https://proconsumidor.gob.do/conoce-sobre-los-contratos-de-adhesion-y-como-registrarlos-ante-pro-consumidor/) · [Autorización y captura de PayPal](https://developer.paypal.com/payment-methods/auth-honor/)

**Agregar tarjeta** abre SmartFields desde una sesión de registro de diez minutos. La API recibe un token de un solo uso y guarda el token persistente cifrado junto con la marca, la terminación, el vencimiento y el nombre declarado por el titular. La app recibe solo el identificador interno y los datos que muestra. El cliente puede completar un nombre que falte en una tarjeta guardada con `PATCH /api/v1/me/payment-methods/cards/{card_id}/holder`. La actualización solo afecta el nombre mostrado por CHEQUEAO. [Guardar tarjetas con SmartFields](https://docs.dlocalgo.com/integration-api/accept-payments/transparent-checkout/save-cards)

Aplica `0044_card_issuer` y `0045_card_tier` antes de arrancar la API con la billetera por emisor. El formulario convierte el emisor dominicano informado por SmartFields en un código permitido y registra la categoría Gold de Banreservas para la presentación de la tarjeta. Solo se envían esos códigos a CHEQUEAO y se usan en la billetera. Las tarjetas anteriores y las altas sin un emisor reconocido conservan la apariencia de CHEQUEAO. [Evento de SmartFields](https://docs.dlocalgo.com/integration-api/accept-payments/transparent-checkout#oncardbinchange-callback)

Para probar **Agregar tarjeta** en un teléfono de desarrollo, configura `DLOCAL_GO_SANDBOX_NATIVE_CARD_ORIGIN` con un origen HTTPS accesible desde el dispositivo. El formulario web conserva su origen habitual. Con un túnel de Expo, usa el mismo origen HTTPS aprobado en Metro. El proxy conserva la política de seguridad del formulario y verifica que el envío provenga del mismo origen.

El cliente puede cancelar un intento de tarjeta pendiente desde el selector de pago. Si hay una autorización, CHEQUEAO espera a que dLocal Go confirme su liberación. Si el formulario todavía no había iniciado el pago, CHEQUEAO cierra el intento localmente y permite elegir otro método. El proceso de despacho verifica ese enlace y libera cualquier autorización tardía. [Cancelar una autorización en dLocal Go](https://docs.dlocalgo.com/integration-api/api-reference/payments/cancel-a-payment)

Para usar solo las pasarelas Sandbox en desarrollo o QA, configura `PAYMENT_SIMULATION_ENABLED=false` y `SCHEDULED_HOSTED_PAYMENT_ENABLED=true`. En una cita programada, CHEQUEAO guarda la solicitud en Actividad y abre la autorización 24 horas antes. El worker de despacho publica un aviso en la app y encola una notificación en los dispositivos con push habilitado. El cliente tiene hasta cuatro horas antes de la cita para autorizar. La cita continúa al flujo de asignación tras verificar la retención. El historial conserva el método de cada operación anterior.

CardNET QA se habilita de forma explícita con `CARDNET_QA_ENABLED=true` y `CARDNET_QA_PUBLIC_ORIGIN` apuntando al origen HTTPS del backend. Para desarrollo local también se acepta un origen HTTP en loopback. Requiere la migración `0035_cardnet_qa_attempts` y solo está disponible en dev y QA. Los parámetros `CARDNET_QA_MERCHANT`, `CARDNET_QA_TERMINAL` y `CARDNET_QA_MERCHANT_TYPE` corresponden al comercio de certificación del formulario alojado.

La prueba usa el total DOP de la cotización inmediata y abre el formulario en CardNET. Las rutas de inicio y verificación reciben solo el ID de la cotización. El backend guarda la sesión con su clave cifrada y verifica el resultado consultando a CardNET. Guarda el estado y el código de respuesta y descarta la clave al confirmar un resultado o al vencer la sesión. El regreso del navegador no cambia estados. La prueba está separada del simulador y la búsqueda de evaluador sigue usando el simulador hasta certificar la captura y la anulación de una preautorización del formulario alojado.

Para registrar tarjetas en CardNET QA, aplica `0036_cardnet_qa_saved_cards` y configura `CARDNET_QA_VAULT_PUBLIC_KEY`, `CARDNET_QA_VAULT_PRIVATE_KEY` y una clave Fernet dedicada en `CARDNET_QA_VAULT_ENCRYPTION_KEY`. Las dos primeras deben ser credenciales de certificación de **Card On File**. El backend identifica al cliente con un perfil QA y correo ficticio. El formulario de CardNET registra la tarjeta y el backend importa el perfil al consultar a la pasarela. Guarda el token cifrado, la marca, los últimos cuatro, el vencimiento y la preferencia local. La aplicación recibe solo un ID interno y los datos de pantalla. Usa únicamente tarjetas ficticias.

## Configuración por entorno

| Entorno | Archivos que lee la API | Plantilla |
| --- | --- | --- |
| `dev` (predeterminado) | `.env` y opcionalmente `.env.dev`, que puede sobrescribir sus valores | `.env.example` o `.env.dev.example` |
| `qa` | `.env.qa` | `.env.qa.example` |
| `prod` | `.env.prod` | `.env.prod.example` |

Para seleccionar QA o producción, establece `APP_ENV=qa` o `APP_ENV=prod` en el entorno del proceso. Por ejemplo, `APP_ENV=qa uvicorn app.main:app`. Alembic utiliza la misma selección. Las variables del proceso tienen prioridad sobre el archivo.

| Variables | Uso |
| --- | --- |
| `DB_HOST`, `DB_PORT`, `DB_NAME`, `DB_USER`, `DB_PASSWORD` | Conexión a PostgreSQL. FastAPI y Alembic construyen la conexión a partir de estos campos. |
| `DB_SSLMODE` | TLS de PostgreSQL. Desarrollo local usa `disable`. QA y producción parten de `verify-full` y requieren un certificado de servidor válido para su hostname. |
| `DB_CHANNEL_BINDING` | Vincula la autenticación de PostgreSQL con TLS. Configura `require` cuando la cadena de conexión de Neon indique `channel_binding=require`. |
| `MAPS_API_KEY`, `MAPS_TIMEOUT_SECONDS` | Clave y tiempo de espera del cálculo de rutas a domicilio. |
| `MAPBOX_ACCESS_TOKEN`, `MAPS_OSRM_URL` | Proveedor de rutas del seguimiento. Usa Mapbox o la URL base de un OSRM administrado, por ejemplo `https://rutas.example.com`. OSRM también sirve como fuente de distancia para cotización cuando no hay otra clave de rutas. |
| `DB_POOL_SIZE`, `DB_MAX_OVERFLOW`, `DB_POOL_TIMEOUT` | Conexiones persistentes, conexiones adicionales y tiempo de espera en segundos para obtener una conexión de la API. |
| `APP_KEY`, `JWT_SECRET` | Clave de aplicación y firma de los JWT. Usar valores independientes en cada entorno. |
| `PAYMENT_SIMULATION_ENABLED` | Activa el simulador de pagos en dev y QA. Producción lo bloquea. |
| `OBJECT_STORAGE_*`, `STORAGE_URL_TTL_SECONDS` | R2 para fotos del catálogo, evidencias e informes. La vigencia configurable aplica a evidencias e informes. |
| `OTP_SECRET`, `MAIL_ENCRYPTION_KEY`, `TOTP_ENCRYPTION_KEY` | HMAC de OTP, cifrado de correo pendiente y cifrado de secretos del autenticador. |
| `EVALUATOR_DOCUMENT_ENCRYPTION_KEY` | Clave Fernet estable y exclusiva para los documentos de identidad de evaluadores. |
| `SMTP_HOST`, `SMTP_FROM`, `SMTP_PORT`, `SMTP_SECURITY`, `SMTP_USER`, `SMTP_PASSWORD`, `SMTP_TIMEOUT` | Transporte para verificación por correo, MFA por correo, recuperación e invitaciones. |

Las variables comentadas en `.env.example` documentan valores para ajustar sesiones y preparar Redis, push y pagos.

Para usar Neon al ejecutar la API en la máquina local, configura los campos `DB_*` de `.env` según la cadena de conexión del panel. Los campos de base de datos que se definan en `.env.dev` tienen prioridad. FastAPI y Alembic usan Psycopg en modo asíncrono. Docker Compose carga `.env` en el contenedor y usa la conexión definida allí.

## Rutas de arranque

### Avisos, cambio de cita y registro

Aplica `alembic upgrade head`. Para enviar avisos por Expo activa `EXPO_PUSH_ENABLED`, configura `EXPO_PUSH_ACCESS_TOKEN` si el proyecto exige autenticación y ejecuta `python -m app.workers.push_tasks` junto a la API y el worker de despacho. Con Compose puedes ejecutar `docker compose --profile push up -d push-worker`. El worker consulta los recibos y retira los tokens que Expo marca como `DeviceNotRegistered`. Los avisos nacen de ofertas y citas autorizadas y no incluyen dirección, importe ni texto del chat. [Servicio Push de Expo](https://docs.expo.dev/push-notifications/sending-notifications/)

Para activar los avisos solo para evaluadores aprobados, configura `EXPO_PUSH_EVALUATOR_ONLY=true` junto con `EXPO_PUSH_ENABLED=true` en la API y los workers. Este modo limita el registro y el envío a ofertas inmediatas o programadas, asignaciones, mensajes del cliente, cancelaciones y cambios de horario. Los usuarios pueden desactivar su dispositivo en cualquier momento.

Las solicitudes de precio a talleres están pausadas con `WORKSHOP_QUOTES_ENABLED=false`, el valor por defecto, porque los talleres aún no tienen dónde responder. El cliente ve los talleres y su teléfono; una solicitud nueva recibe `WORKSHOP_QUOTES_PAUSED` y las ya creadas siguen su curso. La app lee el estado en `accepts_quotes`, así que activarlo no exige publicar otra versión.

Un dispositivo puede registrar `journey_card` para recibir el seguimiento en pantalla bloqueada. En ese caso, la llegada, el informe y la cancelación llegan como etapas de una misma tarjeta y sustituyen al aviso individual. El worker compone la tarjeta al enviarla con la etapa vigente: consulta la ruta como máximo cada dos minutos por trayecto y agrupa el avance del checklist por minuto. El mensaje lleva el nombre corto del evaluador y la etapa. El vehículo viaja solo si el cliente lo permite con `journey_vehicle`; la dirección, el VIN, el importe y el chat nunca se incluyen. Con `EXPO_PUSH_EVALUATOR_ONLY=true` la tarjeta no se envía. [Contenido de la tarjeta](app/modules/notifications/services/journey_card.py)

En iPhone (iOS 18 o superior), la tarjeta es una Live Activity que el worker abre y actualiza por APNs con un canal de difusión por cita y dispositivo. Los avisos de llegada, informe y cancelación se conservan. Activa **Push Notifications** con **Broadcast Capability** para el identificador de la app en Apple Developer y configura `APNS_BUNDLE_ID`, `APNS_TEAM_ID`, `APNS_KEY_ID` y `APNS_PRIVATE_KEY` en la API y el worker push. Usa `APNS_SANDBOX=true` solo con compilaciones de desarrollo. El servidor necesita salida al puerto 2196 (2195 en sandbox). Sin estos datos, la app oculta el ajuste en iPhone. [Entrega en iPhone](app/modules/notifications/services/journey_activity.py)

El worker de inspecciones encola el push de informe cuando termina de guardar el PDF. El aviso usa el identificador de la cita para que el cliente abra su informe. El detalle del pago y Actividad muestran una liberación o un cargo de cancelación pendiente hasta que el worker de la pasarela confirme la operación. Tras un cobro confirmado, el titular puede descargar el comprobante de prueba, también para pagos en PayPal Sandbox y dLocal Go Sandbox.

En una búsqueda inmediata, el cliente puede recibir avisos de asignación, búsqueda de reemplazo y cierre sin asignación. Cada aviso abre la solicitud vigente. El worker omite los avisos de asignaciones y reemplazos que cambiaron mientras esperaban el envío.

El cliente titular puede consultar y cambiar una cita programada confirmada en `GET` y `POST /bookings/{booking_id}/reschedule`. El `POST` recibe `starts_at` y `expected_starts_at` con zona horaria. El cambio conserva la cita, el evaluador y la autorización vigente. Deben quedar al menos cuatro horas antes del horario anterior y del nuevo, además de respetar la ventana de cancelación de la cita original. Se registra el antes y el después y se vuelve a comprobar la agenda y la capacidad del centro dentro de la transacción.

Un administrador de plataforma publica los documentos aprobados mediante `POST /admin/legal-publications`, con `version`, `terms_url` y `privacy_url` en HTTPS. La versión más reciente aparece en `GET /auth/legal`. Cuando hay una publicación, el alta exige aceptar esa versión y guarda la fecha y la versión. Usa una URL fija por cada versión de cada documento.

Las tarjetas de Wallet (vehículo, evaluador y empresa) se firman en la API y el worker las mantiene al día. Configura `WALLET_SECRET`, `WALLET_WEB_ORIGIN` y `WALLET_API_ORIGIN` (ambos HTTPS) en los dos procesos. Apple exige un **Pass Type ID** con su certificado, su clave privada y el certificado intermedio WWDR, todos en PEM. Google exige una cuenta de emisor aprobada y una cuenta de servicio autorizada en ella. Sin los datos de una Wallet, la app no ofrece su botón. El QR se deriva de `WALLET_SECRET` y la base guarda solo su hash: cambiar el secreto invalida las tarjetas emitidas. [Tarjetas](app/modules/wallet/services/cards.py)

Para Google o Apple, configura `SOCIAL_CALLBACK_ORIGIN` con el origen público HTTPS de la API. Registra el retorno exacto `/api/v1/auth/social/google/callback` en el cliente OAuth de Google o `/api/v1/auth/social/apple/callback` en el Services ID de Apple. Completa los respectivos IDs y secretos del archivo de ejemplo. El formulario de Apple devuelve los datos por POST. El retorno móvil es `chequeao://social-callback`. Para la vista web del cliente, configura `SOCIAL_WEB_RETURN_URL` con su raíz HTTPS y sirve la API mediante el mismo proxy de sesión móvil descrito en el frontend. El servidor vincula una cuenta existente al comprobar su contraseña y, cuando tiene MFA activo, su segundo factor. [Google OpenID Connect](https://developers.google.com/identity/openid-connect/openid-connect) · [Autorización de Apple](https://developer.apple.com/documentation/signinwithapplerestapi/request-an-authorization-to-the-sign-in-with-apple-server.)

| Ruta | Uso |
| --- | --- |
| [`/docs`](http://127.0.0.1:8000/docs) | Swagger UI |
| [`/openapi.json`](http://127.0.0.1:8000/openapi.json) | Contrato OpenAPI |
| [`/health/live`](http://127.0.0.1:8000/health/live) | Verifica que el proceso responda |
| [`/health/ready`](http://127.0.0.1:8000/health/ready) | Comprueba conectividad a PostgreSQL y devuelve 503 si falla |

## Migraciones y pruebas

Alembic usa la misma conexión que la API. Las migraciones se guardan en `alembic/versions/`. Al añadir modelos, impórtalos en `alembic/env.py` para registrarlos en los metadatos que usa la autogeneración. La revisión `0001_auth_identity` instala las tablas de identidad, sesiones, roles, membresías y correo. La revisión `0002_auth_login_backoff` almacena la espera progresiva del login. La revisión `0003_catalog_pricing` instala mercados, tarifas, locales, agenda y cotizaciones. La revisión `0004_company_bookings` añade solicitudes y reservas de empresa. La revisión `0005_independent_dispatch` incorpora rondas, invitaciones y propuestas independientes. La revisión `0006_inspection_reports` agrega plantillas, inspecciones, evidencias e informes. La revisión `0007_managed_checkout` añade las reglas de contratación, las ofertas automáticas y el registro financiero simulado. Aplica las migraciones con `alembic upgrade head` o `docker compose exec api alembic upgrade head`. Para entregar los correos configura SMTP y ejecuta `python -m app.workers.email_tasks` en un proceso aparte.

Las pruebas viven en `tests/integration/` y se ejecutan con `TEST_DATABASE_URL` apuntando a un PostgreSQL de pruebas. La suite crea y elimina esquemas desechables. Además hay pruebas del transporte SMTP contra un servidor local con TLS. [Ejecutar las pruebas de autenticación](docs/auth.md#pruebas).

La revisión `0022_center_entrance` añade `entrance_instructions` como campo opcional en la gestión de centros. El cliente de una reserva confirmada recibe las indicaciones al consultar su trayecto. El seguimiento a domicilio conserva la hora de la última señal durante el trayecto cuando caducan las coordenadas, y la elimina de la respuesta si se detiene la ubicación compartida.

`tests/integration/test_booking_journey.py` cubre asignación, desplazamiento, llegada, entrega y acceso a la ubicación. Para usar geometría vial real en esa prueba, configura `LIVE_TEST_OSRM_URL` con una instancia OSRM. Las coordenadas del recorrido se inyectan desde el test. La app móvil usa el GPS del dispositivo.

### Catálogo de vehículos

La migración `0011_vehicle_models` crea la tabla del catálogo. `0012_booking_journeys_catalog` carga la instantánea, habilita el seguimiento y conserva los modelos y las categorías ya existentes. `GET /api/v1/vehicle-models` admite búsqueda por marca o modelo y paginación con `after`. La cotización comprueba que el año y el ID del modelo lleguen juntos y que la categoría coincida con la del catálogo.

La semilla proviene de los [datos de FuelEconomy.gov](https://www.fueleconomy.gov/feg/download.shtml) e incluye modelos adicionales del [catálogo Toyota en República Dominicana](https://toyota.deltacomercial.com.do/), [Suzuki Dominicana](https://www.suzuki.com.do/) y el [listado de adquisición del IAD](https://iad.gob.do/wp-content/uploads/2025/04/INFORME-JUSTIFICATIVO-2.pdf). Para actualizarla, genera una instantánea nueva con `python -m app.commands.build_vehicle_catalog ARCHIVO_CSV_ZIP DESTINO` y publícala en una migración posterior. El archivo inicial corresponde al ZIP con SHA-256 `5aedc6ba26b38ffbfa7c5995a3c686b51af7151b7becc63e350a4d94ca4e25b4`.

## Orden de implementación

1. Identidad, catálogo, tarifas, disponibilidad y cotización a domicilio o en local.
2. Reservas programadas, asignación empresarial, evidencias e informe.
3. Solicitudes independientes, propuestas y selección con bloqueo temporal.
4. Contratación automática y directa, y pagos simulados.
5. Integración del procesador real y operación del piloto.

## Gemelo digital de inspecciones

Consulta la [documentación de gemelo digital de inspecciones](docs/inspection-twin.md).

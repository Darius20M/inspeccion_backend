# Autenticación y perfiles

El contrato usa el prefijo `/api/v1`. Las rutas de autenticación, identidad, empresas y administración requieren el encabezado `app-key`. Las operaciones de cuenta, empresas y administración también requieren `Authorization: Bearer <access_token>`. El backend comprueba la sesión y los permisos en PostgreSQL. Las aplicaciones distribuidas públicamente deben tratar su app key como un identificador compartido. Los permisos dependen de la sesión y de los roles vigentes.

## Registro y verificación

Envía `POST /auth/register` con `full_name`, `email`, `password1`, `password2` y `account_type`. Al crear, restablecer o cambiar una contraseña, ambas entradas son obligatorias, deben coincidir y tener entre 8 y 128 caracteres.

| `account_type` | Resultado |
| --- | --- |
| `customer` | Rol global `CUSTOMER`. |
| `evaluator` | Rol `CUSTOMER` y perfil profesional pendiente. El rol `EVALUATOR` se habilita tras aprobación. |
| `company` | Empresa pendiente y membresía `OWNER`. Requiere el objeto `company` con `legal_name`, `brand_name` y `country_code` de dos letras. |

La respuesta es `202` con `next_action: verify_email`, también cuando el correo ya está registrado. Para verificar, envía `POST /auth/email-verification/confirm` con `email`, `code` y `password`. El código es una cadena de seis dígitos. La contraseña vincula la verificación con la cuenta creada y protege a un destinatario cuyo correo haya sido registrado por otra persona. Al verificar, la app pasa al login.

`POST /auth/email-verification/request` y `POST /auth/email-verification/resend` reciben `email`. Si el usuario necesita recuperar su contraseña, usa `POST /auth/password-reset/request` o `/resend` y confirma con `POST /auth/password-reset/confirm` enviando `email`, `code`, `password1` y `password2`. La recuperación revoca las sesiones, conserva MFA y requiere un login posterior.

El rol de plataforma se crea mediante un comando administrativo. Los roles opcionales desde una sesión activa se solicitan a través de `POST /me/customer-profile` y `POST /me/evaluator-application`. `GET /me` y `GET /auth/me` devuelven roles con estado, perfil de evaluador y membresías.

## Inicio de sesión y renovación

1. Envía `POST /auth/login` con `email`, `password` y `client`. Usa `web` para el portal o `mobile` para la app nativa. Si el correo está pendiente, el backend devuelve `403 EMAIL_NOT_VERIFIED` y `next_action: verify_email`.
2. Si la cuenta tiene MFA, la respuesta trae `challenge_token`, el método configurado y `next_action`. Completa el desafío para recibir los tokens. Para cuentas sin MFA, el login los devuelve directamente.
3. Envía el JWT en el encabezado Bearer. El JWT dura hasta 15 minutos por defecto y la sesión hasta 7 días. Cada sesión mantiene el hash del JWT vigente y se comprueba en cada operación autenticada.
4. Renueva con `POST /auth/refresh`. La rotación consume el refresh anterior y reemplaza el JWT de esa sesión en una transacción. El cliente debe serializar las renovaciones. Reutilizar un refresh consumido revoca esa sesión.

Para web, el refresh viaja en una cookie HttpOnly y la respuesta contiene `csrf_token`. Envía las cookies y `x-csrf-token` al renovar. Las cookies usan `Secure`, `SameSite=Strict` y la ruta `/api/v1/auth` en todos los entornos. Usa HTTPS al probar el portal y al desplegarlo. Si envía `Origin`, debe figurar en `AUTH_ALLOWED_ORIGINS`. El acceso nativo usa un refresh en JSON que se guarda en SecureStore y se envía como `refresh_token` al renovar.

Una cuenta con rol de administrador de plataforma también puede iniciar sesión con contraseña en la app si tiene el rol de evaluador activo y el perfil aprobado. Completa el segundo factor configurado en la cuenta. En móvil, `GET /me` devuelve los roles operativos. Las operaciones de administración siguen reservadas a una sesión web con TOTP.

| Ruta | Operación |
| --- | --- |
| `GET /auth/sessions` | Lista las sesiones activas de la cuenta, con dispositivo orientado por el User-Agent y fecha del último login o refresh. |
| `DELETE /auth/sessions/{id}` | Revoca una sesión propia. |
| `POST /auth/logout`, `/logout-others`, `/logout-all` | Revoca la sesión actual, las demás o todas. |
| `POST /auth/change-password` | Recibe `current_password`, `password1` y `password2`. Guarda la nueva contraseña si ambas entradas coinciden y revoca todas las sesiones. |

Las respuestas de autenticación incluyen `Cache-Control: no-store`. Un error esperado devuelve un `code` estable. Las validaciones de entrada omiten los valores recibidos y los límites responden `429` con `Retry-After`.

### Límites de intentos

| Flujo | Límites predeterminados |
| --- | --- |
| Login | 30 solicitudes por IP en 15 minutos. Desde el quinto fallo de contraseña por cuenta, espera progresiva de 2 a 60 segundos dentro de esa ventana. Los intentos durante la espera conservan el mismo plazo. |
| Registro y solicitudes de OTP | 30 solicitudes por IP por hora en cada grupo. Los reenvíos de verificación y recuperación comparten cuota por correo. La entrega aplica su propia cuota y espera entre envíos. |
| Confirmación de OTP y pruebas MFA | 30 solicitudes por IP en 15 minutos por grupo. Se conservan los límites por cuenta y por código o desafío. Los desafíos desconocidos consumen presupuesto de IP. |
| Configuración y reenvío MFA | 30 solicitudes por IP por hora para iniciar, reenviar o cancelar. Hay límites adicionales por usuario y de entrega. |
| Renovación | 120 solicitudes por IP y 60 renovaciones por sesión en 15 minutos. La detección de reutilización se mantiene. |
| Cambio de contraseña y otras operaciones de cuenta | 30 intentos de cambio por IP y 5 por cuenta en 15 minutos. Las demás escrituras comparten 60 solicitudes por IP en 15 minutos. |
| Conexión en vivo | 30 tickets por usuario por minuto, separados para cliente y evaluador (`REALTIME_TICKET_USER_LIMIT`). No cuenta por IP: varias personas en la misma red no comparten el cupo. |

Cuando hay un proxy inverso, configura `FORWARDED_ALLOW_IPS` con las IP o redes de los proxies que controlas. La API usa la IP de cliente resuelta por Uvicorn. Conserva el acceso al backend restringido al proxy en el despliegue.

## Segundo factor y recuperación

- **Login.** Envía `challenge_token` y `code` a `POST /auth/mfa/verify`. Para MFA por correo puedes reenviar con `POST /auth/mfa/resend`. Si se perdió el autenticador o el acceso al correo, envía `challenge_token` y `recovery_code` a `POST /auth/mfa/recover`.
- **Configurar.** Con Bearer vigente, envía `current_password`, `action: set_method` y `method: email` o `totp` a `POST /auth/mfa/setup`. Si hay un método activo, prueba ese método o un código de recuperación en `/auth/mfa/setup/authorize` antes de recibir el paso del método nuevo.
- **Confirmar.** Envía `setup_token` y `code` a `/auth/mfa/setup/confirm`. Para TOTP, la respuesta anterior trae `provisioning_uri`. Genera el QR en el dispositivo y valida el código del autenticador. El backend emite diez códigos de recuperación visibles una vez y revoca las sesiones.
- **Cancelar, reenviar, regenerar o desactivar.** `/auth/mfa/setup/cancel` y `/auth/mfa/setup/resend` reciben `setup_token`. Para regenerar o desactivar usa `action: recovery` o `action: disable` y prueba el método actual en `/auth/mfa/setup/authorize`. Los administradores de plataforma deben conservar el autenticador TOTP.

Los OTP duran 10 minutos, los desafíos de login 5 minutos y las configuraciones MFA 10 minutos por defecto. El reenvío de un desafío mantiene su vencimiento. Un OTP se consume una vez. Los códigos TOTP se validan con una ventana de 30 segundos y tolerancia de un paso adyacente. PostgreSQL conserva el último paso aceptado para bloquear su reutilización. Los retos, reenvíos y pruebas de código tienen límites persistentes.

## Acceso por empresa y plataforma

- El titular y los miembros activos consultan su empresa con `GET /companies/{id}`. Para invitar, la empresa debe estar aprobada. El `OWNER` puede invitar un `ADMIN` o un `EVALUATOR`. El `ADMIN` puede invitar evaluadores.
- `POST /companies/{id}/invitations` recibe `email` y `role`. El token llega al correo del destinatario y vence a los dos días. Si es su primera vez, la persona se registra con el correo invitado, verifica ese correo con el OTP e inicia sesión. Después envía el token de un solo uso como `invitation_token` a `POST /companies/invitations/accept`. Una cuenta ya verificada puede iniciar sesión y aceptar directamente. Consulta el [contrato de gestión del equipo](company-bookings.md#equipo-de-la-empresa) para listar, reenviar y revocar invitaciones.
- `PATCH /companies/{id}/members/{user_id}` recibe `active`. La suspensión se aplica a esa empresa. Un evaluador invitado sin perfil recibe un perfil pendiente, y el rol independiente se solicita por separado.
- Las revisiones se ejecutan en `PATCH /admin/evaluators/{user_id}/status` y `PATCH /admin/companies/{company_id}/status` con `status: approved`, `rejected` o `suspended`. `PATCH /admin/users/{id}/status` recibe `active`. Suspender una cuenta revoca sus sesiones. Las rutas administrativas requieren sesión web, rol `PLATFORM_ADMIN` y TOTP enrolado. El inicio de sesión requiere un código del autenticador o un código de recuperación de un solo uso.

Tras configurar el correo y aplicar las migraciones, crea el primer administrador mediante:

```bash
python -m app.commands.bootstrap_admin --email admin@tu-dominio.com --name "Administración"
```

El comando solicita la contraseña sin mostrarla, encola la verificación y protege contra un segundo bootstrap. El administrador verifica el correo, entra al portal web para activar TOTP y vuelve a iniciar sesión antes de revisar empresas o evaluadores. Si tenía MFA por correo, puede iniciar sesión para cambiarlo por TOTP. La recuperación de contraseña por correo para administradores está habilitada después de enrolar TOTP.

## Perfil privado del cliente

`GET /api/v1/customer/profile` obtiene los datos del cliente autenticado. Las cuentas existentes pueden consultarlo antes de guardar información adicional. `PUT` actualiza el nombre de la cuenta y los campos opcionales de teléfono y ciudad. Omite `photo` para conservar la foto, envía `null` para quitarla o envía una imagen JPEG, PNG o WebP en Base64. La API valida la imagen y guarda una versión JPEG de hasta 512 píxeles por lado. El teléfono, la ciudad y la foto se devuelven solo en la ruta privada del perfil.

## Configuración y entrega de correo

Configura por entorno `APP_KEY` y `JWT_SECRET`, además de un `OTP_SECRET` aleatorio diferente. Genera `MAIL_ENCRYPTION_KEY` y `TOTP_ENCRYPTION_KEY` como claves Fernet independientes. Completa `SMTP_HOST`, `SMTP_PORT`, `SMTP_FROM` y `SMTP_SECURITY` en el archivo privado del entorno. Usa el puerto que indique el proveedor. Normalmente es `587` para `starttls` o `465` para `ssl`. Cuando el relay requiera autenticación, establece `SMTP_USER` y `SMTP_PASSWORD`. Ejecuta el worker junto con la API:

```bash
alembic upgrade head
python -m app.workers.email_tasks
```

Para enviar por HTTPS, crea y verifica un remitente en [Brevo](https://app.brevo.com/senders/list) y genera una clave para su API. Configura `EMAIL_TRANSPORT=brevo`, `BREVO_API_KEY`, `BREVO_SENDER_EMAIL` con la dirección verificada y `BREVO_SENDER_NAME` con el nombre que verá el destinatario. Estas variables van en el entorno privado de la API y del worker. En Docker Compose, aplica la configuración y levanta ambos procesos con `docker compose --profile email up -d api email-worker`. Para probar con un correo gratuito, Brevo puede mostrar una dirección propia como remitente. Cuando autentiques un dominio de CHEQUEAO en Brevo, registra el nuevo remitente y actualiza `BREVO_SENDER_EMAIL`.

Las contraseñas se almacenan con Argon2id. Los OTP se guardan como HMAC-SHA256 con secreto separado. Los refresh, CSRF y códigos de recuperación se guardan como hashes. Fernet cifra los secretos TOTP y el contenido de correo en la cola. El worker reintenta errores temporales, deja de procesar códigos que ya vencieron o fueron reemplazados y borra el contenido cifrado al entregar o abandonar. Un `202` indica que se aceptó la solicitud para procesamiento. SMTP debe estar configurado para los flujos que envían códigos.

Respalda la clave Fernet de TOTP con acceso restringido. Rotarla requiere recifrar los secretos existentes. Coordina la clave de correo con los mensajes pendientes. Los templates de Git incluyen variables vacías para las credenciales.

## Pruebas

Las pruebas de transportes SMTP levantan un servidor temporal en loopback y validan TLS, autenticación y recepción del mensaje. Se ejecutan con `python -m pytest tests/unit/test_smtp.py`. Las pruebas de integración de los flujos de autenticación usan un PostgreSQL de pruebas, un esquema desechable por caso y un transporte de correo simulado. Usa una base local dedicada en `TEST_DATABASE_URL`.

```bash
TEST_DATABASE_URL='postgresql://localhost/inspeccion_auth_test' python -m pytest
```

Las pruebas incluyen consumo concurrente de OTP, espera progresiva de login, límites con credenciales desconocidas, rotación y reutilización de refresh, atributos de cookies, CSRF, revocación por cambio de contraseña, TOTP obligatorio en administración, recuperación, reintento de correo, permisos entre empresas y ocultación de parámetros SQL en errores.

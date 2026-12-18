# CHEQUEALO · Administración

Panel web de la misma API que usa CHEQUEALO. Por defecto, las operaciones administrativas requieren una cuenta de plataforma con correo verificado y autenticador TOTP. El formulario permite configurar el autenticador si la cuenta administrativa aún no lo tiene.

Si la plataforma todavía no tiene un administrador, crea la primera cuenta con `docker compose exec api python -m app.commands.bootstrap_admin --email <correo-nuevo> --name <nombre>` desde la carpeta del backend en el servidor. El comando pide la contraseña sin guardarla en el historial. La cuenta verifica su correo y activa el autenticador desde el panel.

## Desarrollo local

Desde `admin`, ejecuta `npm ci` y `npm run dev`. El destino predeterminado es `http://127.0.0.1:18110`. Para trabajar con producción por SSH, reenvía el puerto de la API con `ssh -NT -L 127.0.0.1:18110:127.0.0.1:8110 <servidor>` y abre `http://localhost:5173`.

El proxy toma la clave de aplicación de `REVVY_APP_KEY` o del `.env` local de `inspeccion_app`. Para una API de desarrollo diferente configura `REVVY_API_TARGET` y `REVVY_UPSTREAM_ORIGIN` en el entorno del proceso. Usa un destino HTTPS o un puerto local reenviado por SSH. El proxy valida el origen del navegador e inyecta la clave.

## Producción

Aplica `alembic upgrade head` y despliega la API del mismo commit. El Compose de este directorio conecta el panel a la red de la API y escucha en `127.0.0.1:18112` del servidor. Pasa la clave de aplicación al proceso de Compose como `REVVY_APP_KEY`. Nunca se incluye en el JavaScript del navegador.

Puedes abrir el panel con `ssh -NT -L 127.0.0.1:18112:127.0.0.1:18112 <servidor>` y acceder a `http://localhost:18112`. El puerto escucha únicamente en la interfaz local del servidor.

Si la API configura `PRIVATE_ADMIN_USER_ID` para una cuenta ya verificada, esa cuenta debe usar el panel por el túnel SSH para toda operación administrativa. La API y el proxy del panel comparten `PRIVATE_ADMIN_GATEWAY_KEY` mediante `/etc/revvy/admin-access.env` con permisos privados. El proxy recibe esa clave desde el archivo del servidor y la añade a sus solicitudes internas. La API sigue comprobando el rol y una sesión web. Para usar Vite con este acceso, configura `REVVY_API_TARGET` y `REVVY_UPSTREAM_ORIGIN` como `http://127.0.0.1:18112` en el entorno local.

## Operación

- **Usuarios y empresas** permite revisar perfiles y cambiar el acceso. Para conceder acceso administrativo a otra cuenta, esta debe estar activa, verificada y tener TOTP.
- **Criterios** configura el mínimo en DOP y la antigüedad de conciliación para retiros del evaluador y liquidaciones simuladas. Los valores iniciales son cero.
- **Pagos** selecciona la pasarela principal para nuevos pagos de prueba y activa las opciones Sandbox. En el mismo panel puedes aprobar liquidaciones de prueba y registrar una referencia ficticia de transferencia. El registro queda fuera del saldo retirable.
- **Módulos** controla la búsqueda en vivo y las oportunidades nuevas del evaluador, la creación de reservas y la gestión de equipos. Los módulos están habilitados inicialmente. Las reservas y asignaciones que ya existen conservan su acceso.
- **Checklists** publica versiones por tipo de servicio. **Auditoría** lista los eventos registrados por la API.
- **Soporte** permite revisar consultas por estado y responder con el contexto de la cita. El cliente consulta la respuesta desde el detalle de esa misma evaluación.
- **Usuarios → Por verificar** muestra las solicitudes que ya recibieron documentos. Abre **Acciones → Revisar documentos** para consultar la cédula por ambos lados, la licencia y la foto del rostro. La API requiere la migración `0047_evaluator_verification`, una clave Fernet estable en `EVALUATOR_DOCUMENT_ENCRYPTION_KEY` y HTTPS para recibir imágenes. Revisa las fotos desde el panel por HTTPS o mediante el túnel SSH autorizado.

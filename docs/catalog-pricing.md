# Catálogo, locales y cotizaciones

El catálogo ofrece inspecciones programadas. Un proveedor aprobado publica sus tarifas y decide si presta cada servicio **a domicilio**, **en local** o en **ambas modalidades**. Las tarifas se pueden diferenciar por servicio, tipo de vehículo y modalidad.

## Quién puede configurar cada elemento

| Responsable | Configuración |
| --- | --- |
| Administración de plataforma | Mercados, moneda, zona horaria, catálogo, clases de vehículo y políticas de desplazamiento. Requiere sesión web con TOTP configurado. |
| Evaluador independiente aprobado | Perfil comercial propio, locales, cobertura, tarifas y horario. |
| Propietario o administrador de una empresa aprobada | Perfil comercial, locales, cobertura y tarifas de su empresa. |
| Evaluador aprobado de una empresa | Su horario de trabajo dentro de esa empresa y sus ausencias de agenda. |
| Cliente | Consulta del catálogo y creación de cotizaciones propias. |

Las operaciones del catálogo requieren `app-key`. Las operaciones de configuración y cotización requieren también el Bearer vigente. La API comprueba el ámbito del proveedor y la empresa en cada cambio. La base operativa a domicilio queda accesible únicamente para quienes gestionan ese proveedor. El catálogo público muestra las direcciones de los locales publicados. Los enlaces a miniaturas se pueden cargar directamente como imágenes.

La API firma las miniaturas con `OBJECT_STORAGE_ENDPOINT`, `OBJECT_STORAGE_BUCKET`, `OBJECT_STORAGE_ACCESS_KEY` y `OBJECT_STORAGE_SECRET_KEY` del entorno privado. En Docker Compose, elimina las entradas vacías de estas variables en `docker-compose.override.yml` para que el servicio herede los valores de `.env`. Los archivos del catálogo se leen bajo `inspeccion-vehicular/<APP_ENV>/vehicle-catalog/`.

Después de recrear la API, abre un `photo_url` devuelto por el catálogo. La ruta debe redirigir a R2 y devolver una imagen WebP al seguir la redirección. Un `503 VEHICLE_PHOTO_UNAVAILABLE` indica que la API no pudo preparar el enlace firmado.

## Puesta en marcha

1. La administración crea un mercado activo con su zona horaria, moneda y primera política de desplazamiento. Luego crea tipos de inspección y clases de vehículo. La migración instala el esquema.
2. El evaluador o la empresa configura su perfil comercial con un mercado. El perfil permanece vinculado a ese mercado. Puede desactivarse desde su ruta de gestión.
3. Para prestar a domicilio, el proveedor establece una base operativa privada, con coordenadas y distancia máxima por carretera. Para prestar en local, registra el nombre, dirección, coordenadas públicas, horarios, capacidad simultánea y servicios de ese local.
4. El proveedor publica una tarifa para cada combinación que ofrece. Puede indicar una duración específica, o usar la duración del tipo de inspección vigente al guardar la tarifa. Enviar `active: false` permite retirar una tarifa o un local desde su ruta de edición.
5. El evaluador configura su disponibilidad semanal. Cuando trabaja para una empresa, declara el horario correspondiente a esa membresía. Las ausencias se aplican en su agenda global y afectan a ambos canales.

Los horarios usan la zona IANA del mercado. Cada franja usa `weekday` de 0 para lunes a 6 para domingo y minutos desde medianoche en `start_minute` y `end_minute`. Por ejemplo, una franja con `weekday: 0`, `start_minute: 480` y `end_minute: 1080` abre el lunes de 08:00 a 18:00. El intervalo completo de la inspección debe caber en una franja. Los límites de los intervalos son inclusivos al inicio y exclusivos al final.

## Consultar y administrar el catálogo

Todas las rutas usan el prefijo `/api/v1`.

| Ruta | Operación |
| --- | --- |
| `GET /markets`, `GET /service-types`, `GET /vehicle-classes` | Consultar el catálogo activo. |
| `GET /vehicle-models?q={texto}&after={id}&limit={n}` | Buscar marcas y modelos con su categoría y `photo_url` paginada. |
| `GET /vehicle-models/photos/{collection}/{file}` | Abrir una miniatura del catálogo mediante un enlace firmado a R2. |
| `GET /admin/markets`, `GET /admin/service-types`, `GET /admin/vehicle-classes` | Consultar el catálogo completo desde administración. |
| `POST /admin/markets/{country}/{code}`, `PUT /admin/markets/{market_id}` | Crear o actualizar un mercado. |
| `PUT /admin/markets/{market_id}/travel-policy`, `GET /admin/markets/{market_id}/travel-policies` | Configurar y consultar versiones de la política de desplazamiento. |
| `PUT /admin/service-types/{code}`, `PUT /admin/vehicle-classes/{code}` | Dar de alta, actualizar o desactivar entradas del catálogo. |
| `GET` y `PUT /me/provider` | Consultar o configurar el proveedor independiente. |
| `GET` y `PUT /companies/{company_id}/provider` | Consultar o configurar el proveedor de una empresa. |
| `GET /providers?market_id={id}`, `GET /providers/{id}` | Consultar proveedores publicados. |
| `GET`, `PUT` y `DELETE /providers/{id}/coverage` | Gestionar la base privada y distancia máxima a domicilio. |
| `GET` y `POST /providers/{id}/centers` | Consultar locales publicados y registrar un local. |
| `GET /providers/{id}/management/centers`, `PUT /providers/{id}/centers/{center_id}` | Gestionar locales propios, incluidos los inactivos. |
| `GET /providers/{id}/rates`, `GET /providers/{id}/management/rates` | Consultar tarifas publicadas o tarifas propias. |
| `PUT /providers/{id}/rates/{service_type_id}/{vehicle_class_id}/{modality}` | Guardar precio base, duración opcional y estado de publicación. |
| `GET /providers/{id}/management/rates/{rate_id}/versions` | Leer el historial de una tarifa propia. |
| `GET` y `PUT /me/availability` | Consultar y cambiar disponibilidad para el canal independiente o una empresa. |
| `GET /me/calendar`, `POST /me/calendar-blocks`, `DELETE /me/calendar-blocks/{id}` | Consultar la agenda y crear o cancelar ausencias propias. |

Los listados de catálogo y recursos del proveedor admiten `after` y `limit`. Los historiales de tarifas y políticas usan `before_version` y `limit`. Los endpoints públicos de tarifas muestran las modalidades activas con cobertura configurada o un local activo que ofrezca el servicio correspondiente.

## Fotos del catálogo de vehículos

`vehicle_models.photo_key` guarda la clave del objeto R2 de cada modelo. La API devuelve `photo_url` como ruta relativa a la base `/api/v1`. Si la fila todavía no tiene foto, devuelve `null`.

Aplica `alembic upgrade head` y configura R2 para el entorno correspondiente. Conserva los archivos fuente fuera de Git. Ejecuta el publicador con uno o varios argumentos `--model MARCA MODELO ARCHIVO` y `--category CÓDIGO ARCHIVO`.

```bash
python -m app.commands.publish_vehicle_photos --model Mazda CX-9 /ruta/cx9.png --category suv /ruta/suv.webp
```

El comando convierte las imágenes a WebP, conserva la transparencia y guarda las claves después de completar las cargas. Una foto de categoría se asigna a las filas de esa carrocería que todavía no tienen una foto específica. Repite la misma importación para publicar en otro entorno o para aplicar las imágenes de categoría a modelos recién incorporados. El bucket permanece privado y el endpoint de imágenes firma enlaces únicamente para el prefijo de fotos del catálogo.

## Cotizar una inspección

Llama a `POST /quotes` con `provider_id`, `service_type_id`, `vehicle_class_id`, `starts_at` en ISO 8601 con offset y `modality`:

- **En local** (`center`), envía `center_id`. El backend verifica que el proveedor tenga una tarifa activa para esa combinación, que el local ofrezca el servicio, que tenga cupo y que haya un evaluador disponible para todo el intervalo. El recargo por desplazamiento es cero.
- **A domicilio** (`home`), envía `destination.latitude` y `destination.longitude`. El cliente puede elegir la dirección en el mapa. La API usa las coordenadas de ese punto y calcula la ruta desde la base privada del proveedor. Comprueba la cobertura y la agenda.

La cotización se guarda con su vigencia, moneda y versiones exactas de tarifa y política. En local, también conserva una copia de la dirección y coordenadas publicadas al cotizar. El importe base y los demás conceptos se expresan en **unidades monetarias menores**. El recargo se calcula sobre los metros de ruta que exceden los incluidos y se redondea al entero más cercano. La política del mercado puede aplicar impuestos configurados en puntos básicos al precio base más desplazamiento. Cualquier cambio posterior conserva el importe de las cotizaciones ya emitidas.

El propietario de una cotización puede consultar la copia guardada en `GET /quotes/{id}`. La cotización informa disponibilidad al momento del cálculo. Para contratar una empresa y confirmar el horario, utiliza el flujo de solicitud y asignación. [Reservas programadas con empresa](company-bookings.md)

## Estimado para evaluadores independientes

`POST /price-estimates` recibe `market_id`, servicio, categoría, fecha y modalidad. Para domicilio recibe el mismo punto de destino que una cotización. Para local busca centros publicados en el mercado. Limita el número de candidatos, cuenta una observación por proveedor y devuelve un rango en la moneda del mercado. Cuando la muestra elegible queda por debajo del mínimo configurado, devuelve `insufficient_samples` con los montos en `null`.

## Configuración y pruebas

Completa `MAPS_API_KEY` en el entorno privado para calcular rutas a domicilio. La clave se usa en el servidor con Google Routes API. Las cotizaciones en local funcionan con el catálogo, capacidad y agenda en PostgreSQL. [Google Routes API](https://developers.google.com/maps/documentation/routes/compute_route_directions)

La migración `0003_catalog_pricing` instala las tablas y usa la extensión PostgreSQL `btree_gist` para impedir solapamientos en la agenda global del evaluador. Usa un rol habilitado para migraciones. La API limita cotizaciones y estimados por IP y cuenta, y acota el número de rutas por estimado.

Las pruebas de catálogo usan PostgreSQL temporal y simulan la API externa de mapas. Cubren ambas modalidades, permisos entre proveedores, cupo del local, ausencias, cálculo de importes, historial, estimado e integridad de la cotización. Las pruebas del adaptador verifican su contrato HTTP con un transporte simulado.

```bash
TEST_DATABASE_URL='postgresql://localhost/inspeccion_catalog_test' \
  python -m pytest tests/integration/test_catalog_pricing.py tests/unit/test_maps.py
```

## Perfil público del proveedor

La ruta `GET /api/v1/providers/{provider_id}/profile` muestra el total de inspecciones completadas con ese proveedor, los años de experiencia declarados, los idiomas de atención y las capacidades técnicas reconocidas por Chequeao. Los idiomas y la experiencia se editan en Información pública del evaluador.

Cada centro puede tener indicaciones públicas de llegada separadas de las que recibe un cliente con reserva. El gestor puede guardar o quitar el texto público mediante `PATCH /api/v1/providers/{provider_id}/centers/{center_id}/public-directions`. Envía `public_entrance_instructions` como texto o como `null` para retirarlo.

El perfil devuelve hasta cinco comentarios recientes que sus autores han elegido publicar. Cada reseña pública contiene estrellas, fecha y comentario. El cliente puede cambiar la visibilidad desde la calificación de su cita. Los comentarios existentes comienzan en privado.

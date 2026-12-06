# Textos de los recordatorios de publicidad

En **Mensajes → Configuración → Publicidad** se editan los tres recordatorios,
junto con sus tiempos actuales. Los textos son comunes a todas las ciudades del
negocio; no modifican el contenido de las publicidades del catálogo.

Los botones Fecha, Hora, Valor y Enlace del grupo insertan `{dia}`, `{hora}`,
`{valor}` y `{enlace}`. El bot sustituye estos marcadores con los datos del curso
al programar las tareas. La vista previa usa datos de ejemplo, no datos de un
cliente. Se permiten textos sin variables, emojis y saltos de línea, con un
máximo de 2.000 caracteres por recordatorio. No se admiten otros marcadores.

Al guardar se validan todos los campos y se escriben en una sola transacción.
Un error de validación conserva lo escrito y señala el campo correspondiente.
Las solicitudes anteriores que omitan los textos mantienen los guardados.

## Compatibilidad

La migración `035_textos_recordatorios_publicidad.sql` solo añade tres columnas
opcionales en `proyecto_tiempos_mensajes`. No modifica publicidades, tiempos ni
colas de Celery. Los campos sin personalizar utilizan exactamente los textos
originales, tanto para negocios existentes como para nuevos.

Los cambios afectan únicamente a recordatorios programados después de guardar:
cada tarea conserva su copia del mensaje final y su hora. No cambia la lógica
que cancela los dos primeros recordatorios al responder el cliente, conserva
el tercero y cancela todos al entrar al grupo. Tampoco cambia el horario
permitido ni la separación de envíos.

## Despliegue

Actualizar el código e iniciar el dashboard para aplicar la migración automática.
Después reiniciar los servicios del bot (incluido el worker de Celery) con la
nueva versión. No purgar Redis ni las tareas pendientes. No hay nuevas
dependencias ni cambios en Docker Compose.

Si el bot se inicia antes de la migración, utiliza los textos originales como
respaldo y registra el error de lectura. Para revertir el código se pueden dejar
las columnas nuevas en la base: la versión anterior no las utiliza.

## Activación de la atención conversacional

La migración `042_modo_publicidad.sql` deja `escuela-de-manejo` en modo
`clasica`. El valor por defecto de los demás perfiles y de los perfiles nuevos
es `desactivada`. Después de aplicar la migración, actualizar el webhook y
Celery con la misma versión antes de cambiar el modo. Con un contacto de prueba,
verificar la secuencia, una consulta, el aplazamiento de un recordatorio, la
bienvenida y la derivación.

En el modo conversacional, responder a un recordatorio abre el turno del agente.
La respuesta por sí sola no crea un reporte. Los recordatorios se aplazan cuando
hay una respuesta pendiente o cuando han pasado menos de 30 minutos desde el
último envío del negocio. El ingreso al grupo cancela los recordatorios de la
campaña y conserva la bienvenida y la atención de consultas.

Para activar solo la escuela y liberar sus pausas automáticas anteriores,
ejecutar la siguiente transacción en la base de datos del despliegue.

```sql
BEGIN;

WITH proyecto_activado AS (
    UPDATE clientes_whatsapp
    SET modo_publicidad = 'conversacional'
    WHERE slug = 'escuela-de-manejo' AND activo AND modo_publicidad <> 'conversacional'
    RETURNING id
)
DELETE FROM users_blocked AS bloqueo
USING proyecto_activado AS proyecto
WHERE bloqueo.proyecto_id = proyecto.id
  AND bloqueo.user_id LIKE 'whatsapp:%'
  AND (
      bloqueo.reason IN ('Flujo de publicidad', 'Ingreso a grupo')
      OR bloqueo.reason LIKE 'Falta el enlace del grupo en el mensaje %'
      OR bloqueo.reason LIKE 'Falta informacion para programar publicidad. Datos extraidos:%'
  );

SELECT slug, modo_publicidad
FROM clientes_whatsapp
WHERE slug = 'escuela-de-manejo';

COMMIT;
```

Para revertir, cambiar el modo del mismo perfil a `clasica` para las campañas
que se inicien a continuación, o a `desactivada` para suspender la publicidad.
Las conversaciones que estaban activas conservan su historial. La detección
de ingreso usa los mismos eventos de WhatsApp y el contexto previo de campaña.

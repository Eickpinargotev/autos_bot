SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '4min';

CREATE TABLE IF NOT EXISTS whatsapp_identidades (
    proyecto_id INTEGER NOT NULL REFERENCES clientes_whatsapp(id) ON DELETE CASCADE,
    lid VARCHAR(15) NOT NULL CHECK (lid ~ '^[0-9]{5,15}$'),
    telefono VARCHAR(15) NOT NULL CHECK (telefono ~ '^[0-9]{7,15}$'),
    ambiguo BOOLEAN NOT NULL DEFAULT FALSE,
    PRIMARY KEY (proyecto_id, lid),
    CHECK (lid <> telefono)
);

-- Registro de los IDs movidos y su ubicación original.
CREATE TABLE IF NOT EXISTS whatsapp_historial_reubicado (
    mensaje_id BIGINT PRIMARY KEY,
    proyecto_id INTEGER NOT NULL,
    lid VARCHAR(15) NOT NULL,
    telefono VARCHAR(15) NOT NULL
);

-- Solo las entradas personales identifican al cliente tanto por LID como por
-- teléfono. En una salida senderPn puede identificar al negocio.
CREATE OR REPLACE FUNCTION whatsapp_identidad_entrante(payload JSONB)
RETURNS TABLE(lid TEXT, telefono TEXT)
LANGUAGE sql IMMUTABLE AS $$
    WITH datos AS (
        SELECT COALESCE(payload #> '{data,messages,0}', payload #> '{data,messages}',
                        payload #> '{data,message}') AS mensaje
    ), claves AS (
        SELECT mensaje->'key' AS clave, mensaje FROM datos
    ), identificadores AS (
        SELECT split_part(clave->>'remoteJid', '@', 1) AS lid,
               ltrim(split_part(COALESCE(NULLIF(clave->>'cleanedSenderPn', ''),
                      clave->>'senderPn'), '@', 1), '+') AS telefono
        FROM claves
        WHERE clave->>'remoteJid' ~ '^[0-9]{5,15}@lid$'
          AND clave->>'fromMe' = 'false'
          AND COALESCE(mensaje->>'fromMe', 'false') = 'false'
    )
    SELECT lid, telefono FROM identificadores
    WHERE telefono ~ '^[0-9]{7,15}$' AND lid <> telefono
$$;

CREATE OR REPLACE FUNCTION whatsapp_reconciliar_historial(p_proyecto INTEGER DEFAULT NULL)
RETURNS BIGINT LANGUAGE plpgsql AS $$
DECLARE
    movidos BIGINT;
BEGIN
    -- Serializa esta operación con las escrituras que actualizan el resumen.
    LOCK TABLE conversation_messages IN SHARE ROW EXCLUSIVE MODE;

    WITH evidencia AS (
        SELECT m.proyecto_id, i.lid, min(i.telefono) AS telefono,
               count(DISTINCT i.telefono) > 1 AS ambiguo
        FROM conversation_messages m
        CROSS JOIN LATERAL whatsapp_identidad_entrante(m.entrada::jsonb) i
        WHERE m.canal = 'whatsapp' AND m.event_type = 'provider_webhook'
          AND (p_proyecto IS NULL OR m.proyecto_id = p_proyecto)
        GROUP BY m.proyecto_id, i.lid
    )
    INSERT INTO whatsapp_identidades AS actual (proyecto_id, lid, telefono, ambiguo)
    SELECT proyecto_id, lid, telefono, ambiguo FROM evidencia
    ON CONFLICT (proyecto_id, lid) DO UPDATE SET ambiguo =
        actual.ambiguo OR EXCLUDED.ambiguo OR actual.telefono <> EXCLUDED.telefono;

    CREATE TEMP TABLE whatsapp_movimientos ON COMMIT DROP AS
    SELECT i.proyecto_id, i.lid, i.telefono
    FROM whatsapp_identidades i
    WHERE NOT i.ambiguo AND (p_proyecto IS NULL OR i.proyecto_id = p_proyecto)
      AND NOT EXISTS (
          SELECT 1 FROM whatsapp_identidades destino
          WHERE destino.proyecto_id = i.proyecto_id AND destino.lid = i.telefono
      )
      AND EXISTS (
          SELECT 1 FROM conversation_messages m
          WHERE (m.proyecto_id, m.canal, m.client_id) = (i.proyecto_id, 'whatsapp', i.lid)
      );

    -- Si dos hilos ya tienen la misma entrega visible, no unirlos
    -- automáticamente. El identificador del proveedor permite revisar esa colisión.
    WITH destinos AS MATERIALIZED (
        SELECT DISTINCT proyecto_id, telefono FROM whatsapp_movimientos
    ), identidades AS MATERIALIZED (
        SELECT proyecto_id, telefono, telefono AS client_id FROM destinos
        UNION
        SELECT i.proyecto_id, i.telefono, i.lid FROM whatsapp_identidades i
        JOIN destinos d USING (proyecto_id, telefono)
        WHERE NOT i.ambiguo
    ), colisiones AS (
        SELECT i.proyecto_id, i.telefono, m.direction, m.correlation_id,
               array_agg(DISTINCT i.client_id) AS clientes
        FROM identidades i JOIN conversation_messages m
          ON (m.proyecto_id, m.canal, m.client_id) = (i.proyecto_id, 'whatsapp', i.client_id)
        WHERE m.direction IN ('inbound', 'outbound') AND m.correlation_id <> ''
        GROUP BY i.proyecto_id, i.telefono, m.direction, m.correlation_id
        HAVING count(DISTINCT i.client_id) > 1
    )
    DELETE FROM whatsapp_movimientos a USING colisiones c
    WHERE (a.proyecto_id, a.telefono) = (c.proyecto_id, c.telefono)
      AND a.lid = ANY(c.clientes);

    INSERT INTO whatsapp_historial_reubicado (mensaje_id, proyecto_id, lid, telefono)
    SELECT m.id, a.proyecto_id, a.lid, a.telefono
    FROM whatsapp_movimientos a JOIN conversation_messages m
      ON (m.proyecto_id, m.canal, m.client_id) = (a.proyecto_id, 'whatsapp', a.lid)
    ON CONFLICT (mensaje_id) DO NOTHING;

    -- Conserva las filas originales, sus IDs, contenido y fechas. No inserta
    -- mensajes ni vuelve a ejecutar los eventos recibidos.
    UPDATE conversation_messages m SET client_id = a.telefono
    FROM whatsapp_movimientos a
    WHERE (m.proyecto_id, m.canal, m.client_id) = (a.proyecto_id, 'whatsapp', a.lid);
    GET DIAGNOSTICS movidos = ROW_COUNT;

    DELETE FROM conversation_threads t USING whatsapp_movimientos a
    WHERE (t.proyecto_id, t.canal, t.client_id) = (a.proyecto_id, 'whatsapp', a.lid);

    INSERT INTO conversation_threads (
        proyecto_id, client_id, canal, primera_actividad, ultima_actividad,
        ultimo_mensaje_id, nombre, mensajes, eventos, respuestas_bot, respuestas_dueno
    )
    SELECT m.proyecto_id, m.client_id, m.canal, min(m.created_at), max(m.created_at),
        max(m.id), coalesce((array_agg(m.sender_name ORDER BY m.id DESC)
            FILTER (WHERE m.direction = 'inbound' AND m.sender_name <> ''))[1], ''),
        count(*) FILTER (WHERE m.direction <> 'internal'),
        count(*) FILTER (WHERE m.direction = 'internal'),
        count(*) FILTER (WHERE m.direction <> 'internal' AND m.author = 'ia'),
        count(*) FILTER (WHERE m.direction <> 'internal' AND m.author = 'dueño')
    FROM conversation_messages m
    JOIN (SELECT DISTINCT proyecto_id, telefono FROM whatsapp_movimientos) a
      ON (m.proyecto_id, m.canal, m.client_id) = (a.proyecto_id, 'whatsapp', a.telefono)
    GROUP BY m.proyecto_id, m.client_id, m.canal
    ON CONFLICT (proyecto_id, client_id, canal) DO UPDATE SET
        primera_actividad = EXCLUDED.primera_actividad,
        ultima_actividad = EXCLUDED.ultima_actividad,
        ultimo_mensaje_id = EXCLUDED.ultimo_mensaje_id,
        nombre = EXCLUDED.nombre, mensajes = EXCLUDED.mensajes, eventos = EXCLUDED.eventos,
        respuestas_bot = EXCLUDED.respuestas_bot, respuestas_dueno = EXCLUDED.respuestas_dueno;

    DROP TABLE whatsapp_movimientos;
    RETURN movidos;
END
$$;

SELECT whatsapp_reconciliar_historial();

CREATE OR REPLACE FUNCTION whatsapp_resolver_identidad(
    p_proyecto INTEGER, payload JSONB, original TEXT
) RETURNS TEXT LANGUAGE plpgsql AS $$
DECLARE
    resultado TEXT;
BEGIN
    INSERT INTO whatsapp_identidades AS actual (proyecto_id, lid, telefono)
    SELECT p_proyecto, i.lid, i.telefono FROM whatsapp_identidad_entrante(payload) i
    ON CONFLICT (proyecto_id, lid) DO UPDATE SET ambiguo = TRUE
    WHERE NOT actual.ambiguo AND actual.telefono <> EXCLUDED.telefono;

    SELECT i.telefono INTO resultado
    FROM whatsapp_identidades i
    WHERE i.proyecto_id = p_proyecto AND i.lid = original AND NOT i.ambiguo
      AND NOT EXISTS (
          SELECT 1 FROM whatsapp_identidades destino
          WHERE destino.proyecto_id = i.proyecto_id AND destino.lid = i.telefono
      );
    RETURN coalesce(resultado, original);
END
$$;

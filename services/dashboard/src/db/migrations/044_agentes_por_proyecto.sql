ALTER TABLE clientes_whatsapp
    ALTER COLUMN modo_atencion SET DEFAULT 'recepcion_simple',
    ADD COLUMN rag_habilitado BOOLEAN NOT NULL DEFAULT FALSE;

UPDATE clientes_whatsapp SET rag_habilitado = TRUE WHERE modo_atencion = 'especialistas';

CREATE TABLE proyecto_subagentes (
    proyecto_id INTEGER NOT NULL REFERENCES clientes_whatsapp(id) ON DELETE CASCADE,
    tipo VARCHAR(20) NOT NULL,
    nombre VARCHAR(120) NOT NULL,
    activo BOOLEAN NOT NULL DEFAULT TRUE,
    PRIMARY KEY (proyecto_id, tipo),
    CHECK (tipo IN ('general', 'curso_teorico', 'alquiler', 'clases', 'dictamen', 'tramites')
           OR tipo ~ '^sub_[0-9a-f]{12}$')
);

CREATE FUNCTION registrar_subagentes_historicos(p_proyecto_id INTEGER)
RETURNS VOID AS $$
    INSERT INTO proyecto_subagentes (proyecto_id, tipo, nombre)
    SELECT p_proyecto_id, a.tipo, a.nombre
    FROM (VALUES ('general', 'General'), ('curso_teorico', 'Curso teórico'),
        ('alquiler', 'Alquiler'), ('clases', 'Clases prácticas'),
        ('dictamen', 'Dictamen médico'), ('tramites', 'Trámites')) AS a(tipo, nombre)
    ON CONFLICT (proyecto_id, tipo) DO NOTHING;
$$ LANGUAGE SQL;

SELECT registrar_subagentes_historicos(id)
FROM clientes_whatsapp WHERE modo_atencion = 'especialistas';

CREATE FUNCTION inicializar_subagentes_historicos()
RETURNS TRIGGER AS $$
BEGIN
    PERFORM registrar_subagentes_historicos(NEW.id);
    UPDATE clientes_whatsapp SET rag_habilitado = TRUE WHERE id = NEW.id;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER trg_inicializar_subagentes_historicos
AFTER INSERT ON clientes_whatsapp
FOR EACH ROW WHEN (NEW.modo_atencion = 'especialistas')
EXECUTE FUNCTION inicializar_subagentes_historicos();

ALTER TABLE proyecto_instrucciones DROP CONSTRAINT proyecto_instrucciones_tipo_check;
ALTER TABLE proyecto_instrucciones ADD CONSTRAINT proyecto_instrucciones_tipo_check
CHECK (tipo IN ('principal', 'supervisor', 'general', 'curso_teorico', 'alquiler',
               'clases', 'dictamen', 'tramites', 'recordatorio', 'rag')
       OR tipo ~ '^sub_[0-9a-f]{12}$');

CREATE FUNCTION sembrar_capacidades_recepcion(p_proyecto_id INTEGER)
RETURNS VOID AS $$
    INSERT INTO proyecto_instrucciones (proyecto_id, tipo, version, contenido, activa, creado_por)
    SELECT p_proyecto_id, inicial.tipo, 1, inicial.contenido, TRUE, 'sistema'
    FROM (VALUES
        ('rag', replace(prompt_rag_inicial(), 'Eres la recepcionista de una escuela de manejo',
            'Eres parte del equipo de atención del negocio')),
        ('recordatorio', $recordatorio$═══ CUÁNDO NO ENVIAR (send=false) ═══
- No quedó nada realmente pendiente del cliente, o la conversación ya se cerró o se despidió.
- El cliente dijo que lo hará después o dio un plazo propio: respétalo, no lo presiones.
- El último mensaje del cliente muestra molestia o rechazo: un recordatorio empeora.
- Por el contexto, insistir se sentiría invasivo o repetitivo.

═══ CÓMO REDACTARLO (send=true) ═══
- UN solo mensaje corto (máximo 25 palabras) que retome exactamente lo que quedó pendiente, con el estilo de la casa: puede iniciar con "📌 Hola!!!" como los recordatorios existentes.
- Trato de usted SIEMPRE (nunca tutees): "¿pudo…?", "le agradezco…", como los mensajes de la casa.
- Retoma solo lo que ya está pendiente; no ofrezcas cosas nuevas ni cambies la pregunta por otra distinta.
- Personalízalo al punto exacto donde quedó la conversación (el comprobante, el formulario, la ciudad, la respuesta a una pregunta), sin regañar ni culpar.
- No repitas literalmente un recordatorio ya enviado en el historial: varía la forma.
- No inventes datos (precios, enlaces, fechas): solo retoma lo que ya se dijo.
- Máximo una pregunta.$recordatorio$)
    ) AS inicial(tipo, contenido)
    WHERE NOT EXISTS (SELECT 1 FROM proyecto_instrucciones i
        WHERE i.proyecto_id = p_proyecto_id AND i.tipo = inicial.tipo);
$$ LANGUAGE SQL;

SELECT sembrar_capacidades_recepcion(id) FROM clientes_whatsapp WHERE modo_atencion = 'recepcion_simple';

CREATE OR REPLACE FUNCTION inicializar_recepcion_simple()
RETURNS TRIGGER AS $$
BEGIN
    INSERT INTO proyecto_instrucciones (proyecto_id, tipo, version, contenido, activa, creado_por)
    VALUES (NEW.id, 'supervisor', 1,
        'Atiende al cliente en el idioma en que escribe. Responde con claridad y amabilidad y sigue las instrucciones del negocio. Si falta información, pide solo el dato necesario. Evita inventar precios, horarios y condiciones. Deriva a un subagente únicamente cuando las reglas del proyecto indiquen que corresponde.',
        TRUE, 'sistema');
    INSERT INTO proyecto_recordatorios (proyecto_id, habilitado, intervalo_minutos, actualizado_por)
    VALUES (NEW.id, FALSE, 60, 'sistema') ON CONFLICT (proyecto_id) DO NOTHING;
    PERFORM sembrar_capacidades_recepcion(NEW.id);
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

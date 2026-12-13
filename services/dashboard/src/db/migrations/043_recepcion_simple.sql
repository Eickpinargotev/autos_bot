-- El modo histórico conserva su inicialización. Solo cambia el alta explícita.
ALTER TABLE clientes_whatsapp
    ADD COLUMN modo_atencion TEXT NOT NULL DEFAULT 'especialistas'
    CHECK (modo_atencion IN ('especialistas', 'recepcion_simple'));

DROP TRIGGER trg_inicializar_prompts_del_proyecto ON clientes_whatsapp;
CREATE TRIGGER trg_inicializar_prompts_del_proyecto
AFTER INSERT ON clientes_whatsapp
FOR EACH ROW WHEN (NEW.modo_atencion = 'especialistas')
EXECUTE FUNCTION inicializar_prompts_del_proyecto();

CREATE FUNCTION inicializar_recepcion_simple()
RETURNS TRIGGER AS $$
BEGIN
    INSERT INTO proyecto_instrucciones
        (proyecto_id, tipo, version, contenido, activa, creado_por)
    VALUES (NEW.id, 'supervisor', 1, format(
        'Eres la recepción de %s. Responde en español de forma breve, amable y profesional. Si la persona quiere agendar, pregunta qué servicio necesita y qué día prefiere. Si te faltan datos, indica que el equipo de la clínica puede confirmarlos. Evita inventar precios o disponibilidad, confirmar citas o dar diagnósticos y tratamientos.', NEW.nombre), TRUE, 'sistema');
    INSERT INTO proyecto_recordatorios
        (proyecto_id, habilitado, intervalo_minutos, actualizado_por)
    VALUES (NEW.id, FALSE, 60, 'sistema')
    ON CONFLICT (proyecto_id) DO NOTHING;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER trg_inicializar_recepcion_simple
AFTER INSERT ON clientes_whatsapp
FOR EACH ROW WHEN (NEW.modo_atencion = 'recepcion_simple')
EXECUTE FUNCTION inicializar_recepcion_simple();

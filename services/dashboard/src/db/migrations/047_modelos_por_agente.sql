CREATE TABLE opciones_modelo_agente (
    familia TEXT NOT NULL CHECK (familia IN ('agente', 'auxiliar')),
    modelo TEXT NOT NULL,
    esfuerzos TEXT[] NOT NULL,
    PRIMARY KEY (familia, modelo)
);

INSERT INTO opciones_modelo_agente (familia, modelo, esfuerzos) VALUES
    ('agente', 'gpt-6.1-sol', ARRAY['low', 'medium', 'high', 'xhigh', 'max']),
    ('agente', 'gpt-5.4-mini', ARRAY['none', 'low', 'medium', 'high', 'xhigh']),
    ('auxiliar', 'gpt-5.4-mini', ARRAY['none', 'low', 'medium', 'high', 'xhigh']),
    ('auxiliar', 'gpt-6.1-terra', ARRAY['none']);

CREATE TABLE proyecto_modelos_agente (
    proyecto_id INTEGER NOT NULL REFERENCES clientes_whatsapp(id) ON DELETE CASCADE,
    tipo VARCHAR(20) NOT NULL,
    familia TEXT GENERATED ALWAYS AS (
        CASE WHEN tipo IN ('rag', 'recordatorio') THEN 'auxiliar' ELSE 'agente' END
    ) STORED,
    modelo TEXT NOT NULL,
    esfuerzo TEXT NOT NULL,
    PRIMARY KEY (proyecto_id, tipo),
    FOREIGN KEY (familia, modelo) REFERENCES opciones_modelo_agente (familia, modelo)
);

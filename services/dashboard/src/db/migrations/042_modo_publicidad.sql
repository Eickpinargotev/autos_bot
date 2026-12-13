ALTER TABLE clientes_whatsapp
    ADD COLUMN modo_publicidad TEXT NOT NULL DEFAULT 'desactivada'
    CHECK (modo_publicidad IN ('desactivada', 'clasica', 'conversacional'));

UPDATE clientes_whatsapp
SET modo_publicidad = 'clasica'
WHERE slug = 'escuela-de-manejo';

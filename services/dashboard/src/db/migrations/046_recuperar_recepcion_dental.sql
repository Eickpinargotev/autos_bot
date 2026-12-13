-- El nombre estable del proyecto proviene del alta original de Clínica Dental.
-- Solo corrige instalaciones que aún conservan el perfil histórico incorrecto.
UPDATE clientes_whatsapp
SET modo_atencion = 'recepcion_simple', rag_habilitado = FALSE
WHERE slug = 'clinica-dental' AND modo_atencion = 'especialistas';

SELECT sembrar_capacidades_recepcion(id)
FROM clientes_whatsapp WHERE slug = 'clinica-dental';

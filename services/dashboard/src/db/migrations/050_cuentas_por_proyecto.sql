ALTER TABLE dashboard_usuarios
    ADD COLUMN proyecto_id INTEGER REFERENCES clientes_whatsapp(id) ON DELETE SET NULL,
    ADD CONSTRAINT dashboard_usuarios_proyecto_solo_cliente
        CHECK (proyecto_id IS NULL OR rol = 'cliente');

UPDATE dashboard_usuarios u
SET proyecto_id = c.id
FROM clientes_whatsapp c
WHERE c.usuario_id = u.id AND u.rol = 'cliente';

CREATE INDEX idx_dashboard_usuarios_proyecto ON dashboard_usuarios(proyecto_id)
    WHERE proyecto_id IS NOT NULL;

ALTER TABLE clientes_whatsapp DROP COLUMN usuario_id;

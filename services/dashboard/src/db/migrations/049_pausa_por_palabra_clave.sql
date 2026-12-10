ALTER TABLE palabras_clave
    ADD COLUMN pausa_horas INTEGER CHECK (pausa_horas IS NULL OR pausa_horas >= 24);

UPDATE palabras_clave SET pausa_horas = 24 WHERE lower(btrim(palabra)) = 'tareas';

ALTER TABLE palabras_clave ALTER COLUMN pausa_horas SET DEFAULT 24;

-- blocked_at conserva la fecha de inserción. Una renovación demostrable
-- viene del último cambio auditado de la misma fila, no de una observación.
WITH pausas_tareas AS (
    SELECT b.proyecto_id, b.user_id, COALESCE(
        (
            SELECT a.occurred_at AT TIME ZONE 'UTC'
            FROM conversation_audit a
            WHERE a.proyecto_id = b.proyecto_id
              AND a.canal = CASE WHEN strpos(b.user_id, ':') > 0 THEN split_part(b.user_id, ':', 1) ELSE 'telegram' END
              AND a.client_id = CASE WHEN strpos(b.user_id, ':') > 0 THEN split_part(b.user_id, ':', 2) ELSE b.user_id END
              AND a.event_type IN ('block_created', 'block_updated')
              AND a.metadata->>'block_kind' = 'temporary'
              AND a.metadata->'after'->>'reason_code' = 'keyword'
              AND a.metadata->'after'->>'expires_at' IS NULL
              AND (a.metadata->'after'->>'stored_initial_at')::timestamptz = b.blocked_at AT TIME ZONE 'UTC'
            ORDER BY a.id DESC
            LIMIT 1
        ),
        CURRENT_TIMESTAMP AT TIME ZONE 'UTC'
    ) AS inicio
    FROM users_blocked b
    WHERE lower(b.reason) = 'flujo keyword tareas' AND b.expires_at IS NULL
)
UPDATE users_blocked b
SET expires_at = p.inicio + INTERVAL '24 hours'
FROM pausas_tareas p
WHERE b.proyecto_id = p.proyecto_id AND b.user_id = p.user_id
  AND lower(b.reason) = 'flujo keyword tareas' AND b.expires_at IS NULL;

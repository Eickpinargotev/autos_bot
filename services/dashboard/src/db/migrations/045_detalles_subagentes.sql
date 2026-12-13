-- Los perfiles existentes conservan la fecha de su prompt cuando esté disponible.
ALTER TABLE proyecto_subagentes
    ADD COLUMN descripcion VARCHAR(240),
    ADD COLUMN actualizado_en TIMESTAMPTZ;

ALTER TABLE proyecto_subagentes
    ALTER COLUMN actualizado_en SET DEFAULT NOW();

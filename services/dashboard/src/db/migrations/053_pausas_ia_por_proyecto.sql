ALTER TABLE clientes_whatsapp
    ADD COLUMN pausa_intervencion_horas INTEGER NOT NULL DEFAULT 288
        CHECK (pausa_intervencion_horas BETWEEN 1 AND 87600),
    ADD COLUMN pausa_reporte_horas INTEGER NOT NULL DEFAULT 288
        CHECK (pausa_reporte_horas BETWEEN 1 AND 87600);

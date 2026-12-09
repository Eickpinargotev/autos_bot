ALTER TABLE clientes_whatsapp
    ADD COLUMN buffer_segundos INTEGER
    CHECK (buffer_segundos BETWEEN 1 AND 60);

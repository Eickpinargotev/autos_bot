-- Modelos GPT de texto que admiten la salida requerida por cada función.
-- Fuente: fichas de modelos y calendario de retiros de la API de OpenAI.
ALTER TABLE opciones_modelo_agente ADD COLUMN retiro DATE;
ALTER TABLE proyecto_modelos_agente ALTER COLUMN modelo DROP NOT NULL;

WITH catalogo(modelo, niveles, admite_json, retiro, entrada, cache, salida) AS (
    VALUES
      ('gpt-4.1',       '{none}',                            TRUE, '2027-01-14'::date, 2.00, 0.50, 8.00),
      ('gpt-4.1-mini',  '{none}',                            TRUE, '2027-01-14'::date, 0.40, 0.10, 1.60),
      ('gpt-5.1',       '{none,low,medium,high}',            TRUE, '2027-04-01'::date, 1.25, 0.125, 10.00),
      ('gpt-5.2',       '{none,low,medium,high,xhigh}',      TRUE, NULL, 1.75, 0.175, 14.00),
      ('gpt-5.2-pro',   '{medium,high,xhigh}',               FALSE, NULL, 21.00, 0, 168.00),
      ('gpt-5.4',       '{none,low,medium,high,xhigh}',      TRUE, NULL, 2.50, 0.25, 15.00),
      ('gpt-5.4-mini',  '{none,low,medium,high,xhigh}',      TRUE, NULL, 0.75, 0.075, 4.50),
      ('gpt-5.4-nano',  '{none,low,medium,high,xhigh}',      TRUE, '2027-04-01'::date, 0.20, 0.02, 1.25),
      ('gpt-5.4-pro',   '{medium,high,xhigh}',               FALSE, NULL, 30.00, 0, 180.00),
      ('gpt-5.5',       '{none,low,medium,high,xhigh}',      TRUE, NULL, 5.00, 0.50, 30.00),
      ('gpt-5.5-pro',   '{medium,high,xhigh}',               TRUE, NULL, 30.00, 0, 180.00),
      ('gpt-5.6-luna',  '{none,low,medium,high,xhigh,max}',  TRUE, NULL, 0.20, 0.02, 1.20),
      ('gpt-5.6-terra', '{none,low,medium,high,xhigh,max}',  TRUE, NULL, 2.00, 0.20, 12.00),
      ('gpt-5.6-sol',   '{none,low,medium,high,xhigh,max}',  TRUE, NULL, 5.00, 0.50, 30.00),
      ('gpt-6-luna',    '{none,low,medium,high,xhigh,max}',  TRUE, NULL, 0.10, 0.01, 0.50),
      ('gpt-6-sol',     '{none,low,medium,high,xhigh,max}',  TRUE, NULL, 2.00, 0.20, 10.00),
      ('gpt-6-astra',   '{low,medium,high,xhigh,max}',       TRUE, NULL, 10.00, 1.00, 50.00),
      ('gpt-6.1-terra', '{none,low,medium,high,xhigh,max}',  TRUE, NULL, 1.00, 0.05, 5.00),
      ('gpt-6.1-sol',   '{low,medium,high,xhigh,max}',       TRUE, NULL, 2.00, 0.10, 10.00),
      ('gpt-6.2-sol',   '{low,medium,high,xhigh,max}',       TRUE, NULL, 2.00, 0.10, 10.00),
      ('gpt-6.2-astra', '{low,medium,high,xhigh,max}',       TRUE, NULL, 8.00, 0.40, 40.00)
), opciones AS (
    INSERT INTO opciones_modelo_agente (familia, modelo, esfuerzos, retiro)
    SELECT familia, modelo, niveles::text[], retiro
    FROM catalogo
    CROSS JOIN (VALUES ('agente'), ('auxiliar')) AS tipos(familia)
    WHERE familia = 'agente' OR admite_json
    ON CONFLICT (familia, modelo) DO UPDATE
       SET esfuerzos = EXCLUDED.esfuerzos, retiro = EXCLUDED.retiro
)
INSERT INTO precios_modelo (modelo, precio_input_usd_1m, precio_cached_input_usd_1m,
                           precio_output_usd_1m, precio_audio_usd_minuto, nota)
SELECT modelo, entrada, cache, salida, 0, 'Tarifa estándar de OpenAI al ampliar el selector.'
FROM catalogo c
WHERE NOT EXISTS (SELECT 1 FROM precios_modelo p WHERE p.modelo = c.modelo);

-- Proyecta los eventos conservados en el log. No modifica los mensajes originales.
CREATE FUNCTION whatsapp_mensaje_webhook(payload jsonb) RETURNS jsonb
LANGUAGE sql IMMUTABLE AS $$
    SELECT COALESCE(payload #> '{data,messages,0}', payload #> '{data,messages}',
                    payload #> '{data,message}', payload->'data');
$$;

CREATE FUNCTION whatsapp_evento_mensaje(mensaje jsonb)
RETURNS TABLE(tipo text, objetivo text, contenido text, momento text)
LANGUAGE sql IMMUTABLE AS $$
    WITH partes AS (
        SELECT mensaje #> '{message,protocolMessage}' AS protocolo,
               mensaje #> '{message,reactionMessage}' AS reaccion
    )
    SELECT CASE
             WHEN protocolo->>'type' IN ('14', 'MESSAGE_EDIT') THEN 'edicion'
             WHEN protocolo->>'type' IN ('0', 'REVOKE') THEN 'eliminacion'
             WHEN reaccion IS NOT NULL THEN 'reaccion'
             WHEN (mensaje->'message') ? 'secretEncryptedMessage' THEN 'cifrado'
             WHEN (mensaje->'message') ? 'albumMessage' THEN 'album'
           END,
           CASE WHEN reaccion IS NOT NULL THEN reaccion #>> '{key,id}'
                ELSE protocolo #>> '{key,id}' END,
           CASE WHEN reaccion IS NOT NULL THEN reaccion->>'text'
                ELSE COALESCE(protocolo #>> '{editedMessage,conversation}',
                              protocolo #>> '{editedMessage,extendedTextMessage,text}') END,
           COALESCE(protocolo->>'timestampMs', reaccion->>'senderTimestampMs')
    FROM partes;
$$;

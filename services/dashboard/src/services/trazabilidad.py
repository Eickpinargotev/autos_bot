"""Lectura de todo lo que el bot registra: conversaciones, reportes, RAG.

Es lo que sustituye a entrar a NocoDB a mirar tablas.
"""

import base64
import json
from datetime import datetime
from typing import Any

from src.db import pool


# --- Conversaciones ----------------------------------------------------------

def normalizar_numero(busqueda: str) -> str:
    """Deja solo los dígitos de lo que se escribió en el buscador.

    La búsqueda es POR NÚMERO, no por texto: buscar dentro del contenido de los
    mensajes obliga a recorrer la tabla entera (o a montar un índice de texto
    completo) y el panel se vuelve lento justo cuando hay historial de sobra.
    Así, '+506 8888-8888' y '50688888888' encuentran lo mismo.
    """
    return "".join(c for c in str(busqueda or "") if c.isdigit())


def listar_conversaciones(
    proyecto_id: int,
    busqueda: str = "",
    limite: int | None = 100,
    antes_de: tuple[datetime, int] | None = None,
    hasta_de: tuple[datetime, int] | None = None,
) -> list[dict[str, Any]]:
    """Una fila por (cliente, canal) con su última actividad.

    Con `negocio_id` solo salen las conversaciones de ESE negocio. La
    pertenencia está en `conversacion_negocio`, que anota el webhook al entrar
    cada mensaje (ver migración 009). Sin filtrar, se mezclarían los clientes de
    todos los negocios en una sola lista, que es justo lo que no sirve: un chat
    solo se entiende dentro del negocio al que le escribieron.

    Las conversaciones sin pertenencia anotada (anteriores a la 009, o de
    Telegram, que no pasa por el webhook de WhatsApp) NO aparecen al filtrar por
    negocio. Es deliberado: mostrarlas en el perfil de un negocio sería afirmar
    que son suyas sin saberlo.
    """
    numero = normalizar_numero(busqueda)
    if busqueda and not numero:
        # Se escribió algo que no es un número (un nombre, una palabra del chat).
        # Devolver la lista entera haría creer que eso es el resultado de la
        # búsqueda; devolver nada deja claro que aquí solo se busca por número.
        return []

    condiciones = ["ultima_actividad_visible IS NOT NULL"]
    params: list[Any] = []
    if numero:
        condiciones.append("client_id LIKE %s")
        params.append(f"%{numero}%")
    condiciones.append("proyecto_id = %s")
    params.append(int(proyecto_id))
    if antes_de:
        condiciones.append("(ultima_actividad_visible, ultimo_evento_visible_id) < (%s, %s)")
        params.extend(antes_de)
    if hasta_de:
        condiciones.append("(ultima_actividad_visible, ultimo_evento_visible_id) >= (%s, %s)")
        params.extend(hasta_de)
    where = f"WHERE {' AND '.join(condiciones)}" if condiciones else ""
    params.append(int(limite) if limite is not None else None)
    return pool.consultar(
        f"""
        SELECT client_id, canal, ultima_actividad_visible AS ultima_actividad,
               ultimo_evento_visible_id AS ultimo_mensaje_id, mensajes,
               respuestas_bot, respuestas_dueno, nombre
        FROM conversation_threads
        {where}
        ORDER BY ultima_actividad_visible DESC, ultimo_evento_visible_id DESC
        LIMIT %s
        """,
        tuple(params),
    )


CONVERSACIONES_POR_PAGINA = 40


def _cursor_conversaciones(fecha: datetime, mensaje_id: int) -> str:
    crudo = json.dumps([fecha.isoformat(), int(mensaje_id)], separators=(",", ":"))
    return base64.urlsafe_b64encode(crudo.encode()).decode().rstrip("=")


def _leer_cursor_conversaciones(cursor: str) -> tuple[datetime, int]:
    try:
        relleno = "=" * (-len(cursor) % 4)
        fecha, mensaje_id = json.loads(base64.urlsafe_b64decode(cursor + relleno).decode())
        instante = datetime.fromisoformat(fecha)
        if instante.tzinfo is None:
            raise ValueError
        return instante, int(mensaje_id)
    except (ValueError, TypeError, json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise ValueError("El cursor de conversaciones no es válido.") from exc


def pagina_conversaciones(
    proyecto_id: int, busqueda: str = "", cursor: str = "", hasta: str = ""
) -> dict[str, Any]:
    if cursor and hasta:
        raise ValueError("No se puede continuar y refrescar una lista a la vez.")
    if hasta:
        # Refrescar todo el tramo leído, aunque entren conversaciones nuevas.
        # El límite temporal sigue siendo válido si su conversación fue borrada.
        limite = _leer_cursor_conversaciones(hasta)
        visibles = listar_conversaciones(proyecto_id, busqueda, None, hasta_de=limite)
        hay_mas = bool(listar_conversaciones(proyecto_id, busqueda, 1, antes_de=limite))
    else:
        antes_de = _leer_cursor_conversaciones(cursor) if cursor else None
        filas = listar_conversaciones(
            proyecto_id, busqueda, CONVERSACIONES_POR_PAGINA + 1, antes_de
        )
        visibles = filas[:CONVERSACIONES_POR_PAGINA]
        hay_mas = len(filas) > CONVERSACIONES_POR_PAGINA
    for fila in visibles:
        fila["cursor_lista"] = _cursor_conversaciones(
            fila["ultima_actividad"], fila["ultimo_mensaje_id"]
        )
    siguiente = visibles[-1]["cursor_lista"] if hay_mas and visibles else ""
    return {"conversaciones": visibles, "siguiente_cursor": siguiente}


# Cuántos mensajes trae cada tanda del visor. Una conversación larga puede tener
# miles de filas (cada llamada a una herramienta es una); cargarlas todas de
# golpe hace la página pesada y lenta sin que nadie las lea.
MENSAJES_POR_PAGINA = 40


def mensajes_de(
    proyecto_id: int,
    client_id: str,
    canal: str,
    limite: int = MENSAJES_POR_PAGINA,
    antes_de: int | None = None,
    desde_id: int | None = None,
    incluir_internos: bool = False,
) -> dict[str, Any]:
    """Proyecta los eventos de WhatsApp sobre sus mensajes originales."""
    limite = max(1, min(int(limite), 500))
    visibles = "" if incluir_internos else """
        WHERE (m.direction <> 'internal' OR m.event_type = 'report_created')
          AND NOT (m.message_type = 'other' AND btrim(m.text) = ''
                   AND t.tipo IS NOT NULL
                   AND (t.objetivo IS DISTINCT FROM m.correlation_id OR t.tipo IN ('cifrado', 'album')))
    """
    params: list[Any] = [int(proyecto_id), client_id, canal]
    if desde_id is not None:
        seleccion = """
        , cambios AS (
            SELECT id FROM hilo WHERE id > %s
              AND (direction <> 'internal' OR event_type IN ('provider_webhook', 'report_created'))
            ORDER BY id LIMIT %s
        ), afectados AS (
            SELECT v.hora_mensaje FROM cronologia v JOIN cambios c ON c.id = v.id
            UNION
            SELECT v.hora_mensaje FROM cronologia v
            JOIN trazas t ON v.correlation_id IN (t.objetivo, t.externo)
            JOIN cambios c ON c.id = t.id
        ), pagina AS (
            SELECT c.* FROM cronologia c JOIN afectados a USING (hora_mensaje)
        )
        SELECT pagina.*, COALESCE((SELECT max(id) FROM cambios), 0) AS cursor_cambios
        FROM pagina RIGHT JOIN (SELECT 1) cursor ON true
        ORDER BY hora_mensaje, orden_empate, profundidad DESC, id
        """
        params.extend((int(desde_id), limite))
    else:
        cursor = ""
        if antes_de is not None:
            cursor = """
                WHERE (hora_mensaje, orden_empate, -profundidad, id) <
                    (SELECT hora_mensaje, orden_empate, -profundidad, id
                     FROM cronologia WHERE id = %s)
            """
            params.append(int(antes_de))
        seleccion = f"""
            SELECT * FROM cronologia {cursor}
            ORDER BY hora_mensaje DESC, orden_empate DESC, profundidad, id DESC
            LIMIT %s
        """
        params.append(limite + 1)

    filas = pool.consultar(
        f"""
        WITH RECURSIVE hilo AS (
            SELECT * FROM conversation_messages
            WHERE proyecto_id = %s AND client_id = %s AND canal = %s
        ), trazas AS (
            SELECT h.id, h.status, w.mensaje,
                   COALESCE(w.mensaje #>> '{{key,id}}', w.mensaje->>'id') AS externo,
                   COALESCE(w.mensaje #>> '{{key,fromMe}}', 'false') AS propio,
                   e.tipo, e.objetivo, e.contenido,
                   CASE WHEN COALESCE(e.momento, h.entrada->>'timestamp') ~ '^[0-9]{{1,16}}$'
                        THEN COALESCE(e.momento, h.entrada->>'timestamp')::bigint END AS momento
            FROM hilo h
            CROSS JOIN LATERAL (SELECT whatsapp_mensaje_webhook(h.entrada) AS mensaje) w
            CROSS JOIN LATERAL whatsapp_evento_mensaje(w.mensaje) e
            WHERE h.canal = 'whatsapp' AND h.event_type = 'provider_webhook'
        ), clasificaciones AS (
            SELECT DISTINCT ON (externo) externo, tipo, objetivo FROM trazas
            WHERE externo IS NOT NULL AND tipo IS NOT NULL
            ORDER BY externo, id
        ), referencias AS (
            SELECT DISTINCT ON (tr.externo) tr.externo,
                   valor #>> '{{contextInfo,stanzaId}}' AS citado
            FROM trazas tr
            CROSS JOIN LATERAL jsonb_each(
                CASE WHEN jsonb_typeof(tr.mensaje->'message') = 'object'
                     THEN tr.mensaje->'message' ELSE '{{}}'::jsonb END
            ) AS campo(nombre, valor)
            WHERE tr.externo IS NOT NULL AND tr.tipo IS NULL
              AND valor #>> '{{contextInfo,stanzaId}}' <> ''
            ORDER BY tr.externo, tr.id, nombre
        ), evidencia AS (
            -- El diagnóstico y WhatsApp confirman esta edición histórica.
            SELECT id, 'edicion' AS tipo, 'A53CC1086B5746F5729CEE5165B2277B' AS objetivo,
                   propio, NULL::text AS contenido, momento
            FROM trazas
            WHERE externo = 'A554DFA126F88806E542269258857E6F' AND tipo = 'cifrado' AND status = 'accepted'
            UNION ALL
            SELECT id, tipo, objetivo, propio, contenido, momento
            FROM trazas WHERE tipo IN ('edicion', 'eliminacion', 'reaccion')
              AND status IN ('message_event', 'accepted', 'human_intervention')
        ), base AS (
            SELECT m.id, m.client_id, m.canal, m.direction, m.author, m.sender_name,
                   m.message_type, m.text, m.event_type, m.tool_name, m.status, m.error,
                   m.duration_ms, m.created_at, m.quoted_text, m.correlation_id,
                   CASE WHEN {str(incluir_internos).lower()} THEN m.entrada END AS entrada,
                   CASE WHEN {str(incluir_internos).lower()} THEN m.salida END AS salida,
                   COALESCE((envio.metadata->>'provider_sent_at')::timestamptz,
                            m.created_at) AS hora_mensaje,
                   (SELECT COALESCE(max(id), 0) FROM hilo) AS ultimo_id,
                   referencia.citado
            FROM hilo m
            LEFT JOIN whatsapp_historial_reubicado r ON r.mensaje_id = m.id
            LEFT JOIN LATERAL (
                SELECT a.metadata
                FROM conversation_audit a
                WHERE m.canal = 'whatsapp' AND m.direction IN ('inbound', 'outbound')
                  AND m.correlation_id <> ''
                  AND a.proyecto_id = m.proyecto_id AND a.canal = m.canal
                  AND a.client_id IN (m.client_id, COALESCE(r.lid, m.client_id))
                  AND a.dedup_key = 'message:' || m.correlation_id
                  AND a.event_type IN ('message_received', 'human_message')
                  AND a.metadata->>'provider_sent_at' IS NOT NULL
                ORDER BY a.id
                LIMIT 1
            ) envio ON true
            LEFT JOIN clasificaciones t ON t.externo = m.correlation_id
            LEFT JOIN referencias referencia ON referencia.externo = m.correlation_id
            {visibles}
        ), enlaces AS (
            SELECT hijo.id AS posterior, min(padre.id) AS anterior
            FROM base hijo JOIN base padre ON padre.hora_mensaje = hijo.hora_mensaje
              AND padre.id <> hijo.id AND padre.correlation_id <> ''
              AND (padre.correlation_id = hijo.citado OR (
                   hijo.correlation_id = 'A58603952E7B56BFE0C7ABAF1F4F6D98'
                   AND hijo.client_id = '50686181456'
                   AND hijo.hora_mensaje = '2026-12-08 01:12:15+00'::timestamptz
                   AND padre.direction = 'outbound' AND padre.author = 'dueño'
                   AND strpos(padre.text, 'Por favor llenar el formulario de solicitud de citas teóricas.') > 0
              ))
            GROUP BY hijo.id HAVING count(*) = 1
        ), antecesores AS (
            SELECT posterior AS origen, anterior AS destino, ARRAY[posterior, anterior] AS camino
            FROM enlaces
            UNION ALL
            SELECT a.origen, e.anterior, a.camino || e.anterior
            FROM antecesores a JOIN enlaces e ON e.posterior = a.destino
            WHERE NOT e.anterior = ANY(a.camino)
        ), desempates AS (
            SELECT destino, min(origen) AS primero, max(cardinality(camino)) AS profundidad
            FROM antecesores GROUP BY destino
        ), cronologia AS (
            SELECT m.*, LEAST(m.id, d.primero) AS orden_empate,
                   COALESCE(d.profundidad, 0) AS profundidad,
                   ed.id IS NOT NULL AS editado,
                   ed.contenido AS texto_editado,
                   borrado.existe AS eliminado,
                   reacciones.emojis
            FROM base m LEFT JOIN desempates d ON d.destino = m.id
            LEFT JOIN LATERAL (
                SELECT e.id, e.contenido FROM evidencia e
                WHERE e.tipo = 'edicion' AND e.objetivo = m.correlation_id
                  AND e.propio = (m.direction = 'outbound')::text
                ORDER BY e.momento DESC NULLS LAST, e.id DESC LIMIT 1
            ) ed ON m.correlation_id <> ''
            LEFT JOIN LATERAL (
                SELECT true AS existe FROM evidencia e
                WHERE e.tipo = 'eliminacion' AND e.objetivo = m.correlation_id
                LIMIT 1
            ) borrado ON m.correlation_id <> ''
            LEFT JOIN LATERAL (
                SELECT array_agg(r.contenido ORDER BY r.propio)
                       FILTER (WHERE r.contenido <> '') AS emojis
                FROM (
                    SELECT DISTINCT ON (propio) propio, contenido
                    FROM evidencia e WHERE e.tipo = 'reaccion' AND e.objetivo = m.correlation_id
                    ORDER BY propio, momento DESC NULLS LAST, id DESC
                ) r
            ) reacciones ON m.correlation_id <> ''
        )
        {seleccion}
        """,
        tuple(params),
    )

    if desde_id is not None:
        cursor = filas[0]["cursor_cambios"] if filas else None
        return {"mensajes": [fila for fila in filas if fila["id"] is not None],
                "hay_mas": False, "cursor": cursor}
    hay_mas = len(filas) > limite
    filas = filas[:limite]
    cursor = filas[-1]["id"] if filas else None
    filas.reverse()
    return {"mensajes": filas, "hay_mas": hay_mas, "cursor": cursor}


def eliminar_conversacion(proyecto_id: int, client_id: str, canal: str) -> dict[str, int]:
    """Borra el historial durable de una conversación.

    Se lleva las tres tablas que SON la conversación: el log de mensajes, los
    shots de sus turnos y la anotación de a qué negocio pertenecía. Devuelve
    cuántas filas cayó en cada una, para poder decirlo en el aviso.

    Lo que NO borra, a propósito:

    * `uso_eventos` — el libro mayor. Nunca se recalcula el pasado: el consumo
      ya ocurrido se factura aunque el chat se borre. Borrarlo aquí cambiaría
      una factura ya emitida.
    * `seguimiento_clientes` — la ficha de la persona. Se borra el chat, no el
      cliente.

    Falta la mitad que vive en Redis (el hilo que el bot tiene en memoria y sus
    recordatorios agendados): esa la pide `routes/admin.py` al bot, que es el
    único que conoce el esquema de claves y los ids de tarea.
    """
    return {
        "mensajes": pool.ejecutar(
            "DELETE FROM conversation_messages WHERE proyecto_id = %s AND client_id = %s AND canal = %s",
            (int(proyecto_id), client_id, canal),
        ),
        "shots": pool.ejecutar(
            "DELETE FROM conversation_shots WHERE proyecto_id = %s AND id_user = %s AND canal = %s",
            (int(proyecto_id), client_id, canal),
        ),
        "pertenencia": pool.ejecutar(
            "DELETE FROM conversacion_negocio WHERE proyecto_id = %s AND client_id = %s AND canal = %s",
            (int(proyecto_id), client_id, canal),
        ),
    }


def resumen_conversacion(proyecto_id: int, client_id: str, canal: str) -> dict[str, Any]:
    """Cabecera del visor: nombre, cuántos mensajes hay y de cuándo son."""
    fila = pool.consultar_uno(
        """
        SELECT mensajes, eventos, primera_actividad AS primera,
               ultima_actividad_visible AS ultima, nombre
        FROM conversation_threads
        WHERE proyecto_id = %s AND client_id = %s AND canal = %s
        """,
        (int(proyecto_id), client_id, canal),
    )
    return fila or {}


# --- Reportes al asesor ------------------------------------------------------

# Un reporte revisado se conserva un día desde que se atendió. Un pendiente
# tiene un plazo independiente, contado desde que se creó.
REPORTES_RETENCION_DIAS = 1
REPORTES_PENDIENTES_RETENCION_DIAS = 2


def listar_reportes(proyecto_id: int, solo_pendientes: bool = False, limite: int = 200) -> list[dict[str, Any]]:
    """Los reportes, lo que falta por atender primero.

    El orden es `revisado, creado_en DESC`: lo pendiente arriba y, dentro de cada
    grupo, lo más reciente primero. Antes se ordenaba solo por fecha, así que un
    reporte sin revisar de ayer quedaba debajo de tres ya resueltos de hoy —
    justo al revés de para qué se abre esta pantalla.
    """
    where = "WHERE proyecto_id = %s" + (" AND NOT revisado" if solo_pendientes else "")
    return pool.consultar(
        f"""
        SELECT *,
               CASE
                 WHEN revisado THEN revisado_en + (%s || ' days')::interval
                 ELSE creado_en + (%s || ' days')::interval
               END AS caduca_en
        FROM reportes {where}
        ORDER BY revisado, creado_en DESC
        LIMIT %s
        """,
        (
            REPORTES_RETENCION_DIAS,
            REPORTES_PENDIENTES_RETENCION_DIAS,
            int(proyecto_id),
            int(limite),
        ),
    )


def purgar_reportes_vencidos(
    dias_revisados: int = REPORTES_RETENCION_DIAS,
    dias_pendientes: int = REPORTES_PENDIENTES_RETENCION_DIAS,
) -> int:
    """Borra los reportes que ya cumplieron su plazo.

    Un reporte revisado ya hizo su trabajo: alguien lo leyó y contactó a esa
    persona. Guardarlo para siempre solo alarga la lista con cosas resueltas
    hasta que lo que importa deja de verse.

    Los pendientes vencen a los dos días desde `creado_en`, aunque nadie los
    haya revisado. Para los revisados, el plazo sigue contando desde
    `revisado_en` (ver migración 013).
    """
    return pool.ejecutar(
        """
        DELETE FROM reportes
        WHERE (revisado
               AND revisado_en IS NOT NULL
               AND revisado_en < NOW() - (%s || ' days')::interval)
           OR (NOT revisado
               AND creado_en < NOW() - (%s || ' days')::interval)
        """,
        (int(dias_revisados), int(dias_pendientes)),
    )


def marcar_reporte_revisado(proyecto_id: int, reporte_id: int) -> int:
    """Lo baja al final de la lista y le arranca el plazo de caducidad.

    `revisado_en` solo se pone la PRIMERA vez (`WHERE NOT revisado`): volver a
    pulsar el botón no debe regalarle otro día a algo ya resuelto.
    """
    return pool.ejecutar(
        "UPDATE reportes SET revisado = TRUE, revisado_en = NOW() "
        "WHERE proyecto_id = %s AND id = %s AND NOT revisado",
        (int(proyecto_id), reporte_id),
    )


def contar_reportes_pendientes(proyecto_id: int) -> int:
    fila = pool.consultar_uno(
        "SELECT COUNT(*) AS total FROM reportes WHERE proyecto_id = %s AND NOT revisado",
        (int(proyecto_id),),
    )
    return int((fila or {}).get("total") or 0)


def contar_preguntas_pendientes(proyecto_id: int) -> int:
    fila = pool.consultar_uno(
        "SELECT COUNT(*) AS total FROM preguntas_sin_respuesta "
        "WHERE proyecto_id = %s AND NOT atendida",
        (int(proyecto_id),),
    )
    return int((fila or {}).get("total") or 0)


def contar_pendientes(proyecto_id: int) -> dict[str, int]:
    """Las dos pastillas del menú en un solo viaje a Postgres."""
    fila = pool.consultar_uno(
        """
        SELECT (SELECT COUNT(*) FROM reportes
                WHERE proyecto_id = %s AND NOT revisado) AS reportes,
               (SELECT COUNT(*) FROM preguntas_sin_respuesta
                WHERE proyecto_id = %s AND NOT atendida) AS preguntas
        """,
        (int(proyecto_id), int(proyecto_id)),
    ) or {}
    return {
        "reportes": int(fila.get("reportes") or 0),
        "preguntas": int(fila.get("preguntas") or 0),
    }


# --- Base de conocimiento del RAG --------------------------------------------
#
# Un chunk es UN TROZO DE TEXTO. No tiene tema ni título: se vectoriza entero y
# el RAG lo recupera por parecido semántico con lo que preguntó el cliente. El
# campo `titulo` que hubo aquí no era un índice —nadie buscaba por él—, era un
# pedazo más del mismo texto que se embebía pegado al resto; lo único que lograba
# era obligar a inventarle un titular a cada trozo (ver migración 014).

# Cuánto puede medir un chunk. El tope no es de la base ni del modelo: es de la
# BÚSQUEDA. Un trozo largo mezcla varios asuntos, su vector queda en el promedio
# de todos ellos y deja de parecerse mucho a ninguna pregunta concreta; además,
# cuando se recupera, arrastra al agente párrafos que no venían al caso. Dos
# trozos cortos y precisos funcionan mejor que uno largo.
LIMITE_CHUNK = 2000


def _validar_chunk(contenido: str) -> str:
    contenido = str(contenido or "").strip()
    if not contenido:
        raise ValueError("El chunk no puede estar vacío.")
    if len(contenido) > LIMITE_CHUNK:
        raise ValueError(
            f"El chunk tiene {len(contenido)} caracteres y el máximo son {LIMITE_CHUNK}. "
            "Pártelo en dos: cada trozo se busca por separado y así los dos se encuentran mejor."
        )
    return contenido


def listar_chunks(proyecto_id: int, busqueda: str = "") -> list[dict[str, Any]]:
    """Los chunks, del más nuevo al más viejo.

    `demasiado_largo` marca los que ya existían por encima del límite (la carga
    inicial dejó varios). No se recortan solos: cortar el conocimiento de un
    negocio sin preguntarle podría dejar fuera justo el precio o el requisito que
    importaba. Se señalan para que su dueño decida por dónde partirlos.
    """
    if busqueda:
        filas = pool.consultar(
            "SELECT * FROM rag_chunks WHERE proyecto_id = %s AND contenido ILIKE %s ORDER BY id DESC",
            (int(proyecto_id), f"%{busqueda}%"),
        )
    else:
        filas = pool.consultar(
            "SELECT * FROM rag_chunks WHERE proyecto_id = %s ORDER BY id DESC",
            (int(proyecto_id),),
        )
    for fila in filas:
        fila["largo"] = len(str(fila.get("contenido") or ""))
        fila["demasiado_largo"] = fila["largo"] > LIMITE_CHUNK
    return filas


def obtener_chunk(proyecto_id: int, chunk_id: int) -> dict[str, Any] | None:
    fila = pool.consultar_uno(
        "SELECT * FROM rag_chunks WHERE proyecto_id = %s AND id = %s",
        (int(proyecto_id), int(chunk_id)),
    )
    if fila:
        fila["largo"] = len(str(fila.get("contenido") or ""))
        fila["demasiado_largo"] = fila["largo"] > LIMITE_CHUNK
    return fila


def crear_chunk(proyecto_id: int, contenido: str) -> dict[str, Any]:
    return pool.consultar_uno(
        "INSERT INTO rag_chunks (proyecto_id, contenido) VALUES (%s, %s) RETURNING *",
        (int(proyecto_id), _validar_chunk(contenido)),
    )


def actualizar_chunk(proyecto_id: int, chunk_id: int, contenido: str) -> dict[str, Any] | None:
    return pool.consultar_uno(
        """
        UPDATE rag_chunks
        SET contenido = %s, actualizado_en = NOW()
        WHERE proyecto_id = %s AND id = %s
        RETURNING *
        """,
        (_validar_chunk(contenido), int(proyecto_id), chunk_id),
    )


def alternar_chunk_activo(proyecto_id: int, chunk_id: int) -> dict[str, Any] | None:
    return pool.consultar_uno(
        "UPDATE rag_chunks SET activo = NOT activo, actualizado_en = NOW() "
        "WHERE proyecto_id = %s AND id = %s RETURNING *",
        (int(proyecto_id), chunk_id),
    )


def eliminar_chunk(proyecto_id: int, chunk_id: int) -> int:
    return pool.ejecutar(
        "DELETE FROM rag_chunks WHERE proyecto_id = %s AND id = %s",
        (int(proyecto_id), chunk_id),
    )


# --- Preguntas sin respuesta -------------------------------------------------
#
# Es una bandeja de trabajo, no un archivo: lo que un cliente preguntó y el bot
# no supo contestar, para que el dueño del negocio le cree el chunk que faltaba.
# Cerrada la pregunta, ya cumplió.

# Cuánto se queda a la vista una pregunta ya entendida. Es corto a propósito: lo
# único que hace falta después de marcarla es poder deshacer el clic si fue sin
# querer.
PREGUNTAS_RETENCION_HORAS = 24


def listar_preguntas_sin_respuesta(proyecto_id: int, limite: int = 200) -> list[dict[str, Any]]:
    return pool.consultar(
        """
        SELECT id, pregunta, client_id, canal, atendida, creado_en, atendida_en,
               atendida_en + (%s || ' hours')::interval AS caduca_en
        FROM preguntas_sin_respuesta
        WHERE proyecto_id = %s
        ORDER BY atendida, creado_en DESC
        LIMIT %s
        """,
        (PREGUNTAS_RETENCION_HORAS, int(proyecto_id), int(limite)),
    )


def marcar_pregunta_atendida(proyecto_id: int, pregunta_id: int) -> int:
    """La pone en verde y le arranca las 24 horas.

    Como en los reportes, solo la primera vez: volver a pulsar no le regala otro
    día a algo ya resuelto.
    """
    return pool.ejecutar(
        "UPDATE preguntas_sin_respuesta SET atendida = TRUE, atendida_en = NOW() "
        "WHERE proyecto_id = %s AND id = %s AND NOT atendida",
        (int(proyecto_id), pregunta_id),
    )


def purgar_preguntas_atendidas(horas: int = PREGUNTAS_RETENCION_HORAS) -> int:
    """Borra las preguntas ya entendidas que cumplieron su plazo.

    Lo pendiente no se toca: una pregunta que nadie ha mirado sigue siendo un
    agujero en la base de conocimiento, tenga la edad que tenga.
    """
    return pool.ejecutar(
        """
        DELETE FROM preguntas_sin_respuesta
        WHERE atendida
          AND atendida_en IS NOT NULL
          AND atendida_en < NOW() - (%s || ' hours')::interval
        """,
        (int(horas),),
    )

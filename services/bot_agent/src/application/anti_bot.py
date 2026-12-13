"""Protección de intercambios automáticos de WhatsApp por proyecto y contacto."""

import hashlib
import logging
from datetime import datetime, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from redis.exceptions import RedisError

from src.application.buffer_service import redis_client, scoped_key
from src.application.project_context import proyecto_actual
from src.domain.entities import Channel
from src.infrastructure.repositories import clientes_whatsapp_repo
from src.infrastructure.repositories.postgres_user_repo import MOTIVO_PAUSA_ANTI_BOT, PostgresUserRepo
from src.infrastructure.repositories.report_repository import ReportRepository

MOTIVO_PAUSA = MOTIVO_PAUSA_ANTI_BOT
LIMITE_DIARIO = 40
RESPUESTAS_RAPIDAS = 20
SEGUNDOS_RESPUESTA_RAPIDA = 7
REPETICIONES = 4
_TTL = 2 * 24 * 60 * 60
_MOTIVOS = {
    "diario": f"Límite diario alcanzado: {LIMITE_DIARIO} turnos con el agente.",
    "rapido": f"Posible bot: {RESPUESTAS_RAPIDAS} respuestas consecutivas en {SEGUNDOS_RESPUESTA_RAPIDA} segundos o menos.",
    "repetido": f"Posible bot: el contacto repitió el mismo mensaje en {REPETICIONES} turnos consecutivos.",
}
_log = logging.getLogger(__name__)

# La primera entrada tras una respuesta consume su marca. Los demás mensajes
# de esa ráfaga no cuentan como nuevos turnos ni alteran las rachas.
_ESTADO = """
local key = KEYS[1]
local accion, dia, instante, texto = ARGV[1], ARGV[2], tonumber(ARGV[3]), ARGV[4]
local consumidos = 0
if redis.call('HGET', key, 'dia') == dia then
    consumidos = tonumber(redis.call('HGET', key, 'turnos') or '0')
end
if accion == 'respuesta' then
    consumidos = consumidos + 1
    redis.call('HSET', key, 'dia', dia, 'turnos', consumidos, 'enviado', instante)
    redis.call('EXPIRE', key, ARGV[5])
elseif accion == 'parte' then
    if redis.call('HEXISTS', key, 'enviado') == 1 then
        redis.call('HSET', key, 'enviado', instante)
    end
end
if consumidos >= tonumber(ARGV[6]) then return 'diario' end
if accion == 'entrada' or accion == 'consultar' then
    local pendiente = redis.call('HGET', key, 'motivo')
    if pendiente then return pendiente end
end
if accion ~= 'entrada' then return '' end

local enviado = tonumber(redis.call('HGET', key, 'enviado'))
if not enviado or instante < enviado then return '' end
redis.call('HDEL', key, 'enviado')
local rapidos = 0
if instante - enviado <= tonumber(ARGV[7]) then
    rapidos = redis.call('HINCRBY', key, 'rapidos', 1)
else
    redis.call('HDEL', key, 'rapidos')
end
local repetidos = 0
if texto == '' then
    redis.call('HDEL', key, 'texto', 'repetidos')
elseif redis.call('HGET', key, 'texto') == texto then
    repetidos = redis.call('HINCRBY', key, 'repetidos', 1)
else
    repetidos = 1
    redis.call('HSET', key, 'texto', texto, 'repetidos', repetidos)
end
local motivo = ''
if repetidos >= tonumber(ARGV[8]) then
    motivo = 'repetido'
elseif rapidos >= tonumber(ARGV[9]) then
    motivo = 'rapido'
end
if motivo ~= '' then redis.call('HSET', key, 'motivo', motivo) end
return motivo
"""


def aplica(channel: Channel | str) -> bool:
    return channel == Channel.WHATSAPP and bool(proyecto_actual())


def en_pausa(repo: PostgresUserRepo, channel: Channel | str, user_id: str) -> bool:
    return aplica(channel) and repo.is_blocked_for_reason(user_id, MOTIVO_PAUSA, channel=channel) is True


def interrumpir_racha(channel: Channel | str, user_id: str) -> None:
    """Una intervención humana corta el intercambio sin devolver turnos del día."""
    if not aplica(channel):
        return
    try:
        redis_client.hdel(scoped_key("anti_bot", channel, user_id), "enviado", "rapidos", "texto", "repetidos", "motivo")
    except RedisError:
        _log.exception("No se pudo reiniciar la racha de protección automática")


def evaluar(channel: Channel | str, user_id: str, accion: str, texto: str = "", *, ahora: datetime | None = None) -> str:
    if not aplica(channel):
        return ""
    ahora = ahora or datetime.now(timezone.utc)
    zona = clientes_whatsapp_repo.zona_horaria_del_proyecto()
    try:
        dia = ahora.astimezone(ZoneInfo(zona)).date().isoformat()
    except ZoneInfoNotFoundError:
        dia = ahora.astimezone(ZoneInfo("America/Costa_Rica")).date().isoformat()
    normalizado = " ".join(texto.casefold().split())
    huella = hashlib.sha256(normalizado.encode()).hexdigest() if normalizado else ""
    try:
        return redis_client.eval(
            _ESTADO, 1, scoped_key("anti_bot", channel, user_id),
            accion, dia, ahora.timestamp(), huella, _TTL, LIMITE_DIARIO,
            SEGUNDOS_RESPUESTA_RAPIDA, REPETICIONES, RESPUESTAS_RAPIDAS,
        ) or ""
    except RedisError:
        _log.exception("No se pudo evaluar la protección automática")
        return ""


def pausar(channel: Channel | str, user_id: str, nombre: str, motivo: str) -> None:
    creado, _ = ReportRepository.create_report(
        nombre=nombre,
        numero=user_id,
        problema=f"{_MOTIVOS[motivo]} Se pausó la IA para evitar un intercambio automático y consumo excesivo.",
        link_whatsapp=f"https://wa.me/{user_id}",
        canal=Channel(channel).value,
        pause_reason=MOTIVO_PAUSA,
    )
    if creado:
        interrumpir_racha(channel, user_id)
        from src.application.runtime_context import clear_user_runtime_context

        clear_user_runtime_context(channel, user_id, cancel_scheduled=True)

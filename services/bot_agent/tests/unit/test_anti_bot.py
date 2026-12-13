from datetime import datetime, timedelta, timezone

from src.application import anti_bot
from src.application.project_context import ambito_proyecto
from src.domain.entities import Channel

CANAL = Channel.WHATSAPP
AHORA = datetime(2026, 12, 5, 12, tzinfo=timezone.utc)


def _respuesta(texto, indice, demora=7):
    salida = AHORA + timedelta(minutes=indice)
    assert not anti_bot.evaluar(CANAL, "50600000", "respuesta", ahora=salida)
    return anti_bot.evaluar(
        CANAL, "50600000", "entrada", texto, ahora=salida + timedelta(seconds=demora)
    )


def test_repeticion_solo_cuenta_una_entrada_por_turno():
    for indice in range(3):
        assert not _respuesta(" ¿En qué le ayudamos? ", indice)
        assert not anti_bot.evaluar(
            CANAL, "50600000", "entrada", "¿EN QUÉ LE AYUDAMOS?",
            ahora=AHORA + timedelta(minutes=indice, seconds=8),
        )
    assert _respuesta("¿EN QUÉ LE AYUDAMOS?", 3) == "repetido"
    assert anti_bot.evaluar(CANAL, "50600000", "consultar", ahora=AHORA) == "repetido"


def test_veinte_respuestas_rapidas_y_una_lenta_reinicia_racha():
    for indice in range(3):
        assert not _respuesta(f"Primera serie {indice}", indice)
    assert not _respuesta("Llegó un poco tarde", 3, demora=7.001)
    for indice in range(4, 23):
        assert not _respuesta(f"Segunda serie {indice}", indice)
    assert _respuesta("Vigésima respuesta rápida", 23) == "rapido"


def test_tope_diario_por_negocio_y_contacto_sin_contar_partes_o_intervencion():
    for indice in range(1, 40):
        instante = AHORA + timedelta(minutes=indice)
        assert not anti_bot.evaluar(CANAL, "50600000", "respuesta", ahora=instante)
        assert not anti_bot.evaluar(CANAL, "50600000", "parte", ahora=instante)
        anti_bot.interrumpir_racha(CANAL, "50600000")
    assert anti_bot.evaluar(CANAL, "50600000", "respuesta", ahora=AHORA + timedelta(hours=1)) == "diario"

    antes_de_medianoche = datetime(2026, 12, 6, 5, 59, tzinfo=timezone.utc)
    assert anti_bot.evaluar(CANAL, "50600000", "consultar", ahora=antes_de_medianoche) == "diario"
    assert not anti_bot.evaluar(CANAL, "50600000", "consultar", ahora=antes_de_medianoche + timedelta(minutes=1))
    assert not anti_bot.evaluar(CANAL, "50600001", "consultar", ahora=AHORA)
    assert not anti_bot.evaluar(Channel.TELEGRAM, "50600000", "consultar", ahora=AHORA)
    with ambito_proyecto(2):
        assert not anti_bot.evaluar(CANAL, "50600000", "consultar", ahora=AHORA)


def test_intervencion_humana_corta_la_racha_de_repeticiones():
    for indice in range(3):
        assert not _respuesta("Gracias por escribir", indice)
    anti_bot.interrumpir_racha(CANAL, "50600000")
    assert not _respuesta("Gracias por escribir", 3)


def test_worker_pausa_tras_el_turno_40_y_no_ejecuta_el_41(monkeypatch):
    from unittest.mock import Mock

    from src.infrastructure.tasks import celery_app as tasks

    for _ in range(39):
        assert not anti_bot.evaluar(CANAL, "50600000", "respuesta")

    monkeypatch.setattr(tasks.BufferService, "get_and_clear_buffer", lambda *_: "Hola")
    monkeypatch.setattr(tasks, "_save_conversation_shot", Mock())
    monkeypatch.setattr(tasks.time, "sleep", Mock())
    ejecutar = Mock(return_value=Mock(replies=["Primera parte", "Segunda parte"], reminder=None))
    enviar = Mock(return_value=True)
    pausar = Mock()
    monkeypatch.setattr(tasks, "run_agent_turn", ejecutar)
    monkeypatch.setattr(tasks.ChannelSenderRegistry, "send", enviar)
    monkeypatch.setattr(anti_bot, "pausar", pausar)

    tasks._process_buffered_messages_locked(CANAL, "50600000", "Cliente", seq=None)
    assert enviar.call_count == 2
    pausar.assert_called_once_with(CANAL, "50600000", "Cliente", "diario")

    tasks._process_buffered_messages_locked(CANAL, "50600000", "Cliente", seq=None)
    assert enviar.call_count == 2
    assert ejecutar.call_count == 1

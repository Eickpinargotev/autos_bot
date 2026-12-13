from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from src.application import publicidad_service, runtime_context
from src.application.conversation_orchestrator import ConversationOrchestrator
from src.application.project_context import ambito_proyecto
from src.domain.entities import Channel, InboundMessage, MessageType
from src.infrastructure.repositories import clientes_whatsapp_repo
from src.infrastructure.tasks import celery_app as tasks


CONTACTO = "50688888888"
CANAL = Channel.WHATSAPP


@pytest.fixture
def campana(monkeypatch):
    monkeypatch.setattr(clientes_whatsapp_repo, "consultar_uno", lambda *_: {"modo_publicidad": "conversacional"})
    return runtime_context.iniciar_publicidad_conversacional(CANAL, CONTACTO, "LAUREL", ["Curso a las 9"])


def mensaje(texto="", *, evento="message", tipo=MessageType.TEXT):
    return InboundMessage(
        channel=CANAL, user_id=CONTACTO, user_name="Cliente",
        text=texto, event_type=evento, message_type=tipo,
    )


def test_consulta_entra_al_agente_y_conserva_los_recordatorios(campana):
    orquestador = ConversationOrchestrator()
    with (
        patch("src.application.conversation_orchestrator.cancel_ad_reminder_stage") as cancelar,
        patch("src.application.conversation_orchestrator.ReportRepository.create_report") as reportar,
        patch.object(tasks.process_buffered_messages, "apply_async") as encolar,
    ):
        assert orquestador.handle(mensaje("¿A qué hora es el curso?")) == []
        assert orquestador.handle(mensaje("¿Y cuánto vale?")) == []

    cancelar.assert_not_called()
    reportar.assert_not_called()
    assert encolar.call_count == 2
    assert runtime_context.campana_publicidad_vigente(CANAL, CONTACTO, campana)


def test_bienvenida_unica_y_consultas_despues_del_ingreso(campana):
    entrada = mensaje(evento="group_join", tipo=MessageType.OTHER)
    orquestador = ConversationOrchestrator()
    with (
        patch("src.application.conversation_orchestrator.cancel_ad_reminder_stage") as cancelar,
        patch("src.application.conversation_orchestrator.PostgresUserRepo.block_user") as bloquear,
        patch.object(tasks.process_buffered_messages, "apply_async") as encolar,
    ):
        assert orquestador.handle(entrada)
        assert orquestador.handle(entrada) == []
        assert orquestador.handle(mensaje("¿Qué debo llevar?")) == []

    assert [llamada.args[2] for llamada in cancelar.call_args_list] == [1, 2, 3]
    bloquear.assert_not_called()
    encolar.assert_called_once()
    assert not runtime_context.campana_publicidad_vigente(CANAL, CONTACTO, campana)
    assert runtime_context.datos_publicidad(CANAL, CONTACTO)["plantilla"] == "LAUREL"


@pytest.mark.parametrize(("segundos", "pendiente", "debe_salir"), [
    (1740, False, False), (1800, False, True), (1800, True, False),
])
def test_espera_desde_el_ultimo_envio(campana, segundos, pendiente, debe_salir):
    enviar = Mock()

    def aplicar_verificacion(*args, verificar, confirmar, **kwargs):
        if verificar():
            enviar()
            confirmar()
            return True
        return False

    with (
        patch.object(tasks.time, "time", return_value=2000),
        patch.object(tasks.ConversationLogRepository, "ultimo_envio", return_value=2000 - segundos),
        patch.object(tasks.BufferService, "has_pending", return_value=pendiente),
        patch.object(tasks.ChannelSenderRegistry, "send", side_effect=aplicar_verificacion),
        patch.object(tasks, "_reagendar_ad") as reagendar,
    ):
        tasks.send_ad_reminder("whatsapp", CONTACTO, "Invitación", 1, campana=campana)

    assert enviar.called is debe_salir
    assert reagendar.called is not debe_salir
    if not debe_salir and not pendiente:
        assert reagendar.call_args.args[5] == 60


def test_otro_perfil_no_inicia_publicidad():
    entrada = mensaje("Hola")
    entrada.advertisement_text = "LAUREL"
    with (
        ambito_proyecto(2),
        patch("src.application.publicidad_service.PublicidadService.handle_publicidad_entry") as publicidad,
        patch.object(tasks.process_buffered_messages, "apply_async") as encolar,
    ):
        assert ConversationOrchestrator().handle(entrada) == []

    publicidad.assert_not_called()
    encolar.assert_called_once()


def test_anuncio_inicia_la_secuencia_sin_bloquear_ni_duplicar(monkeypatch):
    monkeypatch.setattr(clientes_whatsapp_repo, "consultar_uno", lambda *_: {"modo_publicidad": "conversacional"})
    entrada = mensaje("Quiero información")
    entrada.advertisement_text = "LAUREL"
    plantilla = ["Curso lunes a las 9. Valor 10000.", "https://chat.whatsapp.com/curso"]
    respuesta = SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(
        content='{"dia": "lunes", "hora": "9:00", "valor": "10000"}'
    ))])
    with (
        patch.object(publicidad_service.plantillas_repository, "claves", return_value=["LAUREL"]),
        patch.object(publicidad_service.plantillas_repository, "textos_de", return_value=plantilla),
        patch.object(publicidad_service.client.chat.completions, "create", return_value=respuesta),
        patch.object(tasks.send_delayed_message_sequence, "apply_async") as invitar,
        patch.object(tasks.schedule_ad_programmed_messages, "apply_async") as programar,
        patch("src.application.publicidad_service.PostgresUserRepo.block_user") as bloquear,
    ):
        orquestador = ConversationOrchestrator()
        assert orquestador.handle(entrada) == []
        with patch.object(tasks.process_buffered_messages, "apply_async"):
            assert orquestador.handle(entrada) == []

    invitar.assert_called_once()
    programar.assert_called_once()
    bloquear.assert_not_called()
    assert invitar.call_args.kwargs["kwargs"] == programar.call_args.kwargs["kwargs"]
    assert runtime_context.datos_publicidad(CANAL, CONTACTO)["mensajes_de_la_invitacion"] == plantilla

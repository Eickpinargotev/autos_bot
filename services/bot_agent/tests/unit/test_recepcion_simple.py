import json
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from src.application import unified_agent
from src.application.agent_pipeline import AgentPipeline
from src.application.conversation_orchestrator import ConversationOrchestrator
from src.domain.entities import Channel, InboundMessage, MessageType
from src.infrastructure.repositories import clientes_whatsapp_repo
from src.infrastructure.repositories.conversation_state_repo import ConversationStateRepo
from src.infrastructure.tasks import celery_app as tasks


CANAL = Channel.WHATSAPP
CONTACTO = "50688887777"


@pytest.fixture(autouse=True)
def recepcion(monkeypatch):
    monkeypatch.setattr(clientes_whatsapp_repo, "consultar_uno", lambda *args: {"modo_atencion": "recepcion_simple"})


def test_respuesta_usa_solo_prompt_del_proyecto_y_conserva_historial(monkeypatch):
    prompt = "Eres la recepción de Clínica dental."
    monkeypatch.setattr(unified_agent.settings, "OPENAI_API_KEY", "test")
    monkeypatch.setattr(unified_agent.RecepcionSimpleAgent, "modelo", "gpt-5.4-mini")
    monkeypatch.setattr(unified_agent.instrucciones_repository, "activas", lambda tipo: prompt if tipo == "supervisor" else "")
    llamada = SimpleNamespace(function=SimpleNamespace(
        name="responder_cliente", arguments=json.dumps({"mensajes": ["¿Qué día prefiere?"]}),
    ))
    completions = SimpleNamespace(create=Mock(return_value=SimpleNamespace(
        usage=None, choices=[SimpleNamespace(
            finish_reason="tool_calls", message=SimpleNamespace(tool_calls=[llamada]),
        )],
    )))
    monkeypatch.setattr(unified_agent, "client", SimpleNamespace(chat=SimpleNamespace(completions=completions)))
    pipeline = AgentPipeline()
    with patch.object(pipeline.graph, "invoke") as grafo, patch.object(pipeline.rag, "answer_question") as rag:
        resultado = pipeline.run(CANAL, CONTACTO, "Quiero una cita", "Ana")
    assert resultado.replies == ["¿Qué día prefiere?"]
    assert resultado.reminder is None
    grafo.assert_not_called()
    rag.assert_not_called()
    peticion = completions.create.call_args.kwargs
    assert peticion["messages"][0] == {"role": "system", "content": prompt}
    assert [tool["function"]["name"] for tool in peticion["tools"]] == ["responder_cliente"]
    assert ConversationStateRepo.get(CANAL, CONTACTO).conversation_history[-1]["user"] == "Quiero una cita"


def test_mensaje_de_anuncio_se_atiende_sin_iniciar_publicidad():
    entrada = InboundMessage(
        channel=CANAL, user_id=CONTACTO, user_name="Ana", message_type=MessageType.TEXT,
        text="Quiero información", advertisement_text="LAUREL",
    )
    with (
        patch("src.application.publicidad_service.PublicidadService.handle_publicidad_entry") as publicidad,
        patch.object(tasks.process_buffered_messages, "apply_async") as encolar,
    ):
        assert ConversationOrchestrator().handle(entrada) == []
    publicidad.assert_not_called()
    encolar.assert_called_once()


def test_palabra_clave_configurada_envia_solo_la_respuesta():
    entrada = InboundMessage(
        channel=CANAL, user_id=CONTACTO, user_name="Ana", message_type=MessageType.TEXT, text="horario",
    )
    with (
        patch("src.application.conversation_orchestrator.palabras_clave_repository.buscar", return_value={"id": 1, "palabra": "horario"}),
        patch("src.application.conversation_orchestrator.palabras_clave_repository.textos_de", return_value=["Abrimos de lunes a viernes."]),
        patch("src.application.conversation_orchestrator.PostgresUserRepo.block_user") as bloquear,
        patch.object(tasks.schedule_keyword_programmed_messages, "apply_async") as programar,
    ):
        acciones = ConversationOrchestrator().handle(entrada)
    assert [accion.text for accion in acciones] == ["Abrimos de lunes a viernes."]
    bloquear.assert_not_called()
    programar.assert_not_called()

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
    eleccion = None
    monkeypatch.setattr(unified_agent.instrucciones_repository, "modelo_configurado",
                        lambda tipo, recomendado: eleccion if tipo == "supervisor" else None)
    monkeypatch.setattr(unified_agent.settings, "OPENAI_API_KEY", "test")
    monkeypatch.setattr(unified_agent.SupervisorAgent, "modelo", "gpt-5.4-mini")
    monkeypatch.setattr(unified_agent.instrucciones_repository, "activas", lambda tipo: prompt if tipo == "supervisor" else "")
    llamada = SimpleNamespace(function=SimpleNamespace(
        name="responder_cliente", arguments=json.dumps({"mensajes": ["¿Qué día prefiere?"], "pendiente": ""}),
    ))
    completions = SimpleNamespace(create=Mock(return_value=SimpleNamespace(
        usage=None, choices=[SimpleNamespace(
            finish_reason="tool_calls", message=SimpleNamespace(tool_calls=[llamada]),
        )],
    )))
    monkeypatch.setattr(unified_agent, "client", SimpleNamespace(chat=SimpleNamespace(completions=completions)))
    pipeline = AgentPipeline()
    with patch.object(pipeline.rag, "answer_question") as rag:
        resultado = pipeline.run(CANAL, CONTACTO, "Quiero una cita", "Ana")
    assert resultado.replies == ["¿Qué día prefiere?"]
    assert resultado.reminder is None
    rag.assert_not_called()
    peticion = completions.create.call_args.kwargs
    assert prompt in peticion["messages"][0]["content"]
    assert "escuela de manejo" not in peticion["messages"][0]["content"]
    nombres = {tool["function"]["name"] for tool in peticion["tools"]}
    assert "responder_cliente" in nombres
    assert nombres.isdisjoint({"consultar_conocimiento", "invitacion_ciudad", "derivar_agente"})
    assert ConversationStateRepo.get(CANAL, CONTACTO).conversation_history[-1]["user"] == "Quiero una cita"


    eleccion = ("gpt-6.1-sol", "low")
    responses = SimpleNamespace(create=Mock(return_value=SimpleNamespace(
        status="completed", usage=None,
        output=[SimpleNamespace(type="function_call", name="responder_cliente",
                                arguments=json.dumps({"mensajes": ["Solo atención dental."], "pendiente": ""}))],
    )))
    monkeypatch.setattr(unified_agent.client, "responses", responses, raising=False)
    assert pipeline.run(CANAL, CONTACTO, "Con dermatología", "Ana").replies == ["Solo atención dental."]
    segunda = responses.create.call_args.kwargs
    assert segunda["model"] == "gpt-6.1-sol"
    assert segunda["reasoning"] == {"effort": "low"}
    assert segunda["input"][0]["content"] == peticion["messages"][0]["content"]

    eleccion = ("gpt-4.1", "none")
    agente = unified_agent.SupervisorAgent().en_proyecto({}, rag=False, neutro=True, publicidad=False)
    estado = ConversationStateRepo.get(CANAL, CONTACTO)
    agente.decide("¿Cuándo atienden?", estado, CONTACTO, CANAL)
    sin_razonamiento = responses.create.call_args.kwargs
    assert sin_razonamiento["model"] == "gpt-4.1"
    assert "reasoning" not in sin_razonamiento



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


def test_deriva_al_subagente_activo_y_recupera_el_chat_al_desactivarlo(monkeypatch):
    codigo = "SUB_1234567890AB"
    activos = {codigo: "Citas"}
    repo = unified_agent.instrucciones_repository
    monkeypatch.setattr(repo, "subagentes_activos", lambda: activos)
    monkeypatch.setattr(repo, "rag_habilitado", lambda: False)
    monkeypatch.setattr(repo, "configuracion_recordatorios", lambda: {"habilitado": True, "intervalo_minutos": 15})

    def decidir_como_orquestador(self, *_args, **_kwargs):
        if self.destinos:
            assert self.destinos == activos
            return unified_agent.AgentDecision(action="route", target=codigo)
        return unified_agent.AgentDecision(action="reply", messages=["Retomo la consulta."])

    def decidir_como_subagente(self, *_args, **_kwargs):
        assert self.role == codigo
        assert {tool["function"]["name"] for tool in self._herramientas()}.isdisjoint(
            {"derivar_agente", "consultar_conocimiento", "invitacion_ciudad"}
        )
        return unified_agent.AgentDecision(action="reply", messages=["¿Qué día prefiere?"], pending="El día")

    monkeypatch.setattr(unified_agent.SupervisorAgent, "decide", decidir_como_orquestador)
    monkeypatch.setattr(unified_agent.SpecialistAgent, "decide", decidir_como_subagente)
    pipeline = AgentPipeline()
    resultado = pipeline.run(CANAL, CONTACTO, "Quiero una cita.")
    assert resultado.replies == ["¿Qué día prefiere?"]
    assert resultado.reminder == {"level": 1, "seconds": 900}
    assert ConversationStateRepo.get(CANAL, CONTACTO).active_agent == codigo

    activos = {}
    resultado = pipeline.run(CANAL, CONTACTO, "El jueves.")
    assert resultado.replies == ["Retomo la consulta."]
    assert ConversationStateRepo.get(CANAL, CONTACTO).active_agent == ""


def test_rag_depende_del_interruptor_y_no_del_numero_de_agentes(monkeypatch):
    habilitado = False
    repo = unified_agent.instrucciones_repository
    monkeypatch.setattr(repo, "subagentes_activos", lambda: {})
    monkeypatch.setattr(repo, "rag_habilitado", lambda: habilitado)
    monkeypatch.setattr(
        unified_agent.SupervisorAgent, "decide",
        lambda *_args, **_kwargs: unified_agent.AgentDecision(
            action="reply", messages=["[[rag]]"], rag_query="Precio de consulta",
        ),
    )
    pipeline = AgentPipeline()
    with patch.object(pipeline, "_expand_rag") as buscar:
        assert pipeline.run(CANAL, CONTACTO, "¿Cuál es el precio?").replies
        buscar.assert_not_called()
        habilitado = True
        pipeline.run(CANAL, CONTACTO, "¿Cuánto cuesta?")
        buscar.assert_called_once()

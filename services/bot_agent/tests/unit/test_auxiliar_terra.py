"""Compatibilidad de las tres llamadas auxiliares, sin consumir API real."""

import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from src.application import publicidad_service, unified_agent
from src.application.rag_service import RagService
from src.core.config import settings
from src.core.modelos import (configuracion_rag, configuracion_recordatorios,
                             kwargs_de_auxiliar, kwargs_de_decision)
from src.infrastructure.repositories.conversation_state_repo import ConversationState


@pytest.fixture
def terra(monkeypatch):
    for nombre in ("OPENAI_MODEL_RAG", "OPENAI_REASONING_EFFORT_RAG",
                   "OPENAI_MODEL_RECORDATORIOS", "OPENAI_REASONING_EFFORT_RECORDATORIOS"):
        monkeypatch.setattr(settings, nombre, "")
    monkeypatch.setattr(settings, "OPENAI_MODEL_AUXILIAR", "gpt-6.1-terra")
    monkeypatch.setattr(settings, "OPENAI_REASONING_EFFORT_AUXILIAR", "none")
    # El auxiliar nunca debe heredar este esfuerzo de los especialistas.
    monkeypatch.setattr(settings, "OPENAI_REASONING_EFFORT", "high")
    monkeypatch.setattr(settings, "OPENAI_API_KEY", "sk-prueba-sin-red")
    monkeypatch.setattr(unified_agent, "_record_model_trace", MagicMock())
    monkeypatch.setattr(unified_agent.seguimiento_service, "registrar_uso_llm", MagicMock())


def _completion(contenido):
    return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=json.dumps(contenido)))], usage=None)


def _comprobar_llamada(mock, formato, modelo="gpt-6.1-terra", esfuerzo="none"):
    kwargs = mock.call_args.kwargs
    assert kwargs["model"] == modelo
    assert kwargs["reasoning_effort"] == esfuerzo
    if esfuerzo == "none":
        assert kwargs["temperature"] == 0
    else:
        assert "temperature" not in kwargs
    assert kwargs["response_format"]["type"] == formato
    traza = unified_agent._record_model_trace.call_args.kwargs
    assert traza["model"] == modelo
    assert traza["request"]["reasoning_effort"] == esfuerzo
    if esfuerzo == "none":
        assert traza["request"]["temperature"] == 0
    else:
        assert "temperature" not in traza["request"]


def test_rag_usa_terra_none_y_conserva_respuesta_y_fuentes(terra):
    service = RagService.__new__(RagService)
    service.client = object()
    service.openai = MagicMock()
    service.sync_if_needed = MagicMock()
    service.search = MagicMock(return_value=[{"external_id": "pg:rag_chunks:1", "text": "El curso cuesta 15000", "score": 0.9}])
    service.openai.chat.completions.create.return_value = _completion({"has_answer": True, "answer": "El curso cuesta 15000."})
    result = service.answer_question("¿Cuánto cuesta?", client_id="506", canal="whatsapp")
    assert result.has_answer is True and result.answer == "El curso cuesta 15000."
    assert result.sources[0]["source_id"] == "pg:rag_chunks:1"
    service.search.assert_called_once_with("¿Cuánto cuesta?")
    _comprobar_llamada(service.openai.chat.completions.create, "json_schema")


def test_recordatorio_usa_terra_none(terra, monkeypatch):
    crear = MagicMock(return_value=_completion({"send": True, "message": "¿Desea continuar?"}))
    monkeypatch.setattr(unified_agent.client.chat.completions, "create", crear)
    result = unified_agent.FollowupAgent().decide(ConversationState(last_question="¿Desea continuar?"), "506", "whatsapp")
    assert result.send and result.message == "¿Desea continuar?"
    _comprobar_llamada(crear, "json_schema")


@pytest.mark.parametrize("flujo", ["rag", "recordatorio"])
def test_error_de_api_auxiliar_conserva_fallback_y_parametros_en_traza(terra, monkeypatch, flujo):
    crear = MagicMock(side_effect=RuntimeError("Error de API simulado"))
    if flujo == "rag":
        service = RagService.__new__(RagService)
        service.client = object()
        service.openai = MagicMock()
        service.openai.chat.completions.create = crear
        service.sync_if_needed = MagicMock()
        service.search = MagicMock(return_value=[{"text": "Información", "score": 0.9}])
        assert service.answer_question("Pregunta", client_id="506", canal="whatsapp").has_answer is False
    else:
        monkeypatch.setattr(unified_agent.client.chat.completions, "create", crear)
        assert unified_agent.FollowupAgent().decide(ConversationState(), "506", "whatsapp").send is False
    traza = unified_agent._record_model_trace.call_args.kwargs
    assert traza["status"] == "error"
    assert traza["request"]["reasoning_effort"] == "none"
    assert crear.call_args.kwargs["reasoning_effort"] == "none"


def test_extraccion_publicitaria_usa_terra_none(terra, monkeypatch):
    crear = MagicMock(return_value=_completion({"dia": "05/11/2026", "hora": "18:00", "valor": "15000"}))
    monkeypatch.setattr(publicidad_service.client.chat.completions, "create", crear)
    monkeypatch.setattr(publicidad_service.PublicidadService, "_buscar_clave", lambda _: "LIBERIA")
    monkeypatch.setattr(publicidad_service.plantillas_repository, "textos_de", lambda _: ["Curso jueves a las 18:00, 15000", "https://chat.whatsapp.com/ABC123"])
    monkeypatch.setattr(publicidad_service, "PostgresUserRepo", MagicMock())
    monkeypatch.setattr(publicidad_service, "register_ad_context", MagicMock())
    monkeypatch.setattr(publicidad_service, "schedule_ad_programmed_messages", MagicMock())
    assert publicidad_service.PublicidadService.handle_invitation_by_city("506", "LIBERIA", channel="whatsapp")
    _comprobar_llamada(crear, "json_object")
    publicidad_service.schedule_ad_programmed_messages.apply_async.assert_called_once()


@pytest.mark.parametrize("esfuerzo", ["low", "medium", "high", "xhigh", "max"])
def test_terra_con_razonamiento_omite_temperature(esfuerzo):
    assert kwargs_de_decision("gpt-6.1-terra", reasoning_effort=esfuerzo) == {"reasoning_effort": esfuerzo}


def test_terra_con_esfuerzo_vacio_no_hereda_medium():
    assert kwargs_de_decision("gpt-6.1-terra", reasoning_effort="") == {"reasoning_effort": "none", "temperature": 0}


def test_auxiliar_historico_conserva_parametros(monkeypatch):
    monkeypatch.setattr(settings, "OPENAI_REASONING_EFFORT_AUXILIAR", "none")
    assert kwargs_de_auxiliar("gpt-5.4-nano") == {"reasoning_effort": "none", "temperature": 0}
    assert kwargs_de_auxiliar("gpt-4o-mini") == {"temperature": 0}


def test_modelos_y_esfuerzos_de_cada_tarea_son_independientes(terra, monkeypatch):
    monkeypatch.setattr(settings, "OPENAI_MODEL_RAG", "gpt-6.1-sol")
    monkeypatch.setattr(settings, "OPENAI_REASONING_EFFORT_RAG", "low")
    monkeypatch.setattr(settings, "OPENAI_MODEL_RECORDATORIOS", "gpt-6.1-terra")
    monkeypatch.setattr(settings, "OPENAI_REASONING_EFFORT_RECORDATORIOS", "none")
    monkeypatch.setattr(settings, "OPENAI_REASONING_EFFORT_AUXILIAR", "high")
    assert configuracion_rag() == ("gpt-6.1-sol", {"reasoning_effort": "low"})
    assert configuracion_recordatorios() == ("gpt-6.1-terra", {"temperature": 0, "reasoning_effort": "none"})
    assert kwargs_de_auxiliar("gpt-6.1-terra") == {"reasoning_effort": "high"}


def test_rag_elige_sol_sin_cambiar_recordatorios(terra, monkeypatch):
    monkeypatch.setattr(settings, "OPENAI_MODEL_RAG", "gpt-6.1-sol")
    monkeypatch.setattr(settings, "OPENAI_REASONING_EFFORT_RAG", "low")
    service = RagService.__new__(RagService)
    service.client = object()
    service.openai = MagicMock()
    service.sync_if_needed = MagicMock()
    service.search = MagicMock(return_value=[{"text": "Información", "score": 0.9}])
    service.openai.chat.completions.create.return_value = _completion({"has_answer": True, "answer": "Respuesta respaldada"})
    assert service.answer_question("Pregunta", client_id="506", canal="whatsapp").has_answer
    _comprobar_llamada(service.openai.chat.completions.create, "json_schema", "gpt-6.1-sol", "low")
    assert configuracion_recordatorios()[0] == "gpt-6.1-terra"
    assert unified_agent.seguimiento_service.registrar_uso_llm.call_args.kwargs["modelo"] == "gpt-6.1-sol"


def test_recordatorio_con_modelo_propio_no_hereda_rag_ni_auxiliar(terra, monkeypatch):
    monkeypatch.setattr(settings, "OPENAI_MODEL_AUXILIAR", "gpt-5.4-nano")
    monkeypatch.setattr(settings, "OPENAI_REASONING_EFFORT_AUXILIAR", "high")
    monkeypatch.setattr(settings, "OPENAI_MODEL_RAG", "gpt-6.1-sol")
    monkeypatch.setattr(settings, "OPENAI_REASONING_EFFORT_RAG", "high")
    monkeypatch.setattr(settings, "OPENAI_MODEL_RECORDATORIOS", "gpt-6.1-terra")
    crear = MagicMock(return_value=_completion({"send": True, "message": "¿Desea continuar?"}))
    monkeypatch.setattr(unified_agent.client.chat.completions, "create", crear)
    assert unified_agent.FollowupAgent().decide(ConversationState(), "506", "whatsapp").send
    _comprobar_llamada(crear, "json_schema")


@pytest.mark.parametrize("resolver,nombre", [(configuracion_rag, "RAG"), (configuracion_recordatorios, "RECORDATORIOS")])
def test_sin_variables_nuevas_conserva_configuracion_anterior(terra, monkeypatch, resolver, nombre):
    monkeypatch.setattr(settings, "OPENAI_REASONING_EFFORT_AUXILIAR", "medium")
    assert resolver() == ("gpt-6.1-terra", {"reasoning_effort": "medium"})
    monkeypatch.setattr(settings, "OPENAI_MODEL_" + nombre, "gpt-6.1-sol")
    assert resolver() == ("gpt-6.1-sol", {"reasoning_effort": "low"})


def test_busca_por_pregunta_y_completa_solo_la_pendiente_con_fragmentos_nuevos(terra):
    service = RagService.__new__(RagService)
    service.client = object()
    service.openai = MagicMock()
    service.sync_if_needed = MagicMock()
    costo = [{"external_id": f"costo-{i}", "text": f"TEXTO COSTO {i}"} for i in range(3)]
    horario = [{"external_id": "horario", "text": "TEXTO HORARIO"}]
    segunda = [{"external_id": f"nuevo-{i}", "text": f"TEXTO NUEVO {i}"} for i in range(3)]
    service.search = MagicMock(side_effect=[horario, costo, [costo[0], *segunda]])
    generar = service.openai.chat.completions.create
    generar.side_effect = [
        _completion({"has_answer": True, "answer": "El alquiler es el lunes."}),
        _completion({"has_answer": False, "unanswered_queries": ["Precio del alquiler"]}),
        _completion({"has_answer": True, "answer": "El alquiler cuesta $20."}),
    ]
    result = service.answer_question(
        "¿Cuándo es el alquiler y qué precio tiene?",
        search_queries=["Horario del alquiler", "Precio del alquiler"],
    )
    assert [c.args[0] for c in service.search.call_args_list] == [
        "Horario del alquiler", "Precio del alquiler", "Precio del alquiler",
    ]
    assert service.search.call_args.kwargs["excluir"] == {x["external_id"] for x in costo}
    assert result.answer == "El alquiler es el lunes.\n\nEl alquiler cuesta $20."
    assert not result.unanswered_queries
    assert [f["source_id"] for f in result.sources] == ["horario", *(f["external_id"] for f in segunda)]
    assert generar.call_count == 3
    prompt = generar.call_args.kwargs["messages"][1]["content"]
    assert "TEXTO COSTO" not in prompt
    assert "TEXTO HORARIO" not in prompt
    assert "El alquiler es el lunes." not in prompt
    assert "TEXTO NUEVO 0" in prompt and "TEXTO NUEVO 2" in prompt


def test_busquedas_sin_resultados_no_inventan_respuesta_ni_llaman_modelo(terra):
    service = RagService.__new__(RagService)
    service.client = object()
    service.openai = MagicMock()
    service.sync_if_needed = MagicMock()
    service.search = MagicMock(return_value=[])
    result = service.answer_question("Consulta", search_queries=["Dictamen", "Cita"])
    assert not result.has_answer
    assert [c.args[0] for c in service.search.call_args_list] == ["Dictamen", "Cita", "Dictamen", "Cita"]
    assert result.unanswered_queries == ["Dictamen", "Cita"]
    service.openai.chat.completions.create.assert_not_called()


@pytest.mark.parametrize("encontrados", [[], [{"text": "Hay un código para moto y otro para carro.", "score": 0.68}]])
def test_rag_rechaza_consulta_anterior_aunque_haya_resultados(terra, encontrados):
    service = RagService.__new__(RagService)
    service.client = object()
    service.openai = MagicMock()
    service.sync_if_needed = MagicMock()
    service.search = MagicMock(return_value=encontrados)
    service.openai.chat.completions.create.return_value = _completion({
        "query_matches_message": False, "has_answer": True,
        "answer": "Gracias por escribir.", "unanswered_queries": ["Código del entero"],
    })
    result = service.answer_question(
        "¿Qué código se usa para pagar el entero?",
        current_message="Ya tengo cita en San Ramón. ¿Me pasó el manual para estudiar?",
    )
    assert result.query_matches_message is False
    assert not result.has_answer
    assert result.answer == ""
    assert result.unanswered_queries == []
    service.search.assert_called_once()
    llamada = service.openai.chat.completions.create.call_args.kwargs
    assert "una duda antigua" in llamada["messages"][0]["content"]
    assert "¿Me pasó el manual para estudiar?" in llamada["messages"][1]["content"]


def test_limites_de_consultas_estructuradas_y_compatibilidad():
    from src.core.consultas_rag import normalizar_consultas
    assert normalizar_consultas(["  Uno  ", "UNO", None, 42, "Dos", "Tres", "Cuatro"]) == ["Uno", "Dos", "Tres"]
    assert normalizar_consultas("Una consulta antigua") == []
    decision = unified_agent.SpecialistAgent("GENERAL")._validated_decision({
        "action": "reply", "rag_queries": ["Costo dictamen", "Costo cita"], "messages": [],
    }, "¿Cuánto sale?")
    assert decision.messages == ["[[rag]]"]
    assert decision.rag_queries == ["Costo dictamen", "Costo cita"]


@pytest.mark.parametrize("hay_candidatos", [False, True])
def test_segundo_intento_sin_respaldo_conserva_respuesta_de_otra_pregunta(terra, hay_candidatos):
    service = RagService.__new__(RagService)
    service.client = object()
    service.openai = MagicMock()
    service.sync_if_needed = MagicMock()
    service.search = MagicMock(side_effect=[
        [{"external_id": "primero", "text": "Dato no concluyente", "score": .7}],
        [{"external_id": "confirmado", "text": "Dato del segundo servicio", "score": .8}],
        [{"external_id": "nuevo", "text": "Otro dato no concluyente", "score": .6}] if hay_candidatos else [],
    ])
    service.openai.chat.completions.create.side_effect = [
        _completion({"has_answer": False, "answer": ""}),
        _completion({"has_answer": True, "answer": "Dato confirmado del segundo servicio."}),
        _completion({"has_answer": False, "answer": ""}),
    ]
    result = service.answer_question("Ambos servicios", search_queries=["Costo del primer servicio", "Segundo servicio"])
    assert result.has_answer and result.answer == "Dato confirmado del segundo servicio."
    assert [source["source_id"] for source in result.sources] == ["confirmado"]
    assert result.unanswered_queries == ["Costo del primer servicio"]
    assert service.search.call_count == 3
    assert service.search.call_args.kwargs["excluir"] == {"primero"}
    assert service.openai.chat.completions.create.call_count == (3 if hay_candidatos else 2)


def test_rag_y_recordatorios_leen_preferencias_distintas_por_proyecto(monkeypatch, terra):
    from src.application.project_context import ambito_proyecto, proyecto_actual
    from src.infrastructure.repositories import instrucciones_repository

    elecciones = {
        (1, "rag"): ("gpt-5.4-mini", "low"),
        (1, "recordatorio"): ("gpt-6.1-terra", "none"),
        (2, "recordatorio"): ("gpt-5.4-mini", "medium"),
    }
    monkeypatch.setattr(
        instrucciones_repository, "modelo_configurado",
        lambda tipo, recomendado: elecciones.get((proyecto_actual(), tipo)),
    )

    with ambito_proyecto(1):
        assert configuracion_rag() == ("gpt-5.4-mini", {"usar_responses": True, "reasoning_effort": "low"})
        assert configuracion_recordatorios()[0] == "gpt-6.1-terra"
        elecciones[(1, "rag")] = ("gpt-5.4-mini", "high")
        assert configuracion_rag()[1]["reasoning_effort"] == "high"
    with ambito_proyecto(2):
        assert configuracion_rag()[0] == "gpt-6.1-terra"
        assert configuracion_recordatorios() == ("gpt-5.4-mini", {"usar_responses": True, "reasoning_effort": "medium"})

def test_rag_y_recordatorios_usan_responses_y_conservan_el_esquema(terra, monkeypatch):
    resolver = unified_agent.instrucciones_repository
    monkeypatch.setattr(resolver, "modelo_configurado", lambda tipo, recomendado:
                        ("gpt-6.2-sol", "low") if tipo == "rag" else ("gpt-6-luna", "none"))
    servicio = RagService.__new__(RagService)
    servicio.client = object()
    servicio.openai = MagicMock()
    servicio.sync_if_needed = MagicMock()
    servicio.search = MagicMock(return_value=[{"text": "Información", "score": 0.9}])
    servicio.openai.responses.create.return_value = SimpleNamespace(
        status="completed", usage=None,
        output_text=json.dumps({"has_answer": True, "answer": "Respuesta respaldada"}),
    )
    assert servicio.answer_question("Pregunta", client_id="506", canal="whatsapp").has_answer
    peticion = servicio.openai.responses.create.call_args.kwargs
    assert peticion["model"] == "gpt-6.2-sol"
    assert peticion["reasoning"] == {"effort": "low"}
    assert peticion["text"]["format"]["name"] == "rag_answer"
    crear = MagicMock(return_value=SimpleNamespace(
        status="completed", usage=None,
        output_text=json.dumps({"send": True, "message": "¿Desea continuar?"}),
    ))
    monkeypatch.setattr(unified_agent.client.responses, "create", crear)
    assert unified_agent.FollowupAgent().decide(ConversationState(), "506", "whatsapp").send
    assert crear.call_args.kwargs["model"] == "gpt-6-luna"
    assert crear.call_args.kwargs["text"]["format"]["name"] == "followup_decision"

def test_busqueda_qdrant_excluye_ids_y_mantiene_el_ambito_de_proyecto():
    from qdrant_client import QdrantClient
    from qdrant_client.models import Distance, PointStruct, VectorParams
    from src.application.project_context import ambito_proyecto

    service = RagService.__new__(RagService)
    service.client = QdrantClient(":memory:")
    service.embed = MagicMock(return_value=[[1.0, 0.0]])
    service.client.create_collection(service.collection_name, vectors_config=VectorParams(size=2, distance=Distance.COSINE))
    service.client.upsert(service.collection_name, [
        PointStruct(id=i, vector=[1.0, i / 10], payload={"external_id": str(i), "proyecto_id": 2 if i == 0 else 1})
        for i in range(7)
    ])
    with ambito_proyecto(1):
        primera = service.search("Consulta")
        ids = {chunk["external_id"] for chunk in primera}
        segunda = service.search("Consulta", excluir=ids)
    assert ids == {"1", "2", "3"}
    assert {chunk["external_id"] for chunk in segunda} == {"4", "5", "6"}

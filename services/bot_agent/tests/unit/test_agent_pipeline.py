"""Tests deterministas del pipeline supervisor/workers.

Regla del proyecto: la lógica de flujo/cableado se prueba SIN OpenAI real;
se mockean las decisiones (SupervisorAgent/SpecialistAgent.decide) y el RAG.
"""

import os
import unittest
from contextlib import ExitStack
from unittest.mock import MagicMock, patch


os.environ.setdefault("TELEGRAM_BOT_TOKEN", "test-token")
os.environ.setdefault("POSTGRES_URL", "postgresql://user:pass@localhost:5432/test")
os.environ.setdefault("REDIS_URL", "redis://localhost:6379/15")
os.environ.setdefault("OPENAI_API_KEY", "")

from src.application.agent_pipeline import AgentPipeline
from src.application.fragment_catalog import Fragment, get_fragment
from src.application.rag_service import RagAnswer
from src.application.unified_agent import (
    SAFE_CLARIFY_MESSAGE,
    AgentDecision,
    SpecialistAgent,
    SupervisorAgent,
)
from src.core.config import settings
from src.infrastructure.repositories.conversation_state_repo import ConversationState


def _fake_record(**kwargs):
    return kwargs["call"]()


class PipelineHarness(ExitStack):
    """Mockea repositorios y LLM; expone los mocks para asserts.

    `supervisor` y `specialist` aceptan una AgentDecision o una lista de
    decisiones (una por invocación, para turnos con defer/route encadenados).
    """

    def __init__(
        self,
        stored: ConversationState,
        supervisor: AgentDecision | list[AgentDecision] | None = None,
        specialist: AgentDecision | list[AgentDecision] | None = None,
        rag_answer=None,
    ):
        super().__init__()
        self.stored = stored
        self._supervisor_decisions = supervisor if isinstance(supervisor, list) else ([supervisor] if supervisor else [])
        self._specialist_decisions = specialist if isinstance(specialist, list) else ([specialist] if specialist else [])
        self.rag_answer = rag_answer or MagicMock(has_answer=False, answer="", sources=[])

    def __enter__(self):
        super().__enter__()
        self.set_mock = self.enter_context(
            patch("src.application.agent_pipeline.ConversationStateRepo.set")
        )
        self.clear_mock = self.enter_context(
            patch("src.application.agent_pipeline.ConversationStateRepo.clear")
        )
        self.enter_context(
            patch("src.application.agent_pipeline.ConversationStateRepo.get", return_value=self.stored)
        )
        self.report_mock = self.enter_context(
            patch("src.application.agent_pipeline.ReportRepository.create_report", return_value=(True, {}))
        )
        self.block_repo = MagicMock()
        self.enter_context(
            patch("src.application.agent_pipeline.PostgresUserRepo", return_value=self.block_repo)
        )
        self.unanswered_mock = self.enter_context(
            patch("src.application.agent_pipeline.UnansweredQuestionRepository.create", return_value=True)
        )
        self.enter_context(
            patch("src.application.agent_pipeline.ToolCallLogger.record", side_effect=_fake_record)
        )
        self.enter_context(
            patch("src.application.runtime_context.clear_user_runtime_context")
        )
        self.supervisor_mock = self.enter_context(
            patch.object(SupervisorAgent, "decide", side_effect=list(self._supervisor_decisions))
        )
        self.specialist_mock = self.enter_context(
            patch.object(SpecialistAgent, "decide", side_effect=list(self._specialist_decisions))
        )

        self.pipeline = AgentPipeline()
        self.rag_mock = self.enter_context(
            patch.object(self.pipeline.rag, "answer_question", return_value=self.rag_answer)
        )
        return self

    def run(self, text="hola", user_id="506", channel="whatsapp", user_name="Cliente"):
        return self.pipeline.run(channel, user_id, text, user_name=user_name)

    @property
    def saved_state(self) -> ConversationState:
        return self.set_mock.call_args.args[2]


class GraphOrchestrationTests(unittest.TestCase):
    def test_pipeline_is_orchestrated_with_langgraph(self):
        decision = AgentDecision(action="reply", messages=["hola"], pending="")
        with PipelineHarness(ConversationState(), supervisor=decision) as h:
            self.assertTrue(hasattr(h.pipeline.graph, "invoke"))
            self.assertEqual(type(h.pipeline.graph).__name__, "CompiledStateGraph")


class RoutingTests(unittest.TestCase):
    def test_supervisor_routes_to_specialist_and_specialist_owns_conversation(self):
        route = AgentDecision(action="route", target="ALQUILER")
        specialist = AgentDecision(
            action="reply", messages=["[[frag:Alquiler.A1]]"], pending="Si ya tiene cita"
        )
        with PipelineHarness(ConversationState(), supervisor=route, specialist=specialist) as h:
            result = h.run(text="quiero alquilar una moto")

        fragment = get_fragment("Alquiler.A1")
        self.assertEqual(result.replies, fragment.messages)
        h.supervisor_mock.assert_called_once()
        h.specialist_mock.assert_called_once()
        # Routing pegajoso: el área queda dueña de la conversación.
        self.assertEqual(h.saved_state.active_agent, "ALQUILER")

    def test_active_specialist_skips_the_supervisor(self):
        specialist = AgentDecision(action="reply", messages=["¿En qué sede es su prueba?"], pending="La sede")
        with PipelineHarness(
            ConversationState(active_agent="ALQUILER"), specialist=specialist
        ) as h:
            result = h.run(text="sí tengo cita")

        h.supervisor_mock.assert_not_called()
        h.specialist_mock.assert_called_once()
        self.assertEqual(result.replies, ["¿En qué sede es su prueba?"])
        self.assertEqual(h.saved_state.active_agent, "ALQUILER")

    def test_supervisor_reply_does_not_bind_a_specialist(self):
        decision = AgentDecision(action="reply", messages=["Con gusto, ¿qué necesita?"], pending="Qué necesita")
        with PipelineHarness(ConversationState(), supervisor=decision) as h:
            h.run(text="hola")
        self.assertEqual(h.saved_state.active_agent, "")

    def test_defer_returns_the_turn_to_the_supervisor(self):
        defer = AgentDecision(action="defer", report="El cliente quiere dictamen, no clases.")
        supervisor_after = AgentDecision(action="route", target="DICTAMEN")
        dictamen_reply = AgentDecision(
            action="reply", messages=["[[frag:DICTAMEN.D1]]"], pending="El formulario del dictamen"
        )
        with PipelineHarness(
            ConversationState(active_agent="CLASES"),
            supervisor=supervisor_after,
            specialist=[defer, dictamen_reply],
        ) as h:
            result = h.run(text="mejor quiero el dictamen")

        # CLASES defirió → supervisor enrutó a DICTAMEN → respondió DICTAMEN.
        self.assertEqual(h.specialist_mock.call_count, 2)
        h.supervisor_mock.assert_called_once()
        # La nota interna del defer llega al supervisor.
        self.assertIn("CLASES", h.supervisor_mock.call_args.kwargs["internal_note"])
        self.assertEqual(result.replies, get_fragment("DICTAMEN.D1").messages)
        self.assertEqual(h.saved_state.active_agent, "DICTAMEN")

    def test_defer_with_target_goes_directly_to_the_other_specialist(self):
        # Transición GENERAL→ALQUILER (teórico ✓ + cita ✓): el defer lleva
        # destino y el pipeline enruta DIRECTO, sin llamada al supervisor.
        defer = AgentDecision(
            action="defer", target="ALQUILER",
            report="Teórico aprobado y ya tiene cita; quiere B1 (carro).",
        )
        alquiler_reply = AgentDecision(
            action="reply", messages=["[[frag:GENERAL.G35]]"], pending="La sede de su prueba"
        )
        with PipelineHarness(
            ConversationState(active_agent="GENERAL"),
            specialist=[defer, alquiler_reply],
        ) as h:
            result = h.run(text="si")

        h.supervisor_mock.assert_not_called()
        self.assertEqual(h.specialist_mock.call_count, 2)
        self.assertEqual(h.specialist_mock.call_args.kwargs["internal_note"], defer.report)
        self.assertEqual(result.replies, get_fragment("GENERAL.G35").messages)
        self.assertEqual(h.saved_state.active_agent, "ALQUILER")

    def test_general_defers_theory_course_to_curso_teorico(self):
        # Diseño v3: la rama "no tengo el teórico" ya no la ejecuta GENERAL;
        # el defer con destino lleva el caso directo a CURSO_TEORICO.
        defer = AgentDecision(
            action="defer", target="CURSO_TEORICO",
            report="No tiene el teórico ganado; quiere iniciar su proceso.",
        )
        teorico_reply = AgentDecision(
            action="reply", messages=["[[frag:GENERAL.G4]]"], pending="La ciudad del curso teórico"
        )
        with PipelineHarness(
            ConversationState(active_agent="GENERAL"),
            specialist=[defer, teorico_reply],
        ) as h:
            result = h.run(text="no")

        h.supervisor_mock.assert_not_called()
        self.assertEqual(h.specialist_mock.call_count, 2)
        self.assertEqual(result.replies, get_fragment("GENERAL.G4").messages)
        self.assertEqual(h.saved_state.active_agent, "CURSO_TEORICO")

    def test_tramites_defers_dictamen_cross_sell(self):
        # TRAMITES informa y, cuando el cliente acepta el dictamen, pasa el
        # caso directo a DICTAMEN (venta cruzada del diseño v3).
        defer = AgentDecision(
            action="defer", target="DICTAMEN",
            report="Cliente en renovación; acepta gestionar el dictamen médico.",
        )
        dictamen_reply = AgentDecision(
            action="reply", messages=["[[frag:DICTAMEN.D1]]"], pending="El formulario del dictamen"
        )
        with PipelineHarness(
            ConversationState(active_agent="TRAMITES"),
            specialist=[defer, dictamen_reply],
        ) as h:
            result = h.run(text="si, ocupo el dictamen")

        h.supervisor_mock.assert_not_called()
        self.assertEqual(result.replies, get_fragment("DICTAMEN.D1").messages)
        self.assertEqual(h.saved_state.active_agent, "DICTAMEN")

    def test_defer_target_already_tried_falls_back_to_supervisor(self):
        defer_a = AgentDecision(action="defer", target="CLASES", report="no es mi área")
        defer_b = AgentDecision(action="defer", target="ALQUILER", report="tampoco es mi área")
        clarify = AgentDecision(action="reply", messages=["¿Con qué le ayudo exactamente?"], pending="Qué necesita")
        with PipelineHarness(
            ConversationState(active_agent="ALQUILER"),
            supervisor=clarify,
            specialist=[defer_a, defer_b],
        ) as h:
            result = h.run(text="mmm")

        # ALQUILER→CLASES directo; CLASES quiso devolver a ALQUILER (ya
        # intentada) → cae al supervisor, que aclara.
        self.assertEqual(h.specialist_mock.call_count, 2)
        h.supervisor_mock.assert_called_once()
        self.assertEqual(result.replies, ["¿Con qué le ayudo exactamente?"])

    def test_rerouting_to_the_same_area_degrades_to_safe_clarify(self):
        defer = AgentDecision(action="defer", report="No es mi área.")
        stubborn_route = AgentDecision(action="route", target="CLASES")
        with PipelineHarness(
            ConversationState(active_agent="CLASES"),
            supervisor=stubborn_route,
            specialist=[defer],
        ) as h:
            result = h.run(text="algo raro")

        # El guardrail impide el ping-pong: aclaración segura, sin segunda
        # llamada al especialista.
        self.assertEqual(result.replies, [SAFE_CLARIFY_MESSAGE])
        self.assertEqual(h.specialist_mock.call_count, 1)


class FragmentGuardrailTests(unittest.TestCase):
    def test_specialist_can_send_any_active_fragment(self):
        # CLASES puede enviar el dictamen sin asignaciones manuales.
        decision = AgentDecision(
            action="reply",
            messages=["[[frag:DICTAMEN.D1]]", "¿Ocupa las clases en Liberia?"],
            pending="La sede de las clases",
        )
        with PipelineHarness(ConversationState(active_agent="CLASES"), specialist=decision) as h:
            result = h.run(text="quiero clases")

        self.assertEqual(result.replies, [*get_fragment("DICTAMEN.D1").messages, "¿Ocupa las clases en Liberia?"])

    def test_tramites_can_send_any_active_fragment(self):
        # TRAMITES comparte el catálogo aunque su playbook se centre en RAG.
        decision = AgentDecision(
            action="reply",
            messages=["[[frag:GENERAL.G25]]", "Le explico los requisitos del trámite."],
            pending="Si desea continuar el trámite",
        )
        with PipelineHarness(ConversationState(active_agent="TRAMITES"), specialist=decision) as h:
            result = h.run(text="quiero renovar la licencia")

        self.assertEqual(result.replies, [*get_fragment("GENERAL.G25").messages, "Le explico los requisitos del trámite."])

    def test_fragment_tag_expands_to_literal_messages(self):
        decision = AgentDecision(
            action="reply",
            messages=["Con gusto le paso la información", "[[frag:CLASES.C2]]"],
            pending="Que el cliente agende su clase con el enlace",
        )
        with PipelineHarness(ConversationState(active_agent="CLASES"), specialist=decision) as h:
            result = h.run(text="sí, en liberia")

        fragment = get_fragment("CLASES.C2")
        self.assertEqual(result.replies[0], "Con gusto le paso la información")
        self.assertEqual(result.replies[1:], fragment.messages)

        # El historial guarda la etiqueta, no el texto completo del fragmento.
        history = h.saved_state.conversation_history[-1]
        self.assertIn("[[frag:CLASES.C2]]", history["bot"])
        self.assertEqual(history["agent"], "CLASES")
        # El "reporte" del fragmento queda pendiente para el equipo humano.
        self.assertEqual(h.saved_state.pending_report, fragment.report)
        self.assertTrue(h.saved_state.awaiting_reply)

    def test_keyword_variant_is_resolved_by_code_not_by_the_model(self):
        decision = AgentDecision(action="reply", messages=["[[frag:DICTAMEN.D1]]"], pending="El formulario")
        with patch(
            "src.infrastructure.repositories.keyword_registry_repository.KeywordRegistryRepository.exists",
            return_value=True,
        ):
            with PipelineHarness(ConversationState(active_agent="DICTAMEN"), specialist=decision) as h:
                result = h.run(text="quiero el dictamen")

        variant = get_fragment("DICTAMEN.D1_1")
        self.assertEqual(result.replies, variant.messages)
        self.assertIn("[[frag:DICTAMEN.D1_1]]", h.saved_state.conversation_history[-1]["bot"])

    def test_texto_normal_no_lee_ni_dispara_el_catalogo(self):
        decision = AgentDecision(action="reply", messages=["¿En qué puedo ayudar?"])
        with (
            PipelineHarness(ConversationState(active_agent="GENERAL"), specialist=decision) as h,
            patch("src.application.agent_pipeline.get_fragment") as leer,
        ):
            result = h.run(text="Hola")
        leer.assert_not_called()
        self.assertEqual(result.replies, decision.messages)
        self.assertEqual(result.fragmentos, {})


    def test_unknown_fragment_tag_is_dropped_without_crashing(self):
        decision = AgentDecision(action="reply", messages=["[[frag:NO.EXISTE]]", "¿Moto o carro?"], pending="Tipo")
        with PipelineHarness(ConversationState(active_agent="ALQUILER"), specialist=decision) as h:
            result = h.run()

        self.assertEqual(result.replies, ["¿Moto o carro?"])


class ReminderSignalTests(unittest.TestCase):
    def test_reply_with_pending_schedules_smart_reminder(self):
        decision = AgentDecision(action="reply", messages=["¿Dónde es su prueba?"], pending="La sede de la prueba")
        with PipelineHarness(ConversationState(active_agent="ALQUILER"), specialist=decision) as h:
            result = h.run(text="quiero alquilar una moto")

        self.assertEqual(result.reminder, {"level": 1, "seconds": 3600})
        self.assertEqual(h.saved_state.reminder_level, 0)

    def test_disabled_project_does_not_schedule_smart_reminder(self):
        decision = AgentDecision(action="reply", messages=["¿Dónde es su prueba?"], pending="La sede")
        with patch(
            "src.application.agent_pipeline.instrucciones_repository.configuracion_recordatorios",
            return_value={"habilitado": False, "intervalo_minutos": 60},
        ):
            with PipelineHarness(ConversationState(active_agent="ALQUILER"), specialist=decision) as h:
                result = h.run(text="quiero alquilar")

        self.assertIsNone(result.reminder)

    def test_reply_without_pending_does_not_schedule_reminder(self):
        decision = AgentDecision(action="reply", messages=["Con gusto, aquí estamos"], pending="")
        with PipelineHarness(ConversationState(), supervisor=decision) as h:
            result = h.run(text="gracias")

        self.assertIsNone(result.reminder)


class AgentRagTests(unittest.TestCase):
    def test_consulta_de_otro_turno_no_registra_pregunta_ni_activa_recordatorio(self):
        decision = AgentDecision(
            action="reply", messages=["[[rag]]", "[[frag:GENERAL.G3]]"],
            rag_query="¿Cómo pago el entero?", pending="Confirmar el pago",
        )
        stored = ConversationState(
            active_agent="CURSO_TEORICO", last_question="¿Necesita pagar el entero?",
            conversation_history=[{"bot": [AgentPipeline.RAG_CLARIFY_MESSAGE]}],
        )
        with PipelineHarness(stored, specialist=decision, rag_answer=RagAnswer(
            has_answer=False, query_matches_message=False,
        )) as h:
            result = h.run("Ya tengo la cita y quería el manual para repasar.")

        self.assertEqual(result.replies, [AgentPipeline.RAG_CLARIFY_MESSAGE])
        self.assertIsNone(result.reminder)
        self.assertEqual(h.saved_state.last_question, "")
        h.unanswered_mock.assert_not_called()
        h.report_mock.assert_not_called()

    def test_rag_hit_replaces_token_and_keeps_retake(self):
        decision = AgentDecision(
            action="reply",
            messages=["[[rag]]", "¿Seguimos con su reservación?"],
            rag_query="¿cuánto dura la prueba?",
            pending="Confirmar si sigue con la reservación",
        )
        rag_answer = MagicMock(has_answer=True, answer="La prueba dura 25 minutos.", sources=[])
        with PipelineHarness(ConversationState(), supervisor=decision, rag_answer=rag_answer) as h:
            result = h.run(text="¿cuánto dura la prueba?")

        self.assertEqual(result.replies, ["La prueba dura 25 minutos.", "¿Seguimos con su reservación?"])

    def test_rag_receives_the_current_client_message(self):
        decision = AgentDecision(
            action="reply",
            messages=["[[rag]]"],
            rag_query="qué sigue si no aprobó el examen teórico",
        )
        rag_answer = MagicMock(has_answer=True, answer="Puede prepararse nuevamente.", sources=[])
        with PipelineHarness(ConversationState(), supervisor=decision, rag_answer=rag_answer) as h:
            h.run(text="Es el teórico que no pasé")

        self.assertEqual(
            h.rag_mock.call_args.kwargs["current_message"],
            "Es el teórico que no pasé",
        )

    def test_rag_miss_registers_question_and_does_not_push_the_flow(self):
        decision = AgentDecision(
            action="reply",
            messages=["[[rag]]", "¿Seguimos con su reservación?"],
            rag_query="¿aceptan pagos con tarjeta internacional?",
            pending="Confirmar si sigue con la reservación",
        )
        with PipelineHarness(ConversationState(), supervisor=decision) as h:
            result = h.run(text="¿aceptan tarjeta internacional?")

        self.assertEqual(result.replies, [AgentPipeline.RAG_FALLBACK_MESSAGE])
        h.unanswered_mock.assert_called_once()
        self.assertIsNone(result.reminder)

    def test_respuesta_parcial_registra_solo_la_parte_faltante_y_no_empuja_proceso(self):
        from src.application.rag_service import RagAnswer
        decision = AgentDecision(action="reply", messages=["[[rag]]", "¿Reservamos?"],
                                 rag_query="Total cita y dictamen", rag_queries=["Costo dictamen", "Costo cita A2"],
                                 pending="Confirmar reserva")
        parcial = RagAnswer(has_answer=True, answer="El dictamen cuesta 22800; falta confirmar la gestión de la cita.",
                            unanswered_queries=["Costo gestión cita A2", "Costo gestión cita A2"])
        with PipelineHarness(ConversationState(), supervisor=decision, rag_answer=parcial) as h:
            result = h.run(text="¿Cuánto sale con cita y dictamen?")
        self.assertEqual(result.replies, [parcial.answer])
        self.assertIsNone(result.reminder)
        h.unanswered_mock.assert_called_once_with(
            "Costo gestión cita A2", client_id="506", canal="whatsapp",
            current_message="¿Cuánto sale con cita y dictamen?", fallback_message=parcial.answer,
        )
        self.assertEqual(h.rag_mock.call_args.kwargs["search_queries"], ["Costo dictamen", "Costo cita A2"])

    def test_respuesta_completa_no_crea_preguntas_pendientes(self):
        from src.application.rag_service import RagAnswer
        decision = AgentDecision(action="reply", messages=["[[rag]]"], rag_query="Costo dictamen")
        with PipelineHarness(ConversationState(), supervisor=decision,
                             rag_answer=RagAnswer(has_answer=True, answer="22800")) as h:
            result = h.run(text="¿Cuánto cuesta?")
        self.assertEqual(result.replies, ["22800"])
        h.unanswered_mock.assert_not_called()

    def test_varias_etiquetas_rag_no_duplican_busquedas_ni_llamadas(self):
        from src.application.rag_service import RagAnswer
        decision = AgentDecision(action="reply", messages=["[[rag]]", "[[rag]]"],
                                 rag_query="Costos", rag_queries=["Costo dictamen", "Costo cita"])
        with PipelineHarness(ConversationState(), supervisor=decision,
                             rag_answer=RagAnswer(has_answer=True, answer="Respuesta")) as h:
            result = h.run(text="Costos")
        self.assertEqual(result.replies, ["Respuesta"])
        h.rag_mock.assert_called_once()


class AgentHandoffTests(unittest.TestCase):
    def test_handoff_reports_blocks_and_sends_human_message(self):
        decision = AgentDecision(
            action="handoff",
            messages=["Lamento la molestia. En un momento le escribe un agente especializado para resolver su caso."],
            report="Cliente molesto por un cobro; pide devolución.",
        )
        with PipelineHarness(ConversationState(), supervisor=decision) as h, patch(
            "src.application.agent_pipeline.clientes_whatsapp_repo.horas_pausa_ia_del_proyecto",
            return_value=48,
        ) as duracion:
            result = h.run(text="esto es una estafa, quiero mi dinero")

        duracion.assert_called_once_with(por_reporte=True)

        self.assertEqual(result.replies, decision.messages)
        h.report_mock.assert_called_once()
        self.assertIn("Cliente molesto", h.report_mock.call_args.kwargs["problema"])
        h.block_repo.block_user.assert_called_once()
        self.assertEqual(h.block_repo.block_user.call_args.kwargs.get("hours"), 48)

    def test_handoff_without_message_uses_default(self):
        decision = AgentDecision(action="handoff", messages=[], report="Pago reportado por revisar")
        with PipelineHarness(ConversationState(active_agent="ALQUILER"), specialist=decision) as h:
            result = h.run(text="ya hice el sinpe")

        self.assertEqual(result.replies, [AgentPipeline.HANDOFF_DEFAULT_MESSAGE])


class AgentCloseTests(unittest.TestCase):
    def test_close_clears_state(self):
        decision = AgentDecision(action="close", messages=["Con gusto, que le vaya muy bien."])
        with PipelineHarness(ConversationState(flow="AGENT", last_question="algo"), supervisor=decision) as h:
            result = h.run(text="gracias, era solo eso")

        self.assertEqual(result.replies, ["Con gusto, que le vaya muy bien."])
        h.clear_mock.assert_called_once()
        h.set_mock.assert_not_called()


class AntiLoopTests(unittest.TestCase):
    def test_texto_repetido_solo_deriva_en_el_tercer_intento(self):
        mensaje = "¿Busca licencia, clases o alquiler?"
        decision = AgentDecision(action="reply", messages=[mensaje], pending="Qué servicio necesita")
        anterior = {"flow": "AGENT", "type": "agent_reply", "bot": [mensaje]}

        with PipelineHarness(ConversationState(conversation_history=[anterior]), supervisor=decision) as h:
            self.assertEqual(h.run(text="mmm no sé").replies, [mensaje])
            h.report_mock.assert_not_called()
            h.block_repo.block_user.assert_not_called()
            estado_segundo = h.saved_state

        with PipelineHarness(estado_segundo, supervisor=decision) as h:
            result = h.run(text="todavía tengo dudas")

        self.assertEqual(result.replies, [AgentPipeline.HANDOFF_DEFAULT_MESSAGE])
        h.report_mock.assert_called_once()
        self.assertIn("tercera vez", h.report_mock.call_args.kwargs["problema"])
        h.block_repo.block_user.assert_called_once()

    def test_permite_reenviar_fragmento_y_deriva_al_tercero_aunque_cambie_el_saludo(self):
        codigo = "INFO.DIR"
        etiqueta = f"[[frag:{codigo}]]"
        direccion = "Junín 1359"
        estado = ConversationState(conversation_history=[
            {"bot": ["Te paso la dirección.", etiqueta]},
            {"bot": ["[[frag:AGENDA.MAXILOFACIAL]]"]},
        ])
        decision = AgentDecision(action="reply", messages=["Claro, acá va.", etiqueta])
        ruta_catalogo = "src.application.agent_pipeline.allowed_fragments"
        ruta_fragmento = "src.application.agent_pipeline.get_fragment"
        with (
            patch(ruta_catalogo, return_value={codigo}),
            patch(ruta_fragmento, return_value=Fragment(codigo, [direccion])),
            PipelineHarness(estado, supervisor=decision) as h,
        ):
            self.assertEqual(h.run(text="Reenvíame la dirección").replies, ["Claro, acá va.", direccion])
            h.report_mock.assert_not_called()
            h.block_repo.block_user.assert_not_called()
            estado_segundo = h.saved_state
        estado_segundo.conversation_history.append({"bot": ["Otro mensaje"]})

        decision = AgentDecision(action="reply", messages=[etiqueta])
        with (
            patch(ruta_catalogo, return_value={codigo}),
            patch(ruta_fragmento, return_value=Fragment(codigo, [direccion])),
            PipelineHarness(estado_segundo, supervisor=decision) as h,
        ):
            self.assertEqual(h.run(text="Mándamela otra vez").replies, [AgentPipeline.HANDOFF_DEFAULT_MESSAGE])
            h.report_mock.assert_called_once()
            h.block_repo.block_user.assert_called_once()


class CityInvitationTests(unittest.TestCase):
    def test_city_invitation_delegates_to_publicidad(self):
        decision = AgentDecision(action="city_invitation", messages=[], city="Nicoya")
        with PipelineHarness(ConversationState(active_agent="CURSO_TEORICO"), specialist=decision) as h:
            with patch(
                "src.application.publicidad_service.PublicidadService.handle_invitation_by_city",
                return_value=True,
            ) as invite_mock:
                result = h.run(text="soy de Nicoya")

        invite_mock.assert_called_once()
        self.assertEqual(invite_mock.call_args.args[1], "Nicoya")
        self.assertEqual(result.replies, [])
        h.clear_mock.assert_called_once()

    def test_city_not_found_reports_and_blocks(self):
        decision = AgentDecision(action="city_invitation", messages=[], city="Atlantis")
        with PipelineHarness(ConversationState(active_agent="CURSO_TEORICO"), specialist=decision) as h:
            with patch(
                "src.application.publicidad_service.PublicidadService.handle_invitation_by_city",
                return_value=False,
            ):
                result = h.run(text="Atlantis")

        self.assertEqual(result.replies, [AgentPipeline.HANDOFF_DEFAULT_MESSAGE])
        h.report_mock.assert_called_once()
        self.assertIn("Atlantis", h.report_mock.call_args.kwargs["problema"])


class DecisionValidationTests(unittest.TestCase):
    def test_invalid_action_and_empty_messages_degrade_safely(self):
        agent = SupervisorAgent()
        decision = agent._validated_decision({"action": "explode", "messages": []}, "hola")
        self.assertEqual(decision.action, "reply")
        self.assertTrue(decision.messages)

    def test_route_with_invalid_target_degrades_to_clarify(self):
        agent = SupervisorAgent()
        decision = agent._validated_decision({"action": "route", "target": "MARTE"}, "hola")
        self.assertEqual(decision.action, "reply")
        self.assertEqual(decision.target, "")
        self.assertTrue(decision.messages)

    def test_specialist_cannot_route_but_can_defer(self):
        agent = SpecialistAgent("CLASES")
        routed = agent._validated_decision({"action": "route", "target": "ALQUILER"}, "hola")
        self.assertEqual(routed.action, "reply")
        deferred = agent._validated_decision({"action": "defer"}, "quiero otra cosa")
        self.assertEqual(deferred.action, "defer")
        self.assertTrue(deferred.report)

    def test_defer_target_is_validated(self):
        agent = SpecialistAgent("GENERAL")
        ok = agent._validated_decision({"action": "defer", "target": "ALQUILER"}, "si")
        self.assertEqual(ok.target, "ALQUILER")
        # Nunca hacia sí mismo ni hacia áreas inexistentes.
        self_target = agent._validated_decision({"action": "defer", "target": "GENERAL"}, "si")
        self.assertEqual(self_target.target, "")
        invalid = agent._validated_decision({"action": "defer", "target": "MARTE"}, "si")
        self.assertEqual(invalid.target, "")

    def test_rag_query_without_token_gets_token_inserted(self):
        agent = SupervisorAgent()
        decision = agent._validated_decision(
            {"action": "reply", "messages": ["¿Seguimos?"], "rag_query": "¿precio del dictamen?"},
            "¿precio del dictamen?",
        )
        self.assertIn("[[rag]]", decision.messages[0])

    def test_handoff_without_report_gets_default_reason(self):
        agent = SpecialistAgent("ALQUILER")
        decision = agent._validated_decision({"action": "handoff", "messages": ["ok"]}, "quiero un humano")
        self.assertTrue(decision.report)

    def test_decide_requires_one_strict_tool_call(self):
        from types import SimpleNamespace
        import json

        fake = SimpleNamespace(usage=None, choices=[SimpleNamespace(
            finish_reason="tool_calls", message=SimpleNamespace(content=None, tool_calls=[
                SimpleNamespace(function=SimpleNamespace(name="responder_cliente", arguments=json.dumps({
                    "mensajes": ["hola"], "pendiente": "",
                })))
            ]))])
        with patch("src.application.unified_agent.settings.OPENAI_API_KEY", "sk-test"), patch(
            "src.application.unified_agent.client.chat.completions.create", return_value=fake
        ) as create_mock:
            decision = SpecialistAgent("GENERAL").decide("hola", ConversationState())
        self.assertEqual(decision.messages, ["hola"])
        kwargs = create_mock.call_args.kwargs
        self.assertEqual(kwargs["tool_choice"], "required")
        self.assertFalse(kwargs["parallel_tool_calls"])
        self.assertNotIn("response_format", kwargs)
        for tool in kwargs["tools"]:
            self.assertTrue(tool["function"]["strict"])
            schema = tool["function"]["parameters"]
            self.assertFalse(schema["additionalProperties"])
            self.assertEqual(set(schema["required"]), set(schema["properties"]))

    def test_followup_and_rag_use_strict_json_schema(self):
        from src.application.rag_service import ANSWER_RESPONSE_FORMAT
        from src.application.unified_agent import FOLLOWUP_RESPONSE_FORMAT

        for fmt in (FOLLOWUP_RESPONSE_FORMAT, ANSWER_RESPONSE_FORMAT):
            self.assertEqual(fmt["type"], "json_schema")
            self.assertTrue(fmt["json_schema"]["strict"])
            schema = fmt["json_schema"]["schema"]
            self.assertFalse(schema["additionalProperties"])
            self.assertEqual(set(schema["required"]), set(schema["properties"]))

    def test_cada_modelo_recibe_solo_los_parametros_que_acepta(self):
        """Mandar el parámetro que no toca no degrada nada: lo TUMBA todo.

        `reasoning_effort` a un gpt-4o y `temperature` a un gpt-5.6 devuelven
        400, así que fallarían TODAS las llamadas y el bot contestaría siempre
        con el fallback genérico. Verificado contra la API real: gpt-5.6-terra
        responde `'temperature' does not support 0 with this model`.
        """
        from src.core.modelos import kwargs_de_decision

        # gpt-5.4: acepta las dos cosas. temperature=0 mantiene el determinismo.
        self.assertEqual(
            kwargs_de_decision("gpt-5.4-mini"),
            {"temperature": 0, "reasoning_effort": "none"},
        )
        self.assertEqual(
            kwargs_de_decision("gpt-5.4-nano"),
            {"temperature": 0, "reasoning_effort": "none"},
        )
        # gpt-5.6: razona, pero rechaza temperature.
        self.assertEqual(kwargs_de_decision("gpt-5.6-terra"), {"reasoning_effort": "none"})
        # gpt-4o: ni siquiera conoce reasoning_effort.
        self.assertEqual(kwargs_de_decision("gpt-4o-mini"), {"temperature": 0})

    def test_sol_normaliza_esfuerzos_no_soportados_y_conserva_los_validos(self):
        from src.core.modelos import kwargs_de_decision

        for esfuerzo in ("", "none", "minimal", "low"):
            with self.subTest(esfuerzo=esfuerzo):
                self.assertEqual(
                    kwargs_de_decision("gpt-6.1-sol", reasoning_effort=esfuerzo),
                    {"reasoning_effort": "low"},
                )
        self.assertEqual(
            kwargs_de_decision("gpt-6.1-sol", reasoning_effort="high"),
            {"reasoning_effort": "high"},
        )

    def test_esfuerzo_supervisor_no_cambia_el_especialista(self):
        fake = MagicMock()
        fake.choices[0].message.content = (
            '{"action": "reply", "messages": ["hola"], "rag_query": "", "pending": "",'
            ' "report": "", "city": "", "target": "", "confidence": 1.0}'
        )
        with patch("src.application.unified_agent.settings.OPENAI_API_KEY", "sk-test"), patch(
            "src.application.unified_agent.settings.OPENAI_REASONING_EFFORT_SUPERVISOR", "high"
        ), patch(
            "src.application.unified_agent.client.chat.completions.create", return_value=fake
        ) as create_mock, patch(
            "src.application.unified_agent.client.responses.create", return_value=fake
        ) as responses_mock, patch.object(SupervisorAgent, "modelo", "gpt-6.1-sol"):
            SupervisorAgent().decide("hola", ConversationState())
            self.assertEqual(responses_mock.call_args.kwargs["reasoning"], {"effort": "high"})
            create_mock.assert_not_called()
            SpecialistAgent("ALQUILER").decide("hola", ConversationState())
            self.assertEqual(create_mock.call_args.kwargs["model"], "gpt-5.4-mini")
            self.assertEqual(create_mock.call_args.kwargs["reasoning_effort"], "none")
            self.assertEqual(create_mock.call_args.kwargs["temperature"], 0)

    def test_cada_agente_usa_el_modelo_de_su_nivel(self):
        """El precio entre niveles difiere hasta 10x: no pueden compartir modelo."""
        from src.application.unified_agent import SpecialistAgent, SupervisorAgent
        from src.core.config import settings

        self.assertEqual(SupervisorAgent().modelo, settings.OPENAI_MODEL_SUPERVISOR)
        self.assertEqual(
            SpecialistAgent("GENERAL").modelo, settings.OPENAI_MODEL_ESPECIALISTA
        )
        self.assertNotEqual(
            settings.OPENAI_MODEL_SUPERVISOR, settings.OPENAI_MODEL_ESPECIALISTA
        )

    def test_no_api_key_falls_back_to_safe_clarify(self):
        agent = SupervisorAgent()
        with patch("src.application.unified_agent.settings.OPENAI_API_KEY", ""):
            decision = agent.decide("hola", ConversationState())
        self.assertEqual(decision.action, "reply")
        self.assertEqual(decision.source, "fallback")


if __name__ == "__main__":
    unittest.main()


class ToolExecutionTests(unittest.TestCase):
    """La API está simulada; las herramientas atraviesan el pipeline real."""

    def decision(self, name, arguments, role="GENERAL"):
        from types import SimpleNamespace
        import json

        completion = SimpleNamespace(usage=None, choices=[SimpleNamespace(
            finish_reason="tool_calls", message=SimpleNamespace(content=None, tool_calls=[
                SimpleNamespace(function=SimpleNamespace(name=name, arguments=json.dumps(arguments)))
            ]))])
        agent = SpecialistAgent(role)
        with patch("src.application.unified_agent.settings.OPENAI_API_KEY", "test"), patch(
            "src.application.unified_agent.client.chat.completions.create", return_value=completion
        ):
            return agent.decide("mensaje del cliente", ConversationState())

    def test_fragment_name_sends_literal_content_from_any_agent(self):
        decision = self.decision("enviar_fragmento", {
            "nombre": "GENERAL.G3", "mensaje_previo": "", "pendiente": "Si tiene cita",
        }, role="TRAMITES")
        self.assertEqual(decision.messages, ["[[frag:GENERAL.G3]]"])
        with PipelineHarness(ConversationState(active_agent="TRAMITES"), specialist=decision) as h:
            result = h.run()
        self.assertEqual(result.replies, get_fragment("GENERAL.G3").messages)

    def test_derivation_transfers_report_without_reply_or_supervisor(self):
        decision = self.decision("derivar_agente", {
            "destino": "ALQUILER", "reporte": "Teórico aprobado; tiene cita y quiere moto en Liberia.",
        })
        self.assertEqual(decision.action, "defer")
        self.assertEqual(decision.messages, [])
        reply = AgentDecision(action="reply", messages=["Continuamos."])
        with PipelineHarness(ConversationState(active_agent="GENERAL"), specialist=[decision, reply]) as h:
            h.run()
        h.supervisor_mock.assert_not_called()
        self.assertEqual(h.specialist_mock.call_args.kwargs["internal_note"], decision.report)

    def test_supervisor_uses_same_derivation_tool(self):
        from types import SimpleNamespace

        response = SimpleNamespace(status="completed", usage=None, output=[
            SimpleNamespace(type="reasoning"),
            SimpleNamespace(
                type="function_call",
                name="derivar_agente",
                arguments='{"destino":"CURSO_TEORICO","reporte":"Pidió información sobre el curso."}',
            ),
        ])
        with patch("src.application.unified_agent.settings.OPENAI_API_KEY", "test"), patch(
            "src.application.unified_agent.client.responses.create", return_value=response
        ) as create, patch.object(SupervisorAgent, "modelo", "gpt-6.1-sol"):
            decision = SupervisorAgent().decide("Sobre el curso teórico", ConversationState())

        self.assertEqual((decision.action, decision.target), ("route", "CURSO_TEORICO"))
        params = create.call_args.kwargs
        self.assertEqual(params["tool_choice"], "required")
        self.assertFalse(params["parallel_tool_calls"])
        self.assertFalse(params["store"])
        self.assertIn("Sobre el curso teórico", params["input"][1]["content"])
        self.assertTrue(all(tool["strict"] and tool["type"] == "function" for tool in params["tools"]))

    def test_knowledge_uses_existing_rag_and_partial_answer_path(self):
        decision = self.decision("consultar_conocimiento", {
            "pregunta": "Precio y requisitos", "consultas": ["Precio", "Requisitos"],
            "mensajes_despues": [], "fragmentos_despues": ["GENERAL.G3"], "pendiente": "Si tiene cita", "cerrar": False,
        })
        answer = MagicMock(has_answer=True, answer="Respuesta respaldada", sources=[], unanswered_queries=[])
        with PipelineHarness(ConversationState(active_agent="GENERAL"), specialist=decision, rag_answer=answer) as h:
            result = h.run("precio y requisitos")
        h.rag_mock.assert_called_once()
        self.assertEqual(result.replies, ["Respuesta respaldada", *get_fragment("GENERAL.G3").messages])
        self.assertEqual(decision.rag_queries, ["Precio", "Requisitos"])

    def test_knowledge_miss_does_not_send_following_fragment(self):
        decision = self.decision("consultar_conocimiento", {
            "pregunta": "Duda sin respaldo", "consultas": [], "mensajes_despues": [],
            "fragmentos_despues": ["GENERAL.G3"], "pendiente": "", "cerrar": False,
        })
        with PipelineHarness(ConversationState(active_agent="GENERAL"), specialist=decision) as h:
            result = h.run()
        self.assertNotIn(get_fragment("GENERAL.G3").messages[0], result.replies)
        self.assertIsNone(result.reminder)

    def test_human_handoff_creates_report_and_pauses_bot(self):
        decision = self.decision("handoff_asesor", {
            "reporte": "Cliente envió comprobante; requiere revisión humana.", "mensajes": [],
        })
        with PipelineHarness(ConversationState(active_agent="GENERAL"), specialist=decision) as h:
            result = h.run()
        h.report_mock.assert_called_once()
        h.block_repo.block_user.assert_called_once()
        self.assertEqual(result.replies, [AgentPipeline.HANDOFF_DEFAULT_MESSAGE])
        h.supervisor_mock.assert_not_called()

    def test_bad_arguments_never_execute_an_operation(self):
        for name, arguments in (
            ("enviar_fragmento", {"nombre": "GENERAL.NO_EXISTE", "mensaje_previo": "", "pendiente": ""}),
            ("derivar_agente", {"destino": "GENERAL", "reporte": "No debe derivarse a sí mismo"}),
            ("derivar_agente", {"destino": "MARTE", "reporte": "Destino inventado"}),
            ("handoff_asesor", {"mensajes": []}),
            ("responder_cliente", {"mensajes": ["[[frag:GENERAL.G3]]"], "pendiente": ""}),
            ("responder_cliente", {"mensajes": ["Hola"], "pendiente": "", "extra": True}),
            ("herramienta_inventada", {}),
        ):
            with self.subTest(name=name, arguments=arguments):
                decision = self.decision(name, arguments)
                self.assertEqual(decision.source, "fallback_after_error")
                self.assertEqual(decision.messages, [SAFE_CLARIFY_MESSAGE])

    def test_missing_multiple_or_truncated_calls_fail_safely(self):
        from types import SimpleNamespace
        for finish, calls in (("stop", []), ("length", []), ("tool_calls", [object(), object()])):
            with self.subTest(finish=finish):
                completion = SimpleNamespace(usage=None, choices=[SimpleNamespace(
                    finish_reason=finish, message=SimpleNamespace(content="Texto fuera de herramienta", tool_calls=calls),
                )])
                with patch("src.application.unified_agent.settings.OPENAI_API_KEY", "test"), patch(
                    "src.application.unified_agent.client.chat.completions.create", return_value=completion
                ):
                    decision = SpecialistAgent("GENERAL").decide("hola", ConversationState())
                self.assertEqual(decision.source, "fallback_after_error")
                self.assertEqual(decision.messages, [SAFE_CLARIFY_MESSAGE])

    def test_empty_project_catalog_does_not_offer_invented_names(self):
        from src.application.agent_tools import decision_tools
        with patch("src.infrastructure.repositories.fragmentos_repository.disponibles", return_value=[]):
            tools = decision_tools("GENERAL")
        names = [t["function"]["name"] for t in tools]
        self.assertNotIn("enviar_fragmento", names)
        rag = next(t["function"] for t in tools if t["function"]["name"] == "consultar_conocimiento")
        self.assertNotIn("fragmentos_despues", rag["parameters"]["properties"])

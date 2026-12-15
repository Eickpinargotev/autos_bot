"""Pipeline conversacional (supervisor / workers), orquestado con LangGraph.

Un turno = una decisión LLM del agente que corresponde + guardrails
deterministas en los nodos. El SUPERVISOR coordina (saludo, ambiguo, queja,
WIN, cierre, dudas sueltas) y enruta; cada ESPECIALISTA ejecuta su área con
su propio playbook y el catálogo común del proyecto.

Grafo por turno (routing pegajoso: con especialista activo se entra directo):

    load_state ──┬─(sin especialista)→ supervisor ──┬─ route ──→ specialist
                 └─(especialista activo)→ specialist│              │
                        ▲            (defer, 1 vez) │◄─────────────┘
                        └────────────────────────────
    supervisor/specialist ──┬─ city_invitation ─→ END
                            └─ expand (fragmentos/RAG + anti-bucle)
                                   ├─ reply   ─→ END
                                   ├─ handoff ─→ END
                                   └─ close   ─→ END
"""

from src.infrastructure.repositories import conversation_audit_repository as audit

import re
from dataclasses import dataclass, field
from typing import Any, TypedDict

from langgraph.graph import END, StateGraph

from src.application.fragment_catalog import (
    SPECIALIST_AREAS,
    allowed_fragments,
    get_fragment,
    resolve_variant,
)
from src.application.rag_service import RagAnswer, RagService
from src.application.unified_agent import (
    RAG_TOKEN,
    QUOTA_HANDOFF_SOURCE,
    SERVICE_UNAVAILABLE_MESSAGE,
    aclaracion_segura,
    AgentDecision,
    SpecialistAgent,
    SupervisorAgent,
)
from src.core.config import settings
from src.core.consultas_rag import normalizar_consultas
from src.domain.entities import Channel
from src.infrastructure.logging.tool_call_logger import ToolCallLogger
from src.infrastructure.repositories.conversation_state_repo import ConversationState, ConversationStateRepo
from src.infrastructure.repositories.postgres_user_repo import PostgresUserRepo
from src.infrastructure.repositories.report_repository import ReportRepository
from src.infrastructure.repositories import clientes_whatsapp_repo, instrucciones_repository
from src.application.runtime_context import datos_publicidad, publicidad_ya_atendida
from src.infrastructure.repositories.unanswered_question_repository import UnansweredQuestionRepository


FRAG_TOKEN_RE = re.compile(r"\[\[frag:([A-Za-z0-9_.]+)\]\]")

AGENT_FLOW = "AGENT"
SUPERVISOR_ROLE = "SUPERVISOR"
# Máximo de áreas que pueden intentar el mismo turno antes de degradar a una
# aclaración segura (anti ping-pong supervisor↔especialistas).
MAX_AREAS_PER_TURN = 2


@dataclass
class TurnResult:
    replies: list[str] = field(default_factory=list)
    reminder: dict[str, Any] | None = None
    fragmentos: dict[str, str] = field(default_factory=dict)


@dataclass
class _ExpandedTurn:
    replies: list[str] = field(default_factory=list)
    history_messages: list[str] = field(default_factory=list)
    fragmentos: dict[str, str] = field(default_factory=dict)
    fragment_report: str = ""
    rag_missed: bool = False
    rag_processed: bool = False
    rag_mismatch: bool = False


class AgentGraphState(TypedDict, total=False):
    channel: str
    user_id: str
    user_name: str
    text: str
    stored: ConversationState
    decision: AgentDecision
    decider: str
    area: str
    tried_areas: list[str]
    internal_note: str
    agentes: dict[str, str]
    neutro: bool
    rag_habilitado: bool
    perfil_configurado: bool
    turn: _ExpandedTurn
    replies: list[str]
    reminder: dict[str, Any] | None
    fragmentos: dict[str, str]


class AgentPipeline:
    HANDOFF_DEFAULT_MESSAGE = "En un momento le escribirá un asesor especializado para atender su caso."
    CLOSE_DEFAULT_MESSAGE = "Con gusto, quedo atento si necesita algo más."
    RAG_FALLBACK_MESSAGE = (
        "Por ahora no tengo esa información disponible. "
        "Si gusta, puedo contactar a un asesor especializado para que le ayude con esa duda."
    )
    RAG_CLARIFY_MESSAGE = "¿Con qué parte necesita ayuda ahora?"
    LOOP_REPORT = (
        "Anti-bucle: el agente iba a enviar por tercera vez el mismo mensaje; "
        "se deriva para atención manual."
    )

    def __init__(self):
        self.supervisor = SupervisorAgent()
        self.specialists = {area: SpecialistAgent(area) for area in SPECIALIST_AREAS}
        self.rag = RagService()
        self.graph = self._build_graph()

    def run(
        self,
        channel: Channel | str,
        user_id: str,
        text: str,
        user_name: str = "Desconocido",
    ) -> TurnResult:
        channel_value = channel.value if isinstance(channel, Channel) else channel
        neutro = clientes_whatsapp_repo.es_recepcion_simple()
        agentes = instrucciones_repository.subagentes_activos()
        rag = instrucciones_repository.rag_habilitado() if agentes is not None else not neutro

        result = self.graph.invoke({
            "channel": channel_value,
            "user_id": user_id,
            "user_name": user_name,
            "text": text,
            "tried_areas": [],
            "internal_note": "",
            "agentes": ({} if neutro else {area: area for area in SPECIALIST_AREAS}) if agentes is None else agentes,
            "perfil_configurado": agentes is not None or neutro,
            "neutro": neutro,
            "rag_habilitado": rag,
        })
        return TurnResult(
            replies=result.get("replies", []),
            reminder=result.get("reminder"),
            fragmentos=result.get("fragmentos", {}),
        )

    # ------------------------------------------------------------------
    # Construcción del grafo
    # ------------------------------------------------------------------

    def _build_graph(self):
        graph = StateGraph(AgentGraphState)
        graph.add_node("load_state", self._load_state)
        graph.add_node("supervisor", self._supervisor)
        graph.add_node("specialist", self._specialist)
        graph.add_node("expand", self._expand)
        graph.add_node("reply", self._reply)
        graph.add_node("handoff", self._handoff)
        graph.add_node("close", self._close)
        graph.add_node("city_invitation", self._city_invitation)

        graph.set_entry_point("load_state")
        graph.add_conditional_edges(
            "load_state",
            self._entry_route,
            {"supervisor": "supervisor", "specialist": "specialist"},
        )
        graph.add_conditional_edges(
            "supervisor",
            self._after_decision,
            {"specialist": "specialist", "city_invitation": "city_invitation", "expand": "expand"},
        )
        graph.add_conditional_edges(
            "specialist",
            self._after_decision,
            {
                "supervisor": "supervisor",
                "specialist": "specialist",  # defer con destino directo
                "city_invitation": "city_invitation",
                "expand": "expand",
            },
        )
        graph.add_conditional_edges(
            "expand",
            self._after_expand,
            {"reply": "reply", "handoff": "handoff", "close": "close"},
        )
        for terminal in ("reply", "handoff", "close", "city_invitation"):
            graph.add_edge(terminal, END)
        return graph.compile()

    def _entry_route(self, state: AgentGraphState) -> str:
        active = state["stored"].active_agent
        if active in state.get("agentes", SPECIALIST_AREAS):
            return "specialist"
        return "supervisor"

    def _after_decision(self, state: AgentGraphState) -> str:
        decision = state["decision"]
        if decision.action == "route":
            return "specialist"
        if decision.action == "defer":
            # Defer con destino válido: pasa DIRECTO al otro especialista (sin
            # llamada extra al supervisor). Sin destino, coordina el supervisor.
            return "specialist" if decision.target else "supervisor"
        if decision.action == "city_invitation":
            return "city_invitation"
        return "expand"

    def _after_expand(self, state: AgentGraphState) -> str:
        action = state["decision"].action
        if action in {"handoff", "close"}:
            return action
        return "reply"

    # ------------------------------------------------------------------
    # Nodos de decisión
    # ------------------------------------------------------------------

    def _load_state(self, state: AgentGraphState) -> AgentGraphState:
        stored = ConversationStateRepo.get(state["channel"], state["user_id"])
        user_name = state.get("user_name") or "Desconocido"
        if user_name != "Desconocido":
            stored.user_name = user_name
        update: AgentGraphState = {"stored": stored}
        if stored.active_agent in state.get("agentes", SPECIALIST_AREAS):
            update["area"] = stored.active_agent
        return update

    def _supervisor(self, state: AgentGraphState) -> AgentGraphState:
        agente = self.supervisor
        if state.get("perfil_configurado"):
            agente = agente.en_proyecto(
                state["agentes"], rag=state["rag_habilitado"],
                neutro=state["neutro"], publicidad=not state["neutro"],
            )
        decision = agente.decide(
            state["text"],
            state["stored"],
            client_id=state["user_id"],
            canal=state["channel"],
            internal_note=state.get("internal_note", ""),
        )
        tried = state.get("tried_areas", [])
        # Anti ping-pong: no re-enrutar a un área que ya intentó este turno,
        # ni encadenar más de MAX_AREAS_PER_TURN especialistas por turno.
        if decision.action == "route" and (
            decision.target not in state.get("agentes", SPECIALIST_AREAS)
            or decision.target in tried or len(tried) >= MAX_AREAS_PER_TURN
        ):
            decision = AgentDecision(
                action="reply",
                messages=[aclaracion_segura(state["neutro"])],
                pending="Qué servicio necesita el cliente",
                source="guardrail_reroute",
            )
        update: AgentGraphState = {"decision": decision, "decider": SUPERVISOR_ROLE}
        if decision.action == "route":
            update["area"] = decision.target
            update["internal_note"] = decision.report
        return update

    def _specialist(self, state: AgentGraphState) -> AgentGraphState:
        area = state["area"]
        agente = self.specialists.get(area)
        if agente is None:
            agente = SpecialistAgent(area)
        if state.get("perfil_configurado"):
            historico = not state["neutro"] and area in SPECIALIST_AREAS
            destinos = {codigo: nombre for codigo, nombre in state["agentes"].items() if codigo != area}
            agente = agente.en_proyecto(
                destinos if historico else {}, rag=state["rag_habilitado"],
                neutro=not historico, publicidad=historico, devolver=True, recepcion_simple=state["neutro"],
            )
        decision = agente.decide(
            state["text"],
            state["stored"],
            client_id=state["user_id"],
            canal=state["channel"],
            internal_note=state.get("internal_note", ""),
        )
        tried = [*state.get("tried_areas", []), area]
        update: AgentGraphState = {
            "decision": decision,
            "decider": area,
            "tried_areas": tried,
        }
        if decision.action == "defer":
            # Destino directo solo si es un área nueva y no se agotó el tope
            # por turno; si no, el defer cae al supervisor (sin destino).
            if decision.target and (
                decision.target not in state.get("agentes", SPECIALIST_AREAS)
                or decision.target in tried or len(tried) >= MAX_AREAS_PER_TURN
            ):
                decision.target = ""
            if decision.target:
                update["area"] = decision.target
                update["internal_note"] = decision.report
            else:
                update["internal_note"] = (
                    f"El especialista de {area} devolvió el turno: {decision.report} "
                    f"No vuelvas a enrutar a {area} en este turno."
                )
        return update

    # ------------------------------------------------------------------
    # Expansión + guardrails
    # ------------------------------------------------------------------

    def _expand(self, state: AgentGraphState) -> AgentGraphState:
        decision = state["decision"]
        allowed = allowed_fragments(state.get("decider", SUPERVISOR_ROLE))
        turn = self._expand_messages(
            decision,
            state["stored"],
            state["user_id"],
            state["channel"],
            allowed,
            current_message=state["text"], rag_habilitado=state.get("rag_habilitado", True),
        )

        # El primer reenvío es válido. La tercera vez se deriva a una persona.
        if (
            decision.action == "reply" and not turn.rag_mismatch
            and self._is_repeating(turn.history_messages, state["stored"])
        ):
            decision = AgentDecision(action="handoff", messages=[], report=self.LOOP_REPORT)
            turn = _ExpandedTurn(
                replies=[self.HANDOFF_DEFAULT_MESSAGE],
                history_messages=[self.HANDOFF_DEFAULT_MESSAGE],
            )
        return {"decision": decision, "turn": turn}

    def _expand_messages(
        self,
        decision: AgentDecision,
        stored: ConversationState,
        user_id: str,
        channel_value: str,
        allowed: set[str],
        current_message: str = "",
        rag_habilitado: bool = True,
    ) -> _ExpandedTurn:
        turn = _ExpandedTurn()
        for message in decision.messages:
            if turn.rag_missed:
                # La duda del cliente quedó sin respaldo: no lo empujamos con
                # más pasos del proceso mientras su duda sigue abierta.
                break
            if RAG_TOKEN in message:
                if not rag_habilitado:
                    aclaracion = "Por ahora no tengo esa información confirmada."
                    turn.replies.append(aclaracion)
                    turn.history_messages.append(aclaracion)
                    turn.rag_missed = True
                    continue
                if turn.rag_processed:
                    continue
                turn.rag_processed = True
                self._expand_rag(
                    message, decision, stored, user_id, channel_value, turn,
                    current_message=current_message,
                )
                continue
            self._expand_fragments(message, user_id, channel_value, turn, allowed)
        self._dedupe_turn(turn)
        return turn

    @staticmethod
    def _dedupe_turn(turn: _ExpandedTurn):
        """Elimina mensajes idénticos dentro del MISMO turno.

        Dos partes del turno pueden terminar con el mismo texto. Se conserva
        la primera para que el cliente no la reciba dos veces.
        """
        seen: set[str] = set()
        replies: list[str] = []
        for msg in turn.replies:
            key = msg.strip().lower()
            if key in seen:
                continue
            seen.add(key)
            replies.append(msg)
        turn.replies = replies

        seen_history: set[str] = set()
        history: list[str] = []
        for msg in turn.history_messages:
            key = msg.strip().lower()
            if key in seen_history:
                continue
            seen_history.add(key)
            history.append(msg)
        turn.history_messages = history

    def _expand_fragments(
        self,
        message: str,
        user_id: str,
        channel_value: str,
        turn: _ExpandedTurn,
        allowed: set[str],
    ):
        pos = 0
        emitted_any = False
        for match in FRAG_TOKEN_RE.finditer(message):
            prefix = message[pos:match.start()].strip()
            if prefix:
                turn.replies.append(prefix)
                turn.history_messages.append(prefix)
            base_id = match.group(1)
            # El catálogo es común a todos los agentes del proyecto.
            # Los nombres inexistentes o inactivos se descartan.
            if base_id in allowed:
                fragment_id = resolve_variant(base_id, user_id, channel_value)
                fragment = get_fragment(fragment_id)
                if fragment and fragment.messages:
                    turn.replies.extend(fragment.messages)
                    for parte in fragment.messages:
                        turn.fragmentos.setdefault(parte, fragment_id)
                    turn.history_messages.append(f"[[frag:{fragment_id}]]")
                    if fragment.report:
                        turn.fragment_report = fragment.report
                    emitted_any = True
            pos = match.end()
        suffix = message[pos:].strip()
        if suffix:
            turn.replies.append(suffix)
            turn.history_messages.append(suffix)
            emitted_any = True
        if not emitted_any and not FRAG_TOKEN_RE.search(message) and message.strip():
            turn.replies.append(message.strip())
            turn.history_messages.append(message.strip())

    def _expand_rag(
        self,
        message: str,
        decision: AgentDecision,
        stored: ConversationState,
        user_id: str,
        channel_value: str,
        turn: _ExpandedTurn,
        current_message: str = "",
    ):
        question = decision.rag_query or message.replace(RAG_TOKEN, "").strip()
        answer = self._answer_rag(
            user_id, channel_value, question, stored,
            current_message=current_message,
            search_queries=decision.rag_queries,
        )
        matches = getattr(answer, "query_matches_message", True)
        if matches is False:
            reply = self.CLOSE_DEFAULT_MESSAGE if decision.action == "close" else self.RAG_CLARIFY_MESSAGE
            turn.replies = [reply]
            turn.history_messages = [reply]
            turn.fragment_report = ""
            turn.rag_missed = True
            turn.rag_mismatch = True
            return
        if answer.has_answer:
            turn.replies.append(answer.answer)
            turn.history_messages.append(answer.answer)
            pendientes = normalizar_consultas(getattr(answer, "unanswered_queries", []))
            for pendiente in pendientes:
                self._create_unanswered_question(
                    user_id, channel_value, pendiente, current_message,
                    response_message=answer.answer,
                )
            # No continuar con reservas ni recordatorios si sigue faltando una
            # parte de lo que pidió el cliente, aunque sí recibió datos útiles.
            turn.rag_missed = bool(pendientes)
            return
        if matches is not None:
            for pendiente in normalizar_consultas(getattr(answer, "unanswered_queries", [])) or [question]:
                self._create_unanswered_question(user_id, channel_value, pendiente, current_message)
        turn.replies.append(self.RAG_FALLBACK_MESSAGE)
        turn.history_messages.append(self.RAG_FALLBACK_MESSAGE)
        turn.rag_missed = True

    def _answer_rag(
        self, user_id: str, channel_value: str, question: str,
        stored: ConversationState, current_message: str = "",
        search_queries: list[str] | None = None,
    ):
        consultas = normalizar_consultas(search_queries)
        extra = {"search_queries": consultas} if consultas else {}
        if clientes_whatsapp_repo.modo_publicidad(channel_value) == "conversacional":
            datos = datos_publicidad(channel_value, user_id)
            if datos:
                extra["publicidad"] = datos
        call = lambda: self.rag.answer_question(
            question,
            context=f"{AGENT_FLOW}",
            last_question=stored.last_question,
            conversation_history=stored.conversation_history,
            client_id=user_id,
            canal=channel_value,
            current_message=current_message,
            **extra,
        )
        if not user_id or not channel_value:
            return call()
        return ToolCallLogger.record(
            client_id=user_id,
            canal=channel_value,
            tool_name="rag.answer_question",
            input_data={
                "question": question,
                "context": AGENT_FLOW,
                "last_question": stored.last_question,
                "history_turns": len(stored.conversation_history),
                "current_message": current_message,
                "search_queries": consultas,
            },
            output_mapper=lambda answer: {
                "query_matches_message": (
                    answer.query_matches_message if isinstance(answer, RagAnswer) else True
                ),
                "has_answer": bool(answer.has_answer),
                "answer": answer.answer,
                "sources": answer.sources,
                "unanswered_queries": normalizar_consultas(getattr(answer, "unanswered_queries", [])),
            },
            text_mapper=lambda answer: f"RAG respondió: {bool(answer.has_answer)}",
            call=call,
        )

    def _create_unanswered_question(self, user_id: str, channel_value: str, question: str,
                                    current_message: str = "", response_message: str | None = None):
        if not user_id or not channel_value:
            UnansweredQuestionRepository.create(question)
            return
        ToolCallLogger.record(
            client_id=user_id,
            canal=channel_value,
            tool_name="unanswered_question.create",
            input_data={"question": question},
            output_mapper=lambda result: {"created": bool(result)},
            text_mapper=lambda result: f"Pregunta sin respuesta registrada: {bool(result)}",
            call=lambda: UnansweredQuestionRepository.create(
                question, client_id=user_id, canal=channel_value,
                current_message=current_message,
                fallback_message=self.RAG_FALLBACK_MESSAGE if response_message is None else response_message,
            ),
        )

    @staticmethod
    def _is_repeating(history_messages: list[str], stored: ConversationState) -> bool:
        current = tuple(m.strip().lower() for m in history_messages if m.strip())
        if not current:
            return False
        previous = [
            tuple(str(m).strip().lower() for m in entry.get("bot", []) or [] if str(m).strip())
            for entry in stored.conversation_history[-settings.AGENT_HISTORY_LIMIT:]
        ]
        # El código identifica el fragmento aunque cambie la frase introductoria
        # o haya otras consultas entre un envío y el siguiente.
        fragments = {part for part in current if FRAG_TOKEN_RE.fullmatch(part)}
        if any(sum(code in turn for turn in previous) >= 2 for code in fragments):
            return True
        # Para texto libre, solo cuentan respuestas recientes idénticas y completas.
        return previous[-2:].count(current) >= 2

    # ------------------------------------------------------------------
    # Nodos de acción
    # ------------------------------------------------------------------

    def _reply(self, state: AgentGraphState) -> AgentGraphState:
        stored = state["stored"]
        decision = state["decision"]
        turn = state["turn"]
        decider = state.get("decider", SUPERVISOR_ROLE)

        # El reporte del fragmento recién enviado manda; si no hubo, se
        # conserva el que ya estaba pendiente (una duda lateral no lo borra).
        pending_report = turn.fragment_report or stored.pending_report
        pending = decision.pending
        if turn.rag_mismatch:
            pending = ""
        elif turn.rag_missed:
            pending = pending or stored.last_question

        user_name = state.get("user_name") or "Desconocido"
        new_state = ConversationState(
            flow=AGENT_FLOW,
            node="",
            last_question=pending,
            awaiting_reply=bool(pending or pending_report),
            pending_report=pending_report,
            last_messages=turn.replies,
            user_name=user_name if user_name != "Desconocido" else stored.user_name,
            reminder_level=0,
            conversation_history=self._append_history(
                stored.conversation_history, state["text"], turn.history_messages, "agent_reply", pending, decider
            ),
            # Routing pegajoso: el especialista que respondió se queda con la
            # conversación; una respuesta del supervisor no fija especialista.
            active_agent=decider if decider in state.get("agentes", SPECIALIST_AREAS) else "",
        )
        ConversationStateRepo.set(state["channel"], state["user_id"], new_state)

        # El recordatorio inteligente solo se agenda si quedó un paso pendiente
        # y la duda del cliente no quedó abierta (RAG sin respaldo).
        reminder = None
        config_recordatorios = instrucciones_repository.configuracion_recordatorios()
        if pending and not turn.rag_missed and config_recordatorios.get("habilitado", True):
            minutos = max(1, min(int(config_recordatorios.get("intervalo_minutos") or 60), 20160))
            reminder = {"level": 1, "seconds": minutos * 60}
        return {"replies": turn.replies, "reminder": reminder, "fragmentos": turn.fragmentos}

    def _handoff(self, state: AgentGraphState) -> AgentGraphState:
        decision = state["decision"]
        turn = state["turn"]
        replies = turn.replies or [self.HANDOFF_DEFAULT_MESSAGE]
        reason = decision.report or f"El agente derivó a un asesor: {state['text'][:240]}"
        confirmar = decision.source == QUOTA_HANDOFF_SOURCE
        creado, error = self._create_report_and_block(
            state["channel"], state["user_id"], state.get("user_name") or "", state["stored"], reason,
            confirmar=confirmar,
        )
        if confirmar and not creado:
            return {"replies": [SERVICE_UNAVAILABLE_MESSAGE] if error else []}
        return {"replies": replies}

    def _close(self, state: AgentGraphState) -> AgentGraphState:
        turn = state["turn"]
        replies = turn.replies or [self.CLOSE_DEFAULT_MESSAGE]
        ConversationStateRepo.clear(state["channel"], state["user_id"])
        return {"replies": replies}

    def _city_invitation(self, state: AgentGraphState) -> AgentGraphState:
        from src.application.publicidad_service import PublicidadService

        modo = clientes_whatsapp_repo.modo_publicidad(state["channel"])
        if modo == "desactivada" or (
            modo == "conversacional" and publicidad_ya_atendida(state["channel"], state["user_id"])
        ):
            return {"replies": [aclaracion_segura(state["neutro"])]}

        city_text = state["decision"].city or state["text"]
        user_name = state.get("user_name") or "Desconocido"
        sent = ToolCallLogger.record(
            client_id=state["user_id"],
            canal=state["channel"],
            tool_name="publicidad.handle_invitation_by_city",
            input_data={"city_text": city_text, "user_name": user_name},
            output_mapper=lambda result: {"sent": bool(result)},
            text_mapper=lambda result: f"Publicidad por ciudad enviada: {bool(result)}",
            call=lambda: PublicidadService.handle_invitation_by_city(
                state["user_id"], city_text, user_name, Channel(state["channel"])
            ),
        )
        if sent:
            ConversationStateRepo.clear(state["channel"], state["user_id"])
            return {"replies": []}

        reason = f"No hay ningún mensaje para la ciudad '{city_text}'."
        self._create_report_and_block(state["channel"], state["user_id"], user_name, state["stored"], reason)
        return {"replies": [self.HANDOFF_DEFAULT_MESSAGE]}

    # ------------------------------------------------------------------
    # Efectos compartidos
    # ------------------------------------------------------------------

    def _create_report_and_block(
        self,
        channel_value: str,
        user_id: str,
        user_name: str,
        stored: ConversationState,
        reason: str,
        *,
        confirmar: bool = False,
    ):
        channel = Channel(channel_value)
        horas = clientes_whatsapp_repo.horas_pausa_ia_del_proyecto(por_reporte=True)
        pausa = {"pause_reason": reason, "pause_hours": horas} if confirmar else {}
        with audit.scope(reason_code="agent_handoff"):
            resultado = ReportRepository.create_report(
                nombre=(user_name if user_name and user_name != "Desconocido" else stored.user_name),
                numero=user_id,
                problema=f"[{channel.value}] {reason}",
                link_whatsapp=f"https://wa.me/{user_id}",
                canal=channel.value,
                **pausa,
            )
            if confirmar and not resultado[0]:
                return resultado
            if not confirmar:
                PostgresUserRepo().block_user(user_id, reason=reason, hours=horas, channel=channel)

        from src.application import seguimiento_service

        seguimiento_service.registrar_derivacion(user_id, channel)

        from src.application.runtime_context import clear_user_runtime_context

        clear_user_runtime_context(channel, user_id, cancel_scheduled=False, clear_reports=False)
        return resultado

    @staticmethod
    def _append_history(
        history: list[dict],
        user_message: str,
        bot_messages: list[str],
        turn_type: str,
        pending: str = "",
        agent: str = "",
    ) -> list[dict]:
        updated = [
            *history,
            {
                "flow": AGENT_FLOW,
                "node": "",
                "type": turn_type,
                "agent": agent,
                "user": user_message,
                "bot": bot_messages,
                "pending": pending,
            },
        ]
        return updated[-settings.AGENT_HISTORY_LIMIT:]


# ---------------------------------------------------------------------------
# Punto de entrada del turno conversacional (lo usa el worker de Celery).
# ---------------------------------------------------------------------------
_default_pipeline: AgentPipeline | None = None


def run_agent_turn(
    channel: Channel | str,
    user_id: str,
    text: str,
    user_name: str = "Desconocido",
) -> TurnResult:
    global _default_pipeline
    if _default_pipeline is None:
        _default_pipeline = AgentPipeline()
    return _default_pipeline.run(channel, user_id, text, user_name=user_name)

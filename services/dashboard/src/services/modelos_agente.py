"""Selección por proyecto y valores heredados que se muestran en el editor."""

import os

from src.db import pool

RECOMENDADO = "recomendado"
HEREDADO = "heredado"


def _familia(tipo: str) -> str:
    return "auxiliar" if tipo in ("rag", "recordatorio") else "agente"


def recomendado(tipo: str) -> tuple[str, str]:
    if _familia(tipo) == "auxiliar":
        funcion = "RAG" if tipo == "rag" else "RECORDATORIOS"
        propio = os.getenv(f"OPENAI_MODEL_{funcion}", "").strip()
        modelo = propio or os.getenv("OPENAI_MODEL_AUXILIAR", "gpt-5.4-nano")
        esfuerzo = os.getenv(f"OPENAI_REASONING_EFFORT_{funcion}", "").strip() or (
            "none" if propio else os.getenv("OPENAI_REASONING_EFFORT_AUXILIAR", "none")
        )
    elif tipo == "supervisor":
        modelo = os.getenv("OPENAI_MODEL_SUPERVISOR", "gpt-6.1-sol")
        esfuerzo = os.getenv("OPENAI_REASONING_EFFORT_SUPERVISOR", "low")
    else:
        modelo = os.getenv("OPENAI_MODEL_ESPECIALISTA", "gpt-5.4-mini")
        esfuerzo = os.getenv("OPENAI_REASONING_EFFORT", "none")
    if modelo.startswith("gpt-6.1-sol") and esfuerzo in ("", "none", "minimal"):
        esfuerzo = "low"
    if modelo.startswith("gpt-6.1-terra") and not esfuerzo:
        esfuerzo = "none"
    return modelo, esfuerzo


def para_panel(proyecto_id: int, tipos) -> dict:
    opciones = pool.consultar(
        "SELECT familia, modelo, esfuerzos, retiro FROM opciones_modelo_agente "
        "WHERE retiro IS NULL OR retiro > CURRENT_DATE ORDER BY modelo DESC"
    )
    configurados = {
        fila["tipo"]: fila
        for fila in pool.consultar(
            "SELECT tipo, modelo, esfuerzo FROM proyecto_modelos_agente WHERE proyecto_id = %s",
            (proyecto_id,),
        )
    }
    return {
        tipo: {
            "opciones": [opcion for opcion in opciones if opcion["familia"] == _familia(tipo)],
            "actual": configurados.get(tipo),
            "recomendado": recomendado(tipo),
        }
        for tipo in tipos
    }


def guardar(cursor, proyecto_id: int, tipo: str, modelo: str, esfuerzo: str | None) -> bool:
    heredar_modelo = modelo == RECOMENDADO
    if heredar_modelo and esfuerzo in (None, HEREDADO):
        cursor.execute(
            "DELETE FROM proyecto_modelos_agente WHERE proyecto_id = %s AND tipo = %s",
            (proyecto_id, tipo),
        )
        return bool(cursor.rowcount)

    efectivo = recomendado(tipo)[0] if heredar_modelo else modelo
    cursor.execute(
        "SELECT esfuerzos FROM opciones_modelo_agente WHERE familia = %s AND modelo = %s "
        "AND (retiro IS NULL OR retiro > CURRENT_DATE)",
        (_familia(tipo), efectivo),
    )
    opcion = cursor.fetchone()
    if opcion and opcion["esfuerzos"] == ["none"] and esfuerzo is None:
        esfuerzo = "none"
    if not opcion or esfuerzo not in opcion["esfuerzos"]:
        raise ValueError("Selecciona un modelo y un nivel de razonamiento compatibles.")
    cursor.execute(
        """
        INSERT INTO proyecto_modelos_agente (proyecto_id, tipo, modelo, esfuerzo)
        VALUES (%s, %s, %s, %s)
        ON CONFLICT (proyecto_id, tipo) DO UPDATE
            SET modelo = EXCLUDED.modelo, esfuerzo = EXCLUDED.esfuerzo
            WHERE (proyecto_modelos_agente.modelo, proyecto_modelos_agente.esfuerzo)
               IS DISTINCT FROM (EXCLUDED.modelo, EXCLUDED.esfuerzo)
        """,
        (proyecto_id, tipo, None if heredar_modelo else modelo, esfuerzo),
    )
    return bool(cursor.rowcount)

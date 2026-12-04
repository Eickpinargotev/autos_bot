"""Catálogo de subagentes de cada proyecto."""

from secrets import token_hex

from src.db import pool


def listar(proyecto_id: int) -> list[dict]:
    return pool.consultar(
        "SELECT tipo, nombre, activo FROM proyecto_subagentes WHERE proyecto_id = %s "
        "ORDER BY CASE tipo WHEN 'general' THEN 0 WHEN 'curso_teorico' THEN 1 WHEN 'alquiler' THEN 2 "
        "WHEN 'clases' THEN 3 WHEN 'dictamen' THEN 4 WHEN 'tramites' THEN 5 ELSE 6 END, nombre, tipo",
        (proyecto_id,),
    )


def _nombre(valor: str) -> str:
    nombre = valor.strip()
    if not nombre or len(nombre) > 120 or "\0" in nombre:
        raise ValueError("Escribe un nombre válido de hasta 120 caracteres.")
    return nombre


def crear(proyecto_id: int, nombre: str) -> dict:
    return pool.consultar_uno(
        "INSERT INTO proyecto_subagentes (proyecto_id, tipo, nombre, activo) "
        "VALUES (%s, %s, %s, FALSE) RETURNING tipo, nombre, activo",
        (proyecto_id, f"sub_{token_hex(6)}", _nombre(nombre)),
    )


def renombrar(proyecto_id: int, tipo: str, nombre: str) -> bool:
    return bool(pool.ejecutar(
        "UPDATE proyecto_subagentes SET nombre = %s WHERE proyecto_id = %s AND tipo = %s",
        (_nombre(nombre), proyecto_id, tipo),
    ))


def cambiar_estado(proyecto_id: int, tipo: str, activo: bool) -> bool:
    return bool(pool.ejecutar(
        "UPDATE proyecto_subagentes SET activo = %s WHERE proyecto_id = %s AND tipo = %s",
        (activo, proyecto_id, tipo),
    ))

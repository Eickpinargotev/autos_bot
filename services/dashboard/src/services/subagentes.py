"""Catálogo de subagentes de cada proyecto."""

from secrets import token_hex

from src.db import pool


def listar(proyecto_id: int) -> list[dict]:
    return pool.consultar(
        """
        SELECT a.tipo, a.nombre, a.descripcion, a.activo,
               GREATEST(a.actualizado_en, prompt.creado_en) AS actualizado_en
        FROM proyecto_subagentes a
        LEFT JOIN proyecto_instrucciones prompt
          ON prompt.proyecto_id = a.proyecto_id AND prompt.tipo = a.tipo AND prompt.activa
        JOIN clientes_whatsapp proyecto ON proyecto.id = a.proyecto_id
        WHERE a.proyecto_id = %s
          AND (proyecto.modo_atencion <> 'recepcion_simple' OR LEFT(a.tipo, 4) = 'sub_')
        ORDER BY CASE a.tipo WHEN 'general' THEN 0 WHEN 'curso_teorico' THEN 1 WHEN 'alquiler' THEN 2
                 WHEN 'clases' THEN 3 WHEN 'dictamen' THEN 4 WHEN 'tramites' THEN 5 ELSE 6 END,
                 a.nombre, a.tipo
        """,
        (proyecto_id,),
    )


def _nombre(valor: str) -> str:
    nombre = valor.strip()
    if not nombre or len(nombre) > 120 or "\0" in nombre:
        raise ValueError("Escribe un nombre válido de hasta 120 caracteres.")
    return nombre


def _descripcion(valor: str) -> str:
    descripcion = valor.strip()
    if not descripcion or len(descripcion) > 240 or "\0" in descripcion:
        raise ValueError("Escribe una descripción de hasta 240 caracteres.")
    return descripcion


def crear(proyecto_id: int, nombre: str, descripcion: str) -> dict:
    return pool.consultar_uno(
        "INSERT INTO proyecto_subagentes (proyecto_id, tipo, nombre, descripcion, activo) "
        "VALUES (%s, %s, %s, %s, FALSE) RETURNING tipo, nombre, descripcion, activo, actualizado_en",
        (proyecto_id, f"sub_{token_hex(6)}", _nombre(nombre), _descripcion(descripcion)),
    )


def actualizar_datos(proyecto_id: int, tipo: str, nombre: str, descripcion: str | None) -> None:
    nombre = _nombre(nombre)
    descripcion = _descripcion(descripcion) if descripcion is not None else None
    pool.ejecutar(
        """
        UPDATE proyecto_subagentes
        SET nombre = %s, descripcion = COALESCE(%s, descripcion), actualizado_en = NOW()
        WHERE proyecto_id = %s AND tipo = %s
          AND (nombre, descripcion) IS DISTINCT FROM (%s, COALESCE(%s, descripcion))
        """,
        (nombre, descripcion, proyecto_id, tipo, nombre, descripcion),
    )


def cambiar_estado(proyecto_id: int, tipo: str, activo: bool) -> bool:
    return bool(pool.ejecutar(
        "UPDATE proyecto_subagentes SET activo = %s, actualizado_en = NOW() "
        "WHERE proyecto_id = %s AND tipo = %s AND activo IS DISTINCT FROM %s",
        (activo, proyecto_id, tipo, activo),
    ))

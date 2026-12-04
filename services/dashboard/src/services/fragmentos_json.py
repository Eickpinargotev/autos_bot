"""Respaldo e importación del catálogo vigente de fragmentos de un proyecto."""

from typing import Annotated, Literal

import psycopg2.extras
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from src.db import pool
from src.services import fragmentos

LIMITE_ARCHIVO = 2 * 1024 * 1024

Codigo = Annotated[str, Field(min_length=1, max_length=60, pattern=r"^[a-zA-Z0-9_]+$")]


class _Modelo(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")


class _Fragmento(_Modelo):
    codigo: Codigo
    activo: bool
    mensajes: list[str] = Field(min_length=1)
    reporte: str
    retomar: str
    variante_de: str | None
    condicion_variante: Literal["", "cliente_registrado"]


class _Categoria(_Modelo):
    codigo: Codigo
    nombre: str = Field(max_length=120)
    activa: bool
    fragmentos: list[_Fragmento]


class _Respaldo(_Modelo):
    formato: Literal["fragmentos"]
    version: Literal[1]
    proyecto_id: int
    categorias: list[_Categoria]


def exportar(proyecto_id: int) -> str:
    catalogo = fragmentos.listar(proyecto_id)
    referencias = {
        f["id"]: f["fragment_id"] for categoria in catalogo for f in categoria["fragmentos"]
    }
    respaldo = _Respaldo(
        formato="fragmentos", version=1, proyecto_id=proyecto_id,
        categorias=[
            _Categoria(
                codigo=categoria["codigo"], nombre=categoria["nombre"], activa=categoria["activa"],
                fragmentos=[
                    _Fragmento(
                        codigo=f["codigo"], activo=f["activo"], mensajes=f["mensajes"],
                        reporte=f["reporte"], retomar=f["retomar"],
                        variante_de=referencias.get(f["variante_de_id"]),
                        condicion_variante=f["condicion_variante"],
                    )
                    for f in categoria["fragmentos"]
                ],
            )
            for categoria in catalogo
        ],
    )
    return respaldo.model_dump_json(indent=2)


def _leer_archivo(archivo: bytes, proyecto_id: int) -> _Respaldo:
    if len(archivo) > LIMITE_ARCHIVO:
        raise ValueError("El archivo supera el límite de 2 MB.")
    try:
        respaldo = _Respaldo.model_validate_json(archivo.decode("utf-8-sig"))
    except (UnicodeError, ValidationError, RecursionError) as exc:
        raise ValueError("Selecciona un JSON UTF-8 válido descargado desde Fragmentos.") from exc
    if respaldo.proyecto_id != proyecto_id:
        raise ValueError("El archivo pertenece a otro proyecto.")
    categorias = set()
    for categoria in respaldo.categorias:
        clave = categoria.codigo.lower()
        if clave in categorias:
            raise ValueError(f"Categoría duplicada: {categoria.codigo}.")
        categorias.add(clave)
        if "\0" in categoria.nombre:
            raise ValueError(f"Nombre inválido en la categoría {categoria.codigo}.")
        codigos = set()
        for f in categoria.fragmentos:
            referencia = f"{categoria.codigo}.{f.codigo}"
            if f.codigo.lower() in codigos:
                raise ValueError(f"Fragmento duplicado: {referencia}.")
            codigos.add(f.codigo.lower())
            if any(not mensaje.strip() for mensaje in f.mensajes) or any(
                "\0" in texto for texto in [*f.mensajes, f.reporte, f.retomar]
            ):
                raise ValueError(f"Mensajes inválidos en {referencia}.")
            if bool(f.variante_de) != bool(f.condicion_variante):
                raise ValueError(f"Variante inválida en {referencia}.")
    return respaldo


def _validar_catalogo(cur, proyecto_id, categorias, actuales, recibidas, nuevos):
    por_id = {f["id"]: ref for ref, f in actuales.items()}
    referencias = {ref: por_id.get(f["variante_de_id"]) for ref, f in actuales.items()}
    referencias.update({ref: f.variante_de for ref, f in nuevos.items()})
    for ref, f in nuevos.items():
        if f.variante_de is not None and (
            not f.variante_de or f.variante_de == ref or f.variante_de not in referencias
            or referencias[f.variante_de] is not None
        ):
            raise ValueError(f"Variante inválida en {ref}: el fragmento base debe existir.")
    categorias_existentes = {codigo.lower(): codigo for codigo in categorias}
    for codigo in recibidas:
        if codigo not in categorias and codigo.lower() in categorias_existentes:
            raise ValueError(f"Usa el código existente {categorias_existentes[codigo.lower()]} en el archivo.")
    existentes = {ref.lower(): ref for ref in actuales}
    for ref in nuevos:
        if ref not in actuales and ref.lower() in existentes:
            raise ValueError(f"Usa el código existente {existentes[ref.lower()]} en el archivo.")
    for ref, actual in actuales.items():
        f = nuevos.get(ref)
        if f and (
            f.variante_de != por_id.get(actual["variante_de_id"])
            or f.condicion_variante != actual["condicion_variante"]
        ):
            raise ValueError(f"El archivo cambia la relación de variante de {ref}.")
        categoria = ref.split(".", 1)[0]
        categoria_recibida = recibidas.get(categoria)
        activa_antes = categorias[categoria]["activa"] and actual["activo"]
        activa_despues = (
            (categoria_recibida.activa if categoria_recibida else categorias[categoria]["activa"])
            and (f.activo if f else actual["activo"])
        )
        if activa_antes and not activa_despues and fragmentos.referencias_activas(proyecto_id, ref, cursor=cur):
            raise ValueError(f"{ref} está en uso por un prompt activo y no se puede archivar.")


def _guardar_categorias(cur, proyecto_id, recibidas, actuales, usuario, cuenta):
    ids = {}
    for codigo, categoria in recibidas.items():
        actual = actuales.get(codigo)
        if actual is None:
            cur.execute(
                "INSERT INTO fragmento_categorias (proyecto_id, codigo, nombre, activa, creado_por) "
                "VALUES (%s, %s, %s, %s, %s) RETURNING id",
                (proyecto_id, codigo, categoria.nombre, categoria.activa, usuario),
            )
            ids[codigo] = cur.fetchone()["id"]
            cuenta["creados"] += 1
            continue
        ids[codigo] = actual["id"]
        if (categoria.nombre, categoria.activa) == (actual["nombre"], actual["activa"]):
            cuenta["sin_cambios"] += 1
            continue
        cur.execute(
            "UPDATE fragmento_categorias SET nombre = %s, activa = %s, actualizado_en = NOW() "
            "WHERE proyecto_id = %s AND id = %s",
            (categoria.nombre, categoria.activa, proyecto_id, actual["id"]),
        )
        cuenta["actualizados"] += 1
    return ids


def _guardar_fragmentos(cur, proyecto_id, nuevos, actuales, categorias, usuario, cuenta):
    ids = {ref: f["id"] for ref, f in actuales.items()}
    for ref, f in sorted(nuevos.items(), key=lambda item: (item[1].variante_de is not None, item[0])):
        actual = actuales.get(ref)
        contenido = (f.mensajes, f.reporte.strip(), f.retomar.strip())
        if actual is None:
            cur.execute(
                "INSERT INTO agente_fragmentos "
                "(proyecto_id, categoria_id, codigo, activo, variante_de_id, condicion_variante, creado_por) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING id",
                (proyecto_id, categorias[ref.split(".", 1)[0]], f.codigo, f.activo,
                 ids.get(f.variante_de), f.condicion_variante, usuario),
            )
            ids[ref] = cur.fetchone()["id"]
            fragmentos._insertar_version(cur, proyecto_id, ids[ref], *contenido, usuario)
            if f.variante_de is None:
                cur.execute(
                    "INSERT INTO agente_fragmento_asignaciones (proyecto_id, fragmento_id, agente) "
                    "SELECT %s, %s, unnest(%s::text[])",
                    (proyecto_id, ids[ref], list(fragmentos.AGENTES)),
                )
            cuenta["creados"] += 1
            continue
        cambio_version = contenido != (actual["mensajes"], actual["reporte"], actual["retomar"])
        cambio_estado = f.activo != actual["activo"]
        if cambio_version:
            fragmentos._insertar_version(cur, proyecto_id, actual["id"], *contenido, usuario)
        if cambio_estado:
            cur.execute(
                "UPDATE agente_fragmentos SET activo = %s, actualizado_en = NOW() "
                "WHERE proyecto_id = %s AND id = %s",
                (f.activo, proyecto_id, actual["id"]),
            )
        cuenta["actualizados" if cambio_version or cambio_estado else "sin_cambios"] += 1


def importar(proyecto_id: int, archivo: bytes, usuario: str) -> dict[str, int]:
    respaldo = _leer_archivo(archivo, proyecto_id)
    recibidas = {categoria.codigo: categoria for categoria in respaldo.categorias}
    nuevos = {
        f"{categoria.codigo}.{f.codigo}": f
        for categoria in respaldo.categorias for f in categoria.fragmentos
    }
    cuenta = {"creados": 0, "actualizados": 0, "sin_cambios": 0}
    usuario = str(usuario)[:120]
    with pool.conexion(autocommit=False) as conn:
        with conn, conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            # Serializa cargas del mismo proyecto y usa el mismo candado
            # por fragmento que las ediciones y restauraciones del panel.
            fragmentos.bloquear_catalogo(cur, proyecto_id)
            cur.execute(
                "SELECT id FROM agente_fragmentos WHERE proyecto_id = %s ORDER BY id",
                (proyecto_id,),
            )
            for fila in cur.fetchall():
                cur.execute("SELECT pg_advisory_xact_lock(%s, %s)", (proyecto_id, fila["id"]))
            catalogo = fragmentos.listar(proyecto_id, cursor=cur)
            categorias = {c["codigo"]: c for c in catalogo}
            actuales = {f["fragment_id"]: f for c in catalogo for f in c["fragmentos"]}
            _validar_catalogo(cur, proyecto_id, categorias, actuales, recibidas, nuevos)
            ids = _guardar_categorias(cur, proyecto_id, recibidas, categorias, usuario, cuenta)
            _guardar_fragmentos(cur, proyecto_id, nuevos, actuales, ids, usuario, cuenta)
    return cuenta

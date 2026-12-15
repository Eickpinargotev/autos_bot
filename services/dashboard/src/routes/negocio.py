"""Panel del NEGOCIO: lo que administra nuestro cliente, no nosotros.

Aquí «cliente» significa la persona que le escribe al bot. Todo lo de este
módulo depende de `requiere_negocio`: el administrador no ve estas páginas en
su menú porque no son su trabajo, y entra a ellas suplantando al negocio desde
`/admin/negocios/{id}` (que deja registro de quién entró).

Las conversaciones también viven aquí: son datos del proyecto. El administrador
solo llega a ellas entrando a la cuenta del negocio, con la suplantación auditada.
"""

from urllib.parse import quote

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import JSONResponse, RedirectResponse, Response, StreamingResponse

from src.services import conversation_audit
from src.core import security
from src.core.plantillas import fecha_del_proyecto, render, render_fragmento
from src.services import (
    bloqueos as bloqueos_temporales,
    bloqueos_permanentes,
    bot_interno,
    clientes_whatsapp,
    diagnostico_conversacion,
    fragmentos,
    fragmentos_json,
    instrucciones,
    modelos_agente,
    subagentes,
    trazabilidad,
)

router = APIRouter()


def _proyecto_del_usuario(usuario: dict) -> dict:
    if usuario.get("_proyecto"):
        return usuario["_proyecto"]
    proyecto = clientes_whatsapp.por_usuario(usuario["id"])
    if not proyecto:
        raise HTTPException(status_code=404, detail="Esta cuenta no está vinculada a un proyecto")
    usuario["_proyecto"] = proyecto
    return proyecto


# --- Instrucciones comerciales del agente -----------------------------------

@router.get("/agente/fragmentos")
def fragmentos_del_agente(request: Request, usuario=Depends(security.requiere_negocio)):
    proyecto = _proyecto_del_usuario(usuario)
    abierto = request.query_params.get("abierto", "")
    return render(
        request, "fragmentos.html", usuario,
        categorias=fragmentos.listar(proyecto["id"]),
        agentes=fragmentos.AGENTES,
        nombres_agentes=fragmentos.NOMBRES_AGENTES,
        abierto=int(abierto) if abierto.isdigit() else None,
    )


@router.get("/agente/fragmentos.json")
def descargar_fragmentos(usuario=Depends(security.requiere_negocio)):
    proyecto_id = _proyecto_del_usuario(usuario)["id"]
    return Response(
        fragmentos_json.exportar(proyecto_id),
        media_type="application/json",
        headers={
            "Content-Disposition": f'attachment; filename="proyecto-{proyecto_id}-fragmentos.json"',
            "Cache-Control": "no-store",
        },
    )


@router.post("/agente/fragmentos/importar")
def importar_fragmentos(
    request: Request, archivo: UploadFile = File(...), csrf: str = Form(""),
    usuario=Depends(security.requiere_negocio),
):
    security.verificar_csrf(request, csrf)
    proyecto_id = _proyecto_del_usuario(usuario)["id"]
    try:
        cuenta = fragmentos_json.importar(
            proyecto_id, archivo.file.read(fragmentos_json.LIMITE_ARCHIVO + 1), usuario["usuario"],
        )
    except ValueError as exc:
        return RedirectResponse(f"/agente/fragmentos?error={quote(str(exc))}", status_code=303)
    aviso = (
        f"Catálogo importado. Creados: {cuenta['creados']}. Actualizados: {cuenta['actualizados']}. "
        f"Sin cambios: {cuenta['sin_cambios']}."
    )
    return RedirectResponse(f"/agente/fragmentos?aviso={quote(aviso)}", status_code=303)


@router.get("/agente/fragmentos/{fragmento_id}/detalle")
def detalle_fragmento(request: Request, fragmento_id: int,
                      usuario=Depends(security.requiere_negocio)):
    proyecto = _proyecto_del_usuario(usuario)
    fragmento = fragmentos.obtener(proyecto["id"], fragmento_id)
    if not fragmento:
        raise HTTPException(status_code=404, detail="Ese fragmento no existe")
    return render_fragmento(
        request, "_fragmento_detalle.html", usuario,
        fragmento=fragmento, agentes=fragmentos.AGENTES,
        nombres_agentes=fragmentos.NOMBRES_AGENTES,
    )


@router.get("/agente/fragmentos/{fragmento_id}/historial")
def historial_fragmento(request: Request, fragmento_id: int,
                        usuario=Depends(security.requiere_negocio)):
    proyecto = _proyecto_del_usuario(usuario)
    fragmento = fragmentos.obtener(proyecto["id"], fragmento_id)
    if not fragmento:
        raise HTTPException(status_code=404, detail="Ese fragmento no existe")
    return render_fragmento(
        request, "_fragmento_historial.html", usuario,
        fragmento=fragmento, historial=fragmentos.historial(proyecto["id"], fragmento_id),
    )


@router.post("/agente/fragmentos/categorias")
def crear_categoria_fragmento(request: Request, codigo: str = Form(""), nombre: str = Form(""),
                              csrf: str = Form(""), usuario=Depends(security.requiere_negocio)):
    security.verificar_csrf(request, csrf)
    proyecto = _proyecto_del_usuario(usuario)
    try:
        fragmentos.crear_categoria(proyecto["id"], codigo, nombre, usuario["usuario"])
    except ValueError as exc:
        return RedirectResponse(f"/agente/fragmentos?error={quote(str(exc))}", status_code=303)
    return RedirectResponse("/agente/fragmentos?aviso=Categoría+creada", status_code=303)


@router.post("/agente/fragmentos/categorias/{categoria_id}")
def editar_categoria_fragmento(request: Request, categoria_id: int, nombre: str = Form(""),
                               csrf: str = Form(""), usuario=Depends(security.requiere_negocio)):
    security.verificar_csrf(request, csrf)
    proyecto = _proyecto_del_usuario(usuario)
    try:
        if not fragmentos.renombrar_categoria(proyecto["id"], categoria_id, nombre):
            raise ValueError("Esa categoría no existe.")
    except ValueError as exc:
        return RedirectResponse(f"/agente/fragmentos?error={quote(str(exc))}", status_code=303)
    return RedirectResponse("/agente/fragmentos?aviso=Categoría+actualizada", status_code=303)


@router.post("/agente/fragmentos/categorias/{categoria_id}/fragmentos")
def crear_fragmento(request: Request, categoria_id: int, codigo: str = Form(""),
                    mensajes: list[str] = Form(...), reporte: str = Form(""),
                    agentes: list[str] = Form(default=[]), csrf: str = Form(""),
                    usuario=Depends(security.requiere_negocio)):
    security.verificar_csrf(request, csrf)
    proyecto = _proyecto_del_usuario(usuario)
    try:
        creado = fragmentos.crear_fragmento(
            proyecto["id"], categoria_id, codigo, mensajes, reporte, agentes, usuario["usuario"]
        )
    except ValueError as exc:
        return RedirectResponse(f"/agente/fragmentos?error={quote(str(exc))}", status_code=303)
    return RedirectResponse(f"/agente/fragmentos?abierto={creado['id']}&aviso=Fragmento+creado", status_code=303)


@router.post("/agente/fragmentos/{fragmento_id}")
def guardar_fragmento(request: Request, fragmento_id: int,
                      mensajes: list[str] = Form(...), reporte: str = Form(""),
                      agentes: list[str] = Form(default=[]), csrf: str = Form(""),
                      usuario=Depends(security.requiere_negocio)):
    security.verificar_csrf(request, csrf)
    proyecto = _proyecto_del_usuario(usuario)
    try:
        fragmentos.guardar_fragmento(
            proyecto["id"], fragmento_id, mensajes, reporte, agentes, usuario["usuario"]
        )
    except ValueError as exc:
        return RedirectResponse(
            f"/agente/fragmentos?abierto={fragmento_id}&error={quote(str(exc))}", status_code=303
        )
    return RedirectResponse(
        f"/agente/fragmentos?abierto={fragmento_id}&aviso=Nueva+versión+guardada", status_code=303
    )


@router.post("/agente/fragmentos/{fragmento_id}/versiones/{version}/restaurar")
def restaurar_fragmento(request: Request, fragmento_id: int, version: int,
                        csrf: str = Form(""), usuario=Depends(security.requiere_negocio)):
    security.verificar_csrf(request, csrf)
    proyecto = _proyecto_del_usuario(usuario)
    if not fragmentos.restaurar(proyecto["id"], fragmento_id, version, usuario["usuario"]):
        raise HTTPException(status_code=404, detail="Esa versión no pertenece a tu proyecto")
    return RedirectResponse(
        f"/agente/fragmentos?abierto={fragmento_id}&aviso=Versión+restaurada", status_code=303
    )


@router.post("/agente/fragmentos/{fragmento_id}/estado")
def estado_fragmento(request: Request, fragmento_id: int, accion: str = Form(""),
                     csrf: str = Form(""), usuario=Depends(security.requiere_negocio)):
    security.verificar_csrf(request, csrf)
    proyecto = _proyecto_del_usuario(usuario)
    try:
        if accion == "reactivar":
            fragmentos.reactivar_fragmento(proyecto["id"], fragmento_id)
            aviso = "Fragmento reactivado"
        else:
            fragmentos.archivar_fragmento(proyecto["id"], fragmento_id)
            aviso = "Fragmento archivado"
    except ValueError as exc:
        return RedirectResponse(
            f"/agente/fragmentos?abierto={fragmento_id}&error={quote(str(exc))}", status_code=303
        )
    return RedirectResponse(f"/agente/fragmentos?aviso={quote(aviso)}", status_code=303)


@router.post("/agente/fragmentos/categorias/{categoria_id}/estado")
def archivar_categoria_fragmento(request: Request, categoria_id: int, csrf: str = Form(""),
                                 accion: str = Form(""),
                                 usuario=Depends(security.requiere_negocio)):
    security.verificar_csrf(request, csrf)
    proyecto = _proyecto_del_usuario(usuario)
    try:
        if accion == "reactivar":
            fragmentos.reactivar_categoria(proyecto["id"], categoria_id)
            aviso = "Categoría reactivada"
        else:
            fragmentos.archivar_categoria(proyecto["id"], categoria_id)
            aviso = "Categoría archivada"
    except ValueError as exc:
        return RedirectResponse(f"/agente/fragmentos?error={quote(str(exc))}", status_code=303)
    return RedirectResponse(f"/agente/fragmentos?aviso={quote(aviso)}", status_code=303)

def _validar_prompt_del_perfil(proyecto: dict, tipo: str):
    meta = instrucciones.metadatos_del_proyecto(proyecto["id"]).get(tipo)
    if meta is None:
        raise HTTPException(status_code=404, detail="Opción no disponible para este proyecto")
    return meta


@router.get("/agente/instrucciones")
def instrucciones_del_agente(request: Request, usuario=Depends(security.requiere_negocio)):
    proyecto = _proyecto_del_usuario(usuario)
    agentes = subagentes.listar(proyecto["id"])
    metadatos = instrucciones.metadatos_del_proyecto(proyecto["id"], catalogo=agentes)
    prompts = instrucciones.activas_para_panel(proyecto["id"], metadatos)
    config_recordatorios = instrucciones.configuracion_recordatorios(proyecto["id"])
    minutos = int(config_recordatorios.get("intervalo_minutos") or 60)
    config_recordatorios["cantidad"] = minutos // 60 if minutos % 60 == 0 else minutos
    config_recordatorios["unidad"] = "horas" if minutos % 60 == 0 else "minutos"
    return render(
        request, "instrucciones.html", usuario,
        prompts={tipo: {"activa": prompts[tipo], "meta": meta} for tipo, meta in metadatos.items()},
        modelos=modelos_agente.para_panel(proyecto["id"], metadatos),
        tipos=metadatos, agentes=agentes, rag_habilitado=proyecto.get("rag_habilitado", False),
        config_recordatorios=config_recordatorios, limite=instrucciones.LIMITE,
        abierto=request.query_params.get("abierto"),
    )


@router.post("/agente/subagentes")
def crear_subagente(
    request: Request, nombre: str = Form(...), descripcion: str = Form(""),
    csrf: str = Form(""), usuario=Depends(security.requiere_negocio),
):
    security.verificar_csrf(request, csrf)
    proyecto = _proyecto_del_usuario(usuario)
    try:
        subagentes.crear(proyecto["id"], nombre, descripcion)
    except ValueError as exc:
        return RedirectResponse(f"/agente/instrucciones?error={quote(str(exc))}", status_code=303)
    return RedirectResponse("/agente/instrucciones?aviso=Subagente+creado", status_code=303)


@router.post("/agente/subagentes/{tipo}")
def configurar_subagente(
    request: Request, tipo: str, nombre: str = Form(""), accion: str = Form(...),
    descripcion: str | None = Form(None),
    csrf: str = Form(""), usuario=Depends(security.requiere_negocio),
):
    security.verificar_csrf(request, csrf)
    proyecto = _proyecto_del_usuario(usuario)
    if tipo not in {a["tipo"] for a in subagentes.listar(proyecto["id"])}:
        raise HTTPException(status_code=404, detail="Subagente inexistente")
    try:
        if accion == "renombrar":
            subagentes.actualizar_datos(proyecto["id"], tipo, nombre, descripcion)
        elif accion in {"activar", "desactivar"}:
            activo = accion == "activar"
            if activo and tipo.startswith("sub_") and not instrucciones.activa(proyecto["id"], tipo)["contenido"]:
                raise ValueError("Guarda las instrucciones del subagente antes de activarlo.")
            subagentes.cambiar_estado(proyecto["id"], tipo, activo)
        else:
            raise ValueError("Acción no válida.")
    except ValueError as exc:
        return RedirectResponse(f"/agente/instrucciones?error={quote(str(exc))}", status_code=303)
    return RedirectResponse(
        f"/agente/instrucciones?abierto={quote(tipo)}&aviso=Subagente+actualizado", status_code=303
    )


@router.post("/agente/rag/configuracion")
def configurar_rag(request: Request, habilitado: str = Form(""), csrf: str = Form(""),
                   usuario=Depends(security.requiere_negocio)):
    security.verificar_csrf(request, csrf)
    proyecto = _proyecto_del_usuario(usuario)
    clientes_whatsapp.configurar_rag(proyecto["id"], habilitado == "1")
    return RedirectResponse("/agente/instrucciones?aviso=Configuración+de+RAG+guardada", status_code=303)


@router.get("/agente/prompts.json")
def descargar_prompts(usuario=Depends(security.requiere_negocio)):
    proyecto = _proyecto_del_usuario(usuario)
    return Response(
        instrucciones.exportar(proyecto),
        media_type="application/json",
        headers={
            "Content-Disposition": f'attachment; filename="proyecto-{proyecto["id"]}-prompts.json"',
            "Cache-Control": "no-store",
        },
    )


@router.post("/agente/prompts/importar")
def importar_prompts(
    request: Request,
    archivo: UploadFile = File(...),
    csrf: str = Form(""),
    usuario=Depends(security.requiere_negocio),
):
    security.verificar_csrf(request, csrf)
    proyecto = _proyecto_del_usuario(usuario)
    try:
        cambios = instrucciones.importar(
            proyecto["id"], archivo.file.read(instrucciones.LIMITE_ARCHIVO + 1), usuario["usuario"],
        )
    except ValueError as exc:
        return RedirectResponse(f"/agente/instrucciones?error={quote(str(exc))}", status_code=303)
    if cambios == 1:
        aviso = "Se activó una nueva versión de un prompt."
    elif cambios:
        aviso = f"Se activaron nuevas versiones de {cambios} prompts."
    else:
        aviso = "Los prompts vigentes ya coinciden con el archivo."
    return RedirectResponse(f"/agente/instrucciones?aviso={quote(aviso)}", status_code=303)


@router.get("/agente/prompts/{tipo}/historial")
def historial_del_agente(
    request: Request, tipo: str, usuario=Depends(security.requiere_negocio)
):
    proyecto = _proyecto_del_usuario(usuario)
    meta = _validar_prompt_del_perfil(proyecto, tipo)
    try:
        historial = instrucciones.historial(proyecto["id"], tipo)
    except (ValueError, KeyError) as exc:
        raise HTTPException(status_code=404, detail="Tipo de agente desconocido") from exc
    return render_fragmento(
        request, "_historial_prompt.html", usuario,
        tipo=tipo, historial=historial, meta=meta,
    )


@router.post("/agente/prompts/{tipo}")
def guardar_instrucciones(
    request: Request,
    tipo: str,
    contenido: str = Form(""),
    modelo: str | None = Form(None),
    esfuerzo: str | None = Form(None),
    csrf: str = Form(""),
    usuario=Depends(security.requiere_negocio),
):
    security.verificar_csrf(request, csrf)
    proyecto = _proyecto_del_usuario(usuario)
    _validar_prompt_del_perfil(proyecto, tipo)
    try:
        resultado = instrucciones.guardar(
            proyecto["id"], contenido, usuario["usuario"], tipo,
            seleccion=(modelo, esfuerzo) if modelo is not None else None,
        )
    except ValueError as exc:
        return RedirectResponse(f"/agente/instrucciones?error={quote(str(exc))}", status_code=303)
    aviso = "Sin+cambios" if resultado.get("sin_cambios") else "Configuración+guardada"
    return RedirectResponse(f"/agente/instrucciones?aviso={aviso}", status_code=303)


@router.post("/agente/prompts/{tipo}/{version}/activar")
def restaurar_instrucciones(
    request: Request,
    tipo: str,
    version: int,
    csrf: str = Form(""),
    usuario=Depends(security.requiere_negocio),
):
    security.verificar_csrf(request, csrf)
    proyecto = _proyecto_del_usuario(usuario)
    _validar_prompt_del_perfil(proyecto, tipo)
    try:
        restaurada = instrucciones.activar(proyecto["id"], version, usuario["usuario"], tipo)
    except ValueError:
        restaurada = None
    if not restaurada:
        raise HTTPException(status_code=404, detail="Esa versión no pertenece a tu proyecto")
    return RedirectResponse("/agente/instrucciones?aviso=Versión+restaurada", status_code=303)


@router.post("/agente/recordatorios/configuracion")
def guardar_configuracion_recordatorios(
    request: Request,
    habilitado: str = Form(""),
    cantidad: str = Form(""),
    unidad: str = Form(""),
    maximo_recordatorios: str = Form(""),
    csrf: str = Form(""),
    usuario=Depends(security.requiere_negocio),
):
    security.verificar_csrf(request, csrf)
    proyecto = _proyecto_del_usuario(usuario)
    _validar_prompt_del_perfil(proyecto, "recordatorio")
    try:
        instrucciones.guardar_configuracion_recordatorios(
            proyecto["id"], bool(habilitado), cantidad, unidad, usuario["usuario"],
            maximo_recordatorios=maximo_recordatorios,
        )
    except ValueError as exc:
        return RedirectResponse(f"/agente/instrucciones?error={quote(str(exc))}", status_code=303)
    return RedirectResponse(
        "/agente/instrucciones?aviso=Configuración+de+recordatorios+guardada",
        status_code=303,
    )


# --- Conversaciones del proyecto --------------------------------------------

def _datos_lista_conversaciones(request: Request, usuario: dict) -> dict:
    proyecto = _proyecto_del_usuario(usuario)
    busqueda = request.query_params.get("q", "")
    cursor = request.query_params.get("cursor", "")
    try:
        pagina = trazabilidad.pagina_conversaciones(
            proyecto["id"], busqueda, cursor, request.query_params.get("hasta", "")
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {
        "proyecto": proyecto,
        "negocio_id": proyecto["id"],
        "busqueda": busqueda,
        "es_continuacion": bool(cursor),
        **pagina,
    }


@router.get("/conversaciones")
def conversaciones(request: Request, usuario=Depends(security.requiere_negocio)):
    return render(request, "conversaciones.html", usuario)


@router.get("/conversaciones/lista")
def conversaciones_lista(request: Request, usuario=Depends(security.requiere_negocio)):
    datos = _datos_lista_conversaciones(request, usuario)
    return render_fragmento(
        request,
        "_conversaciones_items.html" if datos["es_continuacion"] else "_conversaciones_negocio.html",
        usuario,
        **datos,
    )


@router.get("/conversaciones/{canal}/{client_id}")
def conversacion(
    request: Request,
    canal: str,
    client_id: str,
    usuario=Depends(security.requiere_negocio),
):
    proyecto = _proyecto_del_usuario(usuario)
    antes = request.query_params.get("antes", "")
    desde = request.query_params.get("desde", "")
    pagina = trazabilidad.mensajes_de(
        proyecto["id"],
        client_id,
        canal,
        antes_de=int(antes) if antes.isdigit() else None,
        desde_id=int(desde) if desde.isdigit() else None,
        incluir_internos=False,
    )

    if desde.isdigit():
        respuesta = render_fragmento(
            request,
            "_conversacion_burbujas.html",
            usuario,
            proyecto=proyecto,
            mensajes=pagina["mensajes"],
            parcial=True,
        )
        respuesta.headers["X-Chat-Cursor"] = str(pagina["cursor"] or desde)
        if canal == "whatsapp":
            pausa = bloqueos_temporales.estado_de(proyecto["id"], canal, client_id)
            texto_pausa = ""
            if pausa:
                hasta = fecha_del_proyecto(pausa["expires_at"], proyecto)
                texto_pausa = f"IA pausada hasta {hasta}" if hasta else "IA pausada sin fecha"
                if pausa["reason"]:
                    texto_pausa += f" · {pausa['reason'][:55]}"
            respuesta.headers["X-Chat-Pausa"] = quote(texto_pausa, safe="")
        return respuesta

    resumen = trazabilidad.resumen_conversacion(proyecto["id"], client_id, canal)
    if not int(resumen.get("mensajes") or 0) and not int(resumen.get("eventos") or 0):
        raise HTTPException(status_code=404, detail="Esa conversación no pertenece a tu proyecto")
    return render_fragmento(
        request,
        "_conversacion_hilo.html",
        usuario,
        proyecto=proyecto,
        en_el_final=not antes.isdigit(),
        client_id=client_id,
        canal=canal,
        bloqueo_permanente=bloqueos_permanentes.estado_de(proyecto["id"], canal, client_id),
        bloqueo_temporal=bloqueos_temporales.estado_de(proyecto["id"], canal, client_id),
        motivo_anti_bot=bloqueos_temporales.MOTIVO_ANTI_BOT,
        mensajes=pagina["mensajes"],
        hay_mas=pagina["hay_mas"],
        cursor=pagina["cursor"],
        resumen=resumen,
    )


@router.post("/conversaciones/{canal}/{client_id}/responder")
@conversation_audit.actor_from_request
def responder_conversacion(
    request: Request,
    canal: str,
    client_id: str,
    texto: str = Form(""),
    csrf: str = Form(""),
    usuario=Depends(security.requiere_negocio),
):
    security.verificar_csrf(request, csrf)
    proyecto = _proyecto_del_usuario(usuario)
    texto = str(texto or "").strip()
    if canal != "whatsapp":
        error = "Solo se puede responder conversaciones de WhatsApp desde el panel."
    elif not texto:
        error = "El mensaje no puede estar vacío."
    elif len(texto) > 4000:
        error = "El mensaje no puede superar 4000 caracteres."
    else:
        resumen = trazabilidad.resumen_conversacion(proyecto["id"], client_id, canal)
        if not int(resumen.get("mensajes") or 0) and not int(resumen.get("eventos") or 0):
            raise HTTPException(status_code=404, detail="Esa conversación no pertenece a tu proyecto")
        error = bot_interno.responder_como_dueno(proyecto["id"], canal, client_id, texto)

    if request.headers.get("X-Fragmento") == "1":
        return JSONResponse({"ok": not bool(error), "error": error}, status_code=400 if error else 200)
    if error:
        return RedirectResponse(f"/conversaciones?error={quote(error)}", status_code=303)
    return RedirectResponse("/conversaciones?aviso=Mensaje+enviado", status_code=303)


@router.post("/conversaciones/{canal}/{client_id}/diagnostico")
def descargar_diagnostico(
    request: Request,
    canal: str,
    client_id: str,
    csrf: str = Form(""),
    usuario=Depends(security.requiere_negocio),
):
    """Exporta trazas solo para el administrador que está suplantando."""
    security.verificar_csrf(request, csrf)
    if not usuario.get("suplantado_por") or not usuario.get("admin_real_id"):
        raise HTTPException(status_code=403, detail="Esta descarga es exclusiva de administración")
    proyecto = _proyecto_del_usuario(usuario)
    archivo = diagnostico_conversacion.crear_zip(proyecto, client_id, canal)
    if archivo is None:
        raise HTTPException(status_code=404, detail="Esa conversación no pertenece a tu proyecto")
    diagnostico_conversacion.auditar(
        proyecto["id"],
        usuario["admin_real_id"],
        client_id,
        canal,
        request.client.host if request.client else "",
    )
    nombre = "".join(c for c in f"diagnostico-{canal}-{client_id}" if c.isalnum() or c in "-_")
    return StreamingResponse(
        diagnostico_conversacion.transmitir(archivo),
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{nombre}.zip"'},
    )


@router.post("/conversaciones/{canal}/{client_id}/bloqueo")
@conversation_audit.actor_from_request
def bloquear_desde_conversacion(
    request: Request,
    canal: str,
    client_id: str,
    csrf: str = Form(""),
    usuario=Depends(security.requiere_negocio),
):
    security.verificar_csrf(request, csrf)
    proyecto = _proyecto_del_usuario(usuario)
    resumen = trazabilidad.resumen_conversacion(proyecto["id"], client_id, canal)
    if not int(resumen.get("mensajes") or 0) and not int(resumen.get("eventos") or 0):
        raise HTTPException(status_code=404, detail="Esa conversación no pertenece a tu proyecto")
    try:
        bloqueos_permanentes.agregar(proyecto["id"], client_id, usuario["usuario"], canal)
    except ValueError:
        pass
    if request.headers.get("X-Fragmento") == "1":
        return JSONResponse({"ok": True})
    return RedirectResponse("/conversaciones?aviso=Número+bloqueado", status_code=303)


@router.post("/conversaciones/{canal}/{client_id}/bloqueo/eliminar")
@conversation_audit.actor_from_request
def desbloquear_desde_conversacion(
    request: Request,
    canal: str,
    client_id: str,
    csrf: str = Form(""),
    usuario=Depends(security.requiere_negocio),
):
    security.verificar_csrf(request, csrf)
    proyecto = _proyecto_del_usuario(usuario)
    bloqueos_permanentes.eliminar_numero(proyecto["id"], canal, client_id)
    if request.headers.get("X-Fragmento") == "1":
        return JSONResponse({"ok": True})
    return RedirectResponse("/conversaciones?aviso=Número+habilitado", status_code=303)


@router.post("/conversaciones/{canal}/{client_id}/reanudar-ia")
@conversation_audit.actor_from_request
def reanudar_ia(
    request: Request,
    canal: str,
    client_id: str,
    csrf: str = Form(""),
    usuario=Depends(security.requiere_negocio),
):
    security.verificar_csrf(request, csrf)
    proyecto = _proyecto_del_usuario(usuario)
    if not bloqueos_temporales.reanudar_tras_proteccion(proyecto["id"], canal, client_id):
        raise HTTPException(status_code=404, detail="No hay una pausa por protección automática en este chat")
    if request.headers.get("X-Fragmento") == "1":
        return JSONResponse({"ok": True})
    return RedirectResponse("/conversaciones?aviso=Pausa+de+IA+levantada", status_code=303)


@router.post("/conversaciones/{canal}/{client_id}/eliminar")
@conversation_audit.actor_from_request
def eliminar_conversacion(
    request: Request,
    canal: str,
    client_id: str,
    csrf: str = Form(""),
    usuario=Depends(security.requiere_negocio),
):
    security.verificar_csrf(request, csrf)
    proyecto = _proyecto_del_usuario(usuario)
    resumen = trazabilidad.resumen_conversacion(proyecto["id"], client_id, canal)
    if not int(resumen.get("mensajes") or 0) and not int(resumen.get("eventos") or 0):
        raise HTTPException(status_code=404, detail="Esa conversación no pertenece a tu proyecto")
    borrado = trazabilidad.eliminar_conversacion(proyecto["id"], client_id, canal)
    fallo = bot_interno.olvidar_conversacion(proyecto["id"], canal, client_id)
    if request.headers.get("X-Fragmento") == "1":
        return JSONResponse({
            "ok": not bool(fallo),
            "eliminada": True,
            "mensajes": borrado["mensajes"],
            "aviso": fallo or "Conversación eliminada",
        })
    clave = "error" if fallo else "aviso"
    texto = fallo or f"Conversación eliminada ({borrado['mensajes']} mensajes)"
    return RedirectResponse(f"/conversaciones?{clave}={quote(texto)}", status_code=303)


# --- Lista permanente de números bloqueados ----------------------------------

def _datos_bloqueos(request: Request, usuario: dict) -> dict:
    proyecto = _proyecto_del_usuario(usuario)
    busqueda = request.query_params.get("q", "")
    return {
        "proyecto": proyecto,
        "bloqueos": bloqueos_permanentes.listar(proyecto["id"], busqueda),
        "busqueda": busqueda,
    }


@router.get("/configuracion-proyecto/bloqueos")
def bloqueos(request: Request, usuario=Depends(security.requiere_negocio)):
    return render_fragmento(
        request,
        "_configuracion_proyecto_bloqueos.html",
        usuario,
        **_datos_bloqueos(request, usuario),
    )


@router.post("/configuracion-proyecto/bloqueos")
@conversation_audit.actor_from_request
def agregar_bloqueo(
    request: Request,
    numero: str = Form(""),
    csrf: str = Form(""),
    usuario=Depends(security.requiere_negocio),
):
    security.verificar_csrf(request, csrf)
    proyecto = _proyecto_del_usuario(usuario)
    try:
        fila = bloqueos_permanentes.agregar(proyecto["id"], numero, usuario["usuario"])
    except ValueError as exc:
        if request.headers.get("X-Fragmento") == "1":
            return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
        return RedirectResponse(f"/conversaciones?error={quote(str(exc))}", status_code=303)
    aviso = quote(f"Número {fila['numero']} bloqueado")
    if request.headers.get("X-Fragmento") == "1":
        return JSONResponse({"ok": True, "aviso": f"Número {fila['numero']} bloqueado"})
    return RedirectResponse(f"/conversaciones?aviso={aviso}", status_code=303)


@router.post("/configuracion-proyecto/bloqueos/{bloqueo_id}/eliminar")
@conversation_audit.actor_from_request
def eliminar_bloqueo(
    request: Request,
    bloqueo_id: int,
    csrf: str = Form(""),
    usuario=Depends(security.requiere_negocio),
):
    security.verificar_csrf(request, csrf)
    proyecto = _proyecto_del_usuario(usuario)
    if not bloqueos_permanentes.eliminar(proyecto["id"], bloqueo_id):
        raise HTTPException(status_code=404, detail="Ese bloqueo no pertenece a tu proyecto")
    if request.headers.get("X-Fragmento") == "1":
        return JSONResponse({"ok": True, "aviso": "Número eliminado de la lista"})
    return RedirectResponse(
        f"/conversaciones?aviso={quote('Número eliminado de la lista')}", status_code=303
    )


# --- Reportes al asesor -------------------------------------------------------

def _datos_reportes(request: Request, usuario: dict) -> dict:
    proyecto = _proyecto_del_usuario(usuario)
    pendientes = request.query_params.get("pendientes") == "1"
    return {
        "reportes": trazabilidad.listar_reportes(proyecto["id"], solo_pendientes=pendientes),
        "solo_pendientes": pendientes,
        "retencion_dias": trazabilidad.REPORTES_RETENCION_DIAS,
        "retencion_pendientes_dias": trazabilidad.REPORTES_PENDIENTES_RETENCION_DIAS,
    }


@router.get("/reportes")
def reportes(request: Request, usuario=Depends(security.requiere_negocio)):
    return render(request, "reportes.html", usuario, **_datos_reportes(request, usuario))


@router.get("/reportes/lista")
def reportes_lista(request: Request, usuario=Depends(security.requiere_negocio)):
    """La tabla sola, para que un reporte nuevo aparezca sin recargar.

    Es lo que más se espera de esta pantalla: la tienes abierta mientras
    trabajas y el bot deriva una conversación en cualquier momento.
    """
    return render_fragmento(request, "_reportes_lista.html", usuario, **_datos_reportes(request, usuario))


@router.post("/reportes/{reporte_id}/revisado")
def marcar_reporte(
    request: Request, reporte_id: int, csrf: str = Form(""),
    pendientes: str = Form(""), usuario=Depends(security.requiere_negocio)
):
    security.verificar_csrf(request, csrf)
    proyecto = _proyecto_del_usuario(usuario)
    trazabilidad.marcar_reporte_revisado(proyecto["id"], reporte_id)
    filtro = "pendientes=1&" if pendientes == "1" else ""
    return RedirectResponse(url=f"/reportes?{filtro}aviso=Reporte+revisado", status_code=303)


# --- Base de conocimiento del agente ------------------------------------------

@router.get("/conocimiento")
def conocimiento(request: Request, usuario=Depends(security.requiere_negocio)):
    busqueda = request.query_params.get("q", "")
    estado = request.query_params.get("estado", "")
    chunks = trazabilidad.listar_chunks(_proyecto_del_usuario(usuario)["id"], busqueda)
    if estado in {"activo", "inactivo"}:
        chunks = [contenido for contenido in chunks if bool(contenido["activo"]) == (estado == "activo")]
    elif estado == "extenso":
        chunks = [contenido for contenido in chunks if contenido["demasiado_largo"]]
    return render(
        request,
        "rag.html",
        usuario,
        chunks=chunks,
        busqueda=busqueda,
        limite=trazabilidad.LIMITE_CHUNK,
    )


# --- Preguntas que el agente no supo responder --------------------------------

def _datos_preguntas(usuario: dict) -> dict:
    proyecto = _proyecto_del_usuario(usuario)
    return {
        "preguntas": trazabilidad.listar_preguntas_sin_respuesta(proyecto["id"]),
        "retencion_horas": trazabilidad.PREGUNTAS_RETENCION_HORAS,
    }


@router.get("/preguntas")
def preguntas(request: Request, usuario=Depends(security.requiere_negocio)):
    return render(request, "preguntas.html", usuario, **_datos_preguntas(usuario))


@router.get("/preguntas/lista")
def preguntas_lista(request: Request, usuario=Depends(security.requiere_negocio)):
    """La tabla sola: el agente se queda sin respuesta mientras nadie mira."""
    return render_fragmento(request, "_preguntas_lista.html", usuario, **_datos_preguntas(usuario))


@router.post("/preguntas/{pregunta_id}/atendida")
def marcar_pregunta(
    request: Request, pregunta_id: int, csrf: str = Form(""), usuario=Depends(security.requiere_negocio)
):
    security.verificar_csrf(request, csrf)
    proyecto = _proyecto_del_usuario(usuario)
    trazabilidad.marcar_pregunta_atendida(proyecto["id"], pregunta_id)
    aviso = f"Entendido. Se borra sola en {trazabilidad.PREGUNTAS_RETENCION_HORAS} horas."
    return RedirectResponse(url=f"/preguntas?aviso={quote(aviso)}", status_code=303)

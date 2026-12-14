"""Zona del administrador: proyectos, costos reales, incidencias y usuarios.

Todas las rutas de este módulo dependen de `requiere_admin`. Un `cliente` recibe
403 aunque escriba la URL a mano.
"""

import json
import logging
from urllib.parse import quote

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse, Response

from src.core import security
from src.core.config import settings
from src.core.plantillas import render, render_fragmento
from src.services import (
    clientes_whatsapp,
    diagnostico_pregunta,
    instrucciones,
    trazabilidad,
    mensajeria,
    usuarios,
)

log = logging.getLogger("uvicorn.error.autenticacion")

router = APIRouter(prefix="/admin")


# --- Configuración -----------------------------------------------------------

@router.get("/configuracion")
def configuracion(request: Request, usuario=Depends(security.requiere_admin)):
    """Estado del sistema en una sola página, con el enlace a dónde se cambia.

    No edita nada: cada ajuste se cambia donde vive (usuarios o `.env`)
    o en el `.env`. Aquí se ve, junto, qué está puesto y qué falta — que es lo que
    normalmente se busca cuando algo no funciona.

    De los secretos solo se dice si están definidos; su valor no sale nunca.
    """
    cuentas = usuarios.listar()
    return render(
        request,
        "configuracion.html",
        usuario,
        cuentas_total=len(cuentas),
        cuentas_admin=sum(1 for c in cuentas if c["rol"] == security.ROL_ADMIN),
        cuentas_inactivas=sum(1 for c in cuentas if not c["activo"]),
        password_fuera_del_entorno=usuarios.password_fuera_del_entorno(),
        ajustes=settings,
    )


# --- Clientes (los negocios a los que les damos el servicio) -------------------
#
# El perfil administrativo reúne datos agregados, facturación y configuración
# técnica. Para operar el interior del proyecto, soporte usa la suplantación
# auditada de su cuenta.

@router.get("/negocios")
def negocios(request: Request, usuario=Depends(security.requiere_admin)):
    return render(request, "negocios.html", usuario, negocios=clientes_whatsapp.listar())


@router.get("/negocios/{negocio_id}")
def negocio_detalle(request: Request, negocio_id: int, usuario=Depends(security.requiere_admin)):
    negocio = clientes_whatsapp.obtener(negocio_id)
    if not negocio:
        return RedirectResponse(f"/admin/negocios?error={quote('Ese cliente ya no existe')}", status_code=303)
    return render(
        request,
        "negocio.html",
        usuario,
        negocio=negocio,
        # Las fechas de esta página son de este proyecto: se muestran en SU hora.
        proyecto=negocio,
        resumen=clientes_whatsapp.resumen_actividad(negocio_id),
        cuentas=usuarios.cuentas_del_proyecto(negocio_id),
        cuentas_disponibles=usuarios.listar_negocios_sin_vincular(),
        abrir_cuentas=request.query_params.get("seccion") == "cuentas",
        eventos=clientes_whatsapp.EVENTOS_REQUERIDOS,
        eventos_no=clientes_whatsapp.EVENTOS_DESACONSEJADOS,
        zonas=clientes_whatsapp.ZONAS_HORARIAS,
        ajustes=settings,
        estado_wasender=clientes_whatsapp.estado_wasender(negocio.get("wasender_api_key", "")),
        # Último tramo de la miga: «Clientes › Escuela de manejo», con «Clientes»
        # llevando de vuelta al listado.
        miga_final=negocio["nombre"],
    )


@router.get("/negocios/{negocio_id}/prompts.json")
def descargar_prompts(negocio_id: int, usuario=Depends(security.requiere_admin)):
    proyecto = clientes_whatsapp.obtener(negocio_id)
    if not proyecto:
        raise HTTPException(status_code=404, detail="Ese proyecto no existe")

    return Response(
        instrucciones.exportar(proyecto),
        media_type="application/json",
        headers={
            "Content-Disposition": f'attachment; filename="proyecto-{negocio_id}-prompts.json"',
            "Cache-Control": "no-store",
        },
    )


def _preguntas_auditoria(negocio_id: int) -> dict:
    proyecto = clientes_whatsapp.obtener(negocio_id)
    if not proyecto:
        raise HTTPException(status_code=404, detail="Ese proyecto no existe")
    return {
        "proyecto": proyecto,
        "preguntas": trazabilidad.listar_preguntas_sin_respuesta(negocio_id),
        "retencion_horas": trazabilidad.PREGUNTAS_RETENCION_HORAS,
        "url_lista_preguntas": f"/admin/negocios/{negocio_id}/preguntas/lista",
        "miga_final": "Preguntas sin respuesta",
        "miga_padre": {"etiqueta": proyecto["nombre"], "url": f"/admin/negocios/{negocio_id}"},
    }


@router.get("/negocios/{negocio_id}/preguntas")
def preguntas_auditoria(request: Request, negocio_id: int, usuario=Depends(security.requiere_admin)):
    return render(request, "preguntas.html", usuario, **_preguntas_auditoria(negocio_id))


@router.get("/negocios/{negocio_id}/preguntas/lista")
def preguntas_auditoria_lista(request: Request, negocio_id: int, usuario=Depends(security.requiere_admin)):
    return render_fragmento(request, "_preguntas_lista.html", usuario, **_preguntas_auditoria(negocio_id))


@router.get("/negocios/{negocio_id}/preguntas/{pregunta_id}/diagnostico.json")
def descargar_diagnostico_pregunta(
    request: Request, negocio_id: int, pregunta_id: int, usuario=Depends(security.requiere_admin),
):
    proyecto = clientes_whatsapp.obtener(negocio_id)
    if not proyecto:
        raise HTTPException(status_code=404, detail="Ese proyecto no existe")
    datos = diagnostico_pregunta.datos(proyecto, pregunta_id)
    if datos is None:
        raise HTTPException(status_code=404, detail="Esa pregunta no pertenece a este proyecto")
    return Response(
        json.dumps(datos, ensure_ascii=False, indent=2, default=str),
        media_type="application/json",
        headers={"Content-Disposition": f'attachment; filename="pregunta-{pregunta_id}-diagnostico.json"',
                 "Cache-Control": "no-store"},
    )


@router.get("/negocios/{negocio_id}/resumen")
def negocio_resumen(request: Request, negocio_id: int, usuario=Depends(security.requiere_admin)):
    """Las cuatro cifras del perfil, solas.

    Es la pantalla a la que se entra cuando el cliente llama a reclamar: sus
    números tienen que ser los de ahora, no los de cuando se abrió la pestaña.
    """
    negocio = clientes_whatsapp.obtener(negocio_id)
    if not negocio:
        raise HTTPException(status_code=404, detail="Ese cliente ya no existe")
    return render_fragmento(
        request,
        "_negocio_resumen.html",
        usuario,
        negocio=negocio,
        proyecto=negocio,  # las horas, en la zona del proyecto
        resumen=clientes_whatsapp.resumen_actividad(negocio_id),
    )


@router.post("/negocios")
def negocio_crear(
    request: Request,
    nombre: str = Form(...),
    numero: str = Form(""),
    csrf: str = Form(""),
    usuario=Depends(security.requiere_admin),
):
    security.verificar_csrf(request, csrf)
    try:
        creado = clientes_whatsapp.crear(nombre, numero)
    except ValueError as e:
        return RedirectResponse(f"/admin/negocios?error={quote(str(e))}", status_code=303)
    return RedirectResponse(
        f"/admin/negocios/{creado['id']}?aviso={quote('Cliente creado con su webhook')}", status_code=303
    )


async def _buffer_del_formulario(request: Request) -> str | None:
    """Distingue un campo omitido de uno vacío, que restablece la herencia."""
    valor = (await request.form()).get("buffer_segundos")
    return str(valor) if valor is not None else None


@router.post("/negocios/{negocio_id}/config")
def negocio_config(
    request: Request,
    negocio_id: int,
    csrf: str = Form(""),
    nombre: str = Form(""),
    numero: str = Form(""),
    zona_horaria: str = Form(""),
    notas: str = Form(""),
    buffer_segundos: str | None = Depends(_buffer_del_formulario),
    usuario=Depends(security.requiere_admin),
):
    security.verificar_csrf(request, csrf)
    try:
        clientes_whatsapp.actualizar_config(
            negocio_id, nombre=nombre, numero=numero, zona_horaria=zona_horaria,
            notas=notas, buffer_segundos=buffer_segundos,
        )
    except ValueError as e:
        return RedirectResponse(f"/admin/negocios/{negocio_id}?error={quote(str(e))}", status_code=303)
    return RedirectResponse(
        f"/admin/negocios/{negocio_id}?aviso={quote('Configuración guardada')}", status_code=303
    )


@router.post("/negocios/{negocio_id}/wasender")
def negocio_wasender(
    request: Request,
    negocio_id: int,
    csrf: str = Form(""),
    wasender_api_key: str = Form(""),
    wasender_webhook_secret: str = Form(""),
    usuario=Depends(security.requiere_admin),
):
    """Las dos credenciales que WasenderAPI entrega por sesión.

    Solo se escriben: no vuelven a mostrarse en el formulario. Dejar un campo
    vacío significa «no lo cambies», no «bórralo».
    """
    security.verificar_csrf(request, csrf)
    clientes_whatsapp.actualizar_credenciales(
        negocio_id, api_key=wasender_api_key, webhook_secret=wasender_webhook_secret
    )
    return RedirectResponse(
        f"/admin/negocios/{negocio_id}?aviso={quote('Credenciales guardadas')}", status_code=303
    )


def _volver_a_cuentas(negocio_id: int, *, aviso: str = "", error: str = ""):
    mensaje = f"error={quote(error)}" if error else f"aviso={quote(aviso)}"
    return RedirectResponse(f"/admin/negocios/{negocio_id}?seccion=cuentas&{mensaje}", status_code=303)


@router.post("/negocios/{negocio_id}/cuenta")
def negocio_cuenta(
    request: Request, negocio_id: int, usuario_id: int = Form(...),
    csrf: str = Form(""), usuario=Depends(security.requiere_admin),
):
    security.verificar_csrf(request, csrf)
    try:
        clientes_whatsapp.vincular_cuenta(negocio_id, usuario_id)
    except ValueError as error:
        return _volver_a_cuentas(negocio_id, error=str(error))
    return _volver_a_cuentas(negocio_id, aviso="Cuenta vinculada")


@router.post("/negocios/{negocio_id}/cuenta/crear")
def negocio_cuenta_crear(
    request: Request, negocio_id: int, nombre: str = Form(...),
    csrf: str = Form(""), usuario=Depends(security.requiere_admin),
):
    security.verificar_csrf(request, csrf)
    negocio = clientes_whatsapp.obtener(negocio_id)
    if not negocio:
        raise HTTPException(status_code=404, detail="Ese proyecto no existe")
    password = usuarios.generar_password()
    try:
        cuenta = usuarios.crear_para_proyecto(negocio_id, nombre, password)
    except ValueError as error:
        return _volver_a_cuentas(negocio_id, error=str(error))
    return _mostrar_password_provisional(
        request, usuario, cuenta["usuario"], password,
        volver=f"/admin/negocios/{negocio_id}?seccion=cuentas",
    )


@router.post("/negocios/{negocio_id}/cuenta/renombrar")
def negocio_cuenta_renombrar(
    request: Request, negocio_id: int, usuario_id: int = Form(...), nombre: str = Form(...),
    csrf: str = Form(""), usuario=Depends(security.requiere_admin),
):
    security.verificar_csrf(request, csrf)
    try:
        cuenta = usuarios.renombrar(usuario_id, nombre, proyecto_id=negocio_id)
    except ValueError as error:
        return _volver_a_cuentas(negocio_id, error=str(error))
    return _volver_a_cuentas(negocio_id, aviso=f"La cuenta ahora ingresa como «{cuenta['usuario']}»")


@router.post("/negocios/{negocio_id}/cuenta/desvincular")
def negocio_cuenta_desvincular(
    request: Request, negocio_id: int, usuario_id: int = Form(...),
    csrf: str = Form(""), usuario=Depends(security.requiere_admin),
):
    security.verificar_csrf(request, csrf)
    try:
        clientes_whatsapp.desvincular_cuenta(negocio_id, usuario_id)
    except ValueError as error:
        return _volver_a_cuentas(negocio_id, error=str(error))
    return _volver_a_cuentas(negocio_id, aviso="Cuenta desvinculada")


@router.post("/negocios/{negocio_id}/regenerar")
def negocio_regenerar(
    request: Request, negocio_id: int, csrf: str = Form(""), usuario=Depends(security.requiere_admin)
):
    """Regenera el webhook.

    Normalmente el token NO cambia: se le asigna al negocio al crearlo y vive lo
    que viva el negocio. Regenerarlo es la salida cuando se filtró, y tiene
    precio: la URL que esté puesta en WasenderAPI deja de funcionar hasta que se
    pegue la nueva. Por eso la confirmación es explícita.
    """
    security.verificar_csrf(request, csrf)
    clientes_whatsapp.rotar_token(negocio_id)
    return RedirectResponse(
        f"/admin/negocios/{negocio_id}?aviso={quote('Webhook regenerado: pega la URL nueva en WasenderAPI')}",
        status_code=303,
    )


@router.post("/negocios/{negocio_id}/activo")
def negocio_activo(
    request: Request, negocio_id: int, csrf: str = Form(""), usuario=Depends(security.requiere_admin)
):
    security.verificar_csrf(request, csrf)
    fila = clientes_whatsapp.alternar_activo(negocio_id)
    estado = "activado" if (fila or {}).get("activo") else "desactivado"
    return RedirectResponse(
        f"/admin/negocios/{negocio_id}?aviso={quote(f'Cliente {estado}')}", status_code=303
    )


@router.post("/negocios/{negocio_id}/eliminar")
def negocio_eliminar(
    request: Request, negocio_id: int, csrf: str = Form(""), usuario=Depends(security.requiere_admin)
):
    """Elimina el negocio y, con él, su webhook."""
    security.verificar_csrf(request, csrf)
    clientes_whatsapp.eliminar(negocio_id)
    return RedirectResponse(f"/admin/negocios?aviso={quote('Cliente eliminado')}", status_code=303)


# --- Incidencias de envíos ---------------------------------------------------

def _datos_incidencias(request: Request) -> dict:
    abiertas = request.query_params.get("abiertas") == "1"
    return {
        "incidencias": mensajeria.listar_incidencias(solo_abiertas=abiertas),
        "solo_abiertas": abiertas,
    }


@router.get("/incidencias")
def incidencias(request: Request, usuario=Depends(security.requiere_admin)):
    return render(request, "incidencias.html", usuario, **_datos_incidencias(request))


@router.get("/incidencias/lista")
def incidencias_lista(request: Request, usuario=Depends(security.requiere_admin)):
    """Las tarjetas solas, para que una incidencia recién escalada salga sola."""
    return render_fragmento(request, "_incidencias_lista.html", usuario, **_datos_incidencias(request))


@router.post("/incidencias/{incidencia_id}/revisada")
def marcar_incidencia(
    request: Request,
    incidencia_id: int,
    nota: str = Form(""),
    csrf: str = Form(""),
    abiertas: str = Form(""),
    usuario=Depends(security.requiere_admin),
):
    security.verificar_csrf(request, csrf)
    mensajeria.marcar_incidencia_revisada(incidencia_id, nota)
    filtro = "abiertas=1&" if abiertas == "1" else ""
    return RedirectResponse(url=f"/admin/incidencias?{filtro}aviso=Incidencia+revisada", status_code=303)


# --- Usuarios ----------------------------------------------------------------

@router.get("/usuarios")
def listar_usuarios(request: Request, usuario=Depends(security.requiere_admin)):
    return render(
        request,
        "usuarios.html",
        usuario,
        cuentas=usuarios.listar(),
        suplantaciones=usuarios.historial_suplantacion(20),
        password_fuera_del_entorno=usuarios.password_fuera_del_entorno(),
    )


def _mostrar_password_provisional(request, administrador, nombre, password, *, volver="/admin/usuarios"):
    respuesta = render(
        request, "_cuenta_provisional.html", administrador,
        cuenta_nueva=nombre, password_provisional=password, volver=volver,
    )
    respuesta.headers["Cache-Control"] = "no-store"
    respuesta.headers["Referrer-Policy"] = "no-referrer"
    return respuesta


@router.post("/usuarios")
def crear_usuario(
    request: Request,
    nombre: str = Form(...),
    rol: str = Form(...),
    csrf: str = Form(""),
    usuario=Depends(security.requiere_admin),
):
    """Crea la cuenta con una contraseña provisional generada.

    La contraseña se muestra UNA vez, para que se la pases al cliente; después
    solo queda su hash. Si se pierde, la restableces desde esta misma pantalla.
    """
    security.verificar_csrf(request, csrf)
    if usuarios.buscar_por_usuario(nombre.strip()):
        return RedirectResponse(url="/admin/usuarios?error=Ese usuario ya existe.", status_code=303)

    password = usuarios.generar_password()
    try:
        usuarios.crear(nombre, password, rol)
    except ValueError as e:
        return RedirectResponse(url=f"/admin/usuarios?error={e}", status_code=303)

    return _mostrar_password_provisional(request, usuario, nombre.strip(), password)


# --- Entrar a la cuenta de un cliente ---------------------------------------

@router.post("/usuarios/{usuario_id}/entrar")
def entrar_como(
    request: Request, usuario_id: int, csrf: str = Form(""), usuario=Depends(security.requiere_admin)
):
    """Abre el panel del cliente sin usar su contraseña.

    Es la alternativa a guardar una segunda contraseña por cuenta: guardarla
    obligaría a almacenarla de forma recuperable, y quien leyera la base tendría
    las claves de todos. Aquí sigues siendo tú, y el acceso queda registrado.
    """
    security.verificar_csrf(request, csrf)
    objetivo = usuarios.obtener(usuario_id)
    if not usuarios.puede_suplantar(objetivo):
        return RedirectResponse(
            url="/admin/usuarios?error=Solo puedes entrar a cuentas de cliente activas.",
            status_code=303,
        )

    usuarios.iniciar_suplantacion(
        usuario["token"], usuario["id"], usuario_id, ip=request.client.host if request.client else ""
    )
    return RedirectResponse(url="/conversaciones", status_code=303)


@router.post("/usuarios/{usuario_id}/activo")
def alternar_usuario(
    request: Request, usuario_id: int, csrf: str = Form(""), usuario=Depends(security.requiere_admin)
):
    security.verificar_csrf(request, csrf)
    # Desactivarse a sí mismo dejaría el dashboard sin administrador accesible.
    if usuario_id == usuario["id"]:
        return RedirectResponse(
            url="/admin/usuarios?error=No puedes desactivar tu propia cuenta.", status_code=303
        )
    usuarios.alternar_activo(usuario_id)
    return RedirectResponse(url="/admin/usuarios", status_code=303)


@router.post("/usuarios/{usuario_id}/password")
def resetear_password(
    request: Request,
    usuario_id: int,
    csrf: str = Form(""),
    usuario=Depends(security.requiere_admin),
):
    """Genera una contraseña provisional nueva y cierra las sesiones de esa cuenta."""
    security.verificar_csrf(request, csrf)
    objetivo = usuarios.obtener(usuario_id)
    if not objetivo:
        return RedirectResponse(url="/admin/usuarios?error=Esa cuenta no existe.", status_code=303)

    password = usuarios.generar_password()
    try:
        usuarios.cambiar_password(usuario_id, password, provisional=True, desde_panel=True)
    except usuarios.CredencialDesactualizada:
        return RedirectResponse(url="/admin/usuarios?error=Esa cuenta ya no existe.", status_code=303)
    log.info("password_provisional_emitida cuenta_id=%s administrador_id=%s", usuario_id, usuario["id"])
    if usuario_id == usuario["id"]:
        respuesta = _mostrar_password_provisional(request, usuario, objetivo["usuario"], password, volver="/login")
        respuesta.delete_cookie(settings.SESSION_COOKIE_NAME)
        return respuesta
    return _mostrar_password_provisional(request, usuario, objetivo["usuario"], password)

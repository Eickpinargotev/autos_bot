"""Costos reales de operación, visibles exclusivamente para administración."""

from fastapi import APIRouter, Depends, HTTPException, Path, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse, RedirectResponse

from src.core import navegacion, security
from src.core.plantillas import render, render_fragmento
from src.services import facturacion

router = APIRouter()


def _proyecto_costos(negocio_id: int = Path(ge=1, le=2_147_483_647)) -> dict:
    proyectos = facturacion.proyectos_de_consumo(negocio_id)
    if not proyectos:
        raise HTTPException(status_code=404, detail="Proyecto inexistente")
    return proyectos[0]


def _datos_reales(proyecto_id: int | None) -> dict:
    return {
        "totales": facturacion.totales_reales(proyecto_id),
        "categorias": facturacion.desglose_real_por_categoria(proyecto_id),
        "origenes": facturacion.desglose_real_por_origen(proyecto_id),
        "cache": facturacion.ahorro_real_por_cache(proyecto_id),
    }


# El negocio no tiene ruta de consumo. Ocultar solo el enlace no sería una
# barrera: `/factura` dejó de existir para que tampoco se pueda abrir a mano.

@router.get("/admin/costos")
def costos_anterior(usuario=Depends(security.requiere_admin)):
    return RedirectResponse("/admin/negocios", status_code=303)


@router.get("/admin/negocios/{negocio_id}/costos")
def costos(request: Request, usuario=Depends(security.requiere_admin), proyecto=Depends(_proyecto_costos)):
    url_proyecto = f"/admin/negocios/{proyecto['id']}"
    return render(
        request,
        "costos.html",
        usuario,
        url_costos=f"{url_proyecto}/costos",
        nombre_proyecto=proyecto["nombre"],
        migas=[
            *navegacion.migas(True, request.url.path),
            {"etiqueta": proyecto["nombre"], "url": url_proyecto},
        ],
        miga_final="Consumo real",
        historico=facturacion.historico_real_diario(proyecto_id=proyecto["id"]),
        **_datos_reales(proyecto["id"]),
    )


@router.get("/admin/negocios/{negocio_id}/costos/totales")
def costos_totales(request: Request, usuario=Depends(security.requiere_admin), proyecto=Depends(_proyecto_costos)):
    return render_fragmento(
        request,
        "_costos_totales.html",
        usuario,
        **_datos_reales(proyecto["id"]),
    )


@router.get("/admin/negocios/{negocio_id}/costos/diagnostico.json")
def costos_diagnostico(usuario=Depends(security.requiere_admin), proyecto=Depends(_proyecto_costos)):
    return JSONResponse(
        jsonable_encoder(facturacion.diagnostico_real_diario(proyecto["id"])),
        headers={
            "Content-Disposition": 'attachment; filename="diagnostico-consumo.json"',
            "Cache-Control": "no-store",
        },
    )

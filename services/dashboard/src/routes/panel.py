"""Costos reales de operación, visibles exclusivamente para administración."""

from fastapi import APIRouter, Depends, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse

from src.core import security
from src.core.plantillas import render, render_fragmento
from src.services import facturacion

router = APIRouter()


def _datos_reales() -> dict:
    return {
        "totales": facturacion.totales_reales(),
        "categorias": facturacion.desglose_real_por_categoria(),
        "origenes": facturacion.desglose_real_por_origen(),
        "cache": facturacion.ahorro_real_por_cache(),
    }


# El negocio no tiene ruta de consumo. Ocultar solo el enlace no sería una
# barrera: `/factura` dejó de existir para que tampoco se pueda abrir a mano.

@router.get("/admin/costos")
def costos(request: Request, usuario=Depends(security.requiere_admin)):
    return render(
        request,
        "costos.html",
        usuario,
        historico=facturacion.historico_real_diario(),
        **_datos_reales(),
    )


@router.get("/admin/costos/totales")
def costos_totales(request: Request, usuario=Depends(security.requiere_admin)):
    return render_fragmento(
        request,
        "_costos_totales.html",
        usuario,
        **_datos_reales(),
    )


@router.get("/admin/costos/diagnostico.json")
def costos_diagnostico(usuario=Depends(security.requiere_admin)):
    return JSONResponse(
        jsonable_encoder(facturacion.diagnostico_real_diario()),
        headers={
            "Content-Disposition": 'attachment; filename="diagnostico-consumo.json"',
            "Cache-Control": "no-store",
        },
    )

import json
from urllib.parse import parse_qs, urlsplit

import pytest

from src.services import clientes_whatsapp, fragmentos, fragmentos_json, instrucciones
from tests.conftest import token_csrf


def _fragmento(codigo, **cambios):
    return {
        "codigo": codigo, "activo": True, "mensajes": ["Texto con tildes y emojis 🦷"],
        "reporte": "", "retomar": "", "variante_de": None, "condicion_variante": "",
        **cambios,
    }


def _respaldo(proyecto_id, *registros, activa=True):
    return {
        "formato": "fragmentos", "version": 1, "proyecto_id": proyecto_id,
        "categorias": [{"codigo": "DENTAL", "nombre": "Atención", "activa": activa, "fragmentos": list(registros)}],
    }


def _cargar(proyecto_id, respaldo):
    return fragmentos_json.importar(proyecto_id, json.dumps(respaldo).encode(), "dueño")


def test_respaldo_reversible_con_variantes_y_archivados():
    proyecto_id = clientes_whatsapp.crear("Dental", modo_atencion="recepcion_simple")["id"]
    respaldo = _respaldo(
        proyecto_id,
        _fragmento("A_VARIANTE", variante_de="DENTAL.Z_BASE", condicion_variante="cliente_registrado"),
        _fragmento("Z_BASE", mensajes=["Uno", "  Dos 🦷"], reporte="Avisar", retomar="Retomar", activo=False),
    )
    assert _cargar(proyecto_id, respaldo) == {"creados": 3, "actualizados": 0, "sin_cambios": 0}
    assert json.loads(fragmentos_json.exportar(proyecto_id)) == respaldo
    assert _cargar(proyecto_id, respaldo) == {"creados": 0, "actualizados": 0, "sin_cambios": 3}

    categoria = fragmentos.listar(proyecto_id)[0]
    variante, base = categoria["fragmentos"]
    assert variante["variante_de_id"] == base["id"]
    assert len(fragmentos.historial(proyecto_id, base["id"])) == 1

    parcial = _respaldo(proyecto_id, _fragmento("Z_BASE", mensajes=["Texto v2"], retomar="  Siguiente  "))
    assert _cargar(proyecto_id, parcial) == {"creados": 0, "actualizados": 1, "sin_cambios": 1}
    assert _cargar(proyecto_id, parcial) == {"creados": 0, "actualizados": 0, "sin_cambios": 2}
    assert [v["mensajes"] for v in fragmentos.historial(proyecto_id, base["id"])] == [
        ["Texto v2"], ["Uno", "  Dos 🦷"],
    ]
    assert fragmentos.obtener(proyecto_id, variante["id"])["variante_de_id"] == base["id"]


@pytest.mark.parametrize("caso,error", [
    ("origen", "otro proyecto"), ("duplicado", "duplicado"),
    ("variante", "Variante inválida"), ("prompt", "prompt activo"),
])
def test_carga_invalida_deja_el_catalogo_intacto(caso, error):
    proyecto_id = clientes_whatsapp.crear("Dental", modo_atencion="recepcion_simple")["id"]
    _cargar(proyecto_id, _respaldo(proyecto_id, _fragmento("FIJO")))
    instrucciones.guardar(proyecto_id, "Envía [[frag:DENTAL.FIJO]]", "dueño", "supervisor")
    previo = fragmentos_json.exportar(proyecto_id)
    respaldo = _respaldo(proyecto_id, _fragmento("NUEVO"))
    if caso == "origen":
        respaldo["proyecto_id"] = 1
    elif caso == "duplicado":
        respaldo["categorias"][0]["fragmentos"].append(_fragmento("nuevo"))
    elif caso == "variante":
        respaldo["categorias"][0]["fragmentos"].append(
            _fragmento("VAR", variante_de="DENTAL.X", condicion_variante="cliente_registrado")
        )
    elif caso == "prompt":
        respaldo["categorias"][0]["activa"] = False
    with pytest.raises(ValueError, match=error):
        _cargar(proyecto_id, respaldo)
    assert fragmentos_json.exportar(proyecto_id) == previo


def test_fallo_de_escritura_revierte_toda_la_carga(monkeypatch):
    proyecto_id = clientes_whatsapp.crear("Dental", modo_atencion="recepcion_simple")["id"]
    insertar = fragmentos._insertar_version

    def falla(cur, proyecto_id, fragmento_id, mensajes, reporte, retomar, usuario):
        if mensajes == ["Forzar fallo"]:
            raise RuntimeError("falló el segundo fragmento")
        return insertar(cur, proyecto_id, fragmento_id, mensajes, reporte, retomar, usuario)

    monkeypatch.setattr(fragmentos, "_insertar_version", falla)
    with pytest.raises(RuntimeError, match="segundo fragmento"):
        _cargar(proyecto_id, _respaldo(proyecto_id, _fragmento("A"), _fragmento("B", mensajes=["Forzar fallo"])))
    assert fragmentos.listar(proyecto_id) == []


def test_pantalla_descarga_y_carga_del_negocio(sesion_cliente):
    pagina = sesion_cliente.get("/agente/fragmentos")
    assert "Descargar fragmentos" in pagina.text
    assert "Cargar fragmentos" in pagina.text
    descarga = sesion_cliente.get("/agente/fragmentos.json")
    assert descarga.status_code == 200
    assert descarga.headers["content-disposition"] == 'attachment; filename="proyecto-1-fragmentos.json"'
    archivos = {"archivo": ("fragmentos.json", descarga.content, "application/json")}

    assert sesion_cliente.post("/agente/fragmentos/importar", files=archivos).status_code == 403
    respuesta = sesion_cliente.post(
        "/agente/fragmentos/importar", files=archivos,
        data={"csrf": token_csrf(sesion_cliente)}, follow_redirects=False,
    )
    assert respuesta.status_code == 303
    aviso = parse_qs(urlsplit(respuesta.headers["location"]).query)["aviso"][0]
    assert "Creados: 0. Actualizados: 0." in aviso

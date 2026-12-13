"""Versionado de playbooks por agente y configuración del recordatorio."""

import json

import pytest

from src.services import clientes_whatsapp, instrucciones
from tests.conftest import token_csrf


def test_admin_descarga_prompts_vigentes_del_proyecto(sesion_admin):
    otro = clientes_whatsapp.crear("Otro proyecto")
    instrucciones.guardar(otro["id"], "Configuración del otro proyecto.", "admin", "supervisor")
    anterior = instrucciones.activa(1, "supervisor")
    vigente = instrucciones.guardar(1, "Atienda consultas sobre matrícula.\nUse «usted».", "admin", "supervisor")
    url = "/admin/negocios/1/prompts.json"

    assert f'href="{url}" download' in sesion_admin.get("/admin/negocios/1").text
    assert sesion_admin.get("/admin/negocios/9999/prompts.json").status_code == 404

    respuesta = sesion_admin.get(url)
    assert respuesta.status_code == 200
    assert respuesta.headers["content-disposition"] == 'attachment; filename="proyecto-1-prompts.json"'
    assert respuesta.headers["cache-control"] == "no-store"
    datos = respuesta.json()
    assert datos["proyecto"]["id"] == 1
    assert set(datos["prompts"]) == set(instrucciones.TIPOS_EDITABLES)
    assert datos["prompts"]["supervisor"] == {
        "agente": "supervisor_agent",
        "version": vigente["version"],
        "actualizado_en": vigente["creado_en"].isoformat(),
        "contenido": vigente["contenido"],
    }
    assert anterior["contenido"] not in respuesta.text
    assert "Configuración del otro proyecto." not in respuesta.text


def test_negocio_no_puede_usar_descarga_administrativa(sesion_cliente):
    assert sesion_cliente.get("/admin/negocios/1/prompts.json").status_code == 403


def test_importar_prompts_del_proyecto_es_atomico_y_conserva_historial(sesion_cliente):
    html = sesion_cliente.get("/agente/instrucciones").text
    assert "Descargar prompts" in html and "Cargar prompts" in html
    csrf = token_csrf(sesion_cliente)
    copia = sesion_cliente.get("/agente/prompts.json")
    assert copia.status_code == 200
    assert copia.headers["content-disposition"] == 'attachment; filename="proyecto-1-prompts.json"'
    datos = copia.json()
    curso = instrucciones.activa(1, "curso_teorico")
    rag = instrucciones.activa(1, "rag")
    datos["prompts"]["curso_teorico"]["contenido"] = "Atienda la duda del mensaje actual."
    datos["prompts"]["rag"]["contenido"] = "Confirme lo que el cliente pregunta."

    def subir(token=csrf):
        return sesion_cliente.post(
            "/agente/prompts/importar", data={"csrf": token},
            files={"archivo": ("prompts.json", json.dumps(datos), "application/json")},
        )

    assert subir("invalido").status_code == 403
    datos["proyecto"]["id"] = 2
    assert "pertenece a otro proyecto" in subir().text
    datos["proyecto"]["id"] = 1
    datos["prompts"]["supervisor"]["contenido"] = "Use [[frag:GENERAL.NO_EXISTE]]."
    assert "no existe" in subir().text
    assert instrucciones.activa(1, "curso_teorico")["version"] == curso["version"]
    assert instrucciones.activa(1, "rag")["version"] == rag["version"]

    del datos["prompts"]["supervisor"]
    assert "nuevas versiones de 2 prompts" in subir().text
    assert instrucciones.activa(1, "curso_teorico")["version"] == curso["version"] + 1
    assert instrucciones.activa(1, "rag")["contenido"] == datos["prompts"]["rag"]["contenido"]
    assert instrucciones.historial(1, "curso_teorico")[1]["contenido"] == curso["contenido"]
    assert "ya coinciden" in subir().text


def test_un_proyecto_nace_con_todos_los_playbooks_y_una_hora():
    activos = {
        tipo: instrucciones.activa(1, tipo)
        for tipo in instrucciones.TIPOS_EDITABLES
    }
    recordatorio = instrucciones.activa(1, "recordatorio")
    config = instrucciones.configuracion_recordatorios(1)

    assert set(activos) == set(instrucciones.TIPOS_EDITABLES)
    assert all(fila["contenido"].strip() for fila in activos.values())
    assert "COORDINADOR / RECEPCIÓN" in activos["supervisor"]["contenido"]
    assert "ALQUILER DE VEHÍCULO" in activos["alquiler"]["contenido"]
    assert "CUÁNDO NO ENVIAR" in recordatorio["contenido"]
    assert config["habilitado"] is True
    assert config["intervalo_minutos"] == 60
    assert config["maximo_recordatorios"] == 2


def test_los_historiales_son_independientes_y_rollback_crea_otra_version():
    original = instrucciones.activa(1, "supervisor")
    versiones_recordatorio = len(instrucciones.historial(1, "recordatorio"))
    instrucciones.guardar(1, "Atienda con mucha brevedad.", "dueño", "supervisor")
    instrucciones.guardar(1, "Recuerde sin insistir.", "dueño", "recordatorio")

    restaurada = instrucciones.activar(1, original["version"], "dueño", "supervisor")

    assert restaurada["version"] == 3
    assert "COORDINADOR / RECEPCIÓN" in restaurada["contenido"]
    assert instrucciones.activa(1, "recordatorio")["contenido"] == "Recuerde sin insistir."
    assert len(instrucciones.historial(1, "supervisor")) == 3
    assert len(instrucciones.historial(1, "recordatorio")) == versiones_recordatorio + 1


def test_rollback_de_recordatorio_antiguo_no_reactiva_el_contrato_tecnico():
    antigua = next(
        fila for fila in instrucciones.historial(1, "recordatorio")
        if "Los datos llegan como JSON" in fila["contenido"]
    )
    restaurada = instrucciones.activar(1, antigua["version"], "dueño", "recordatorio")

    assert "CUÁNDO NO ENVIAR" in restaurada["contenido"]
    assert "Los datos llegan como JSON" not in restaurada["contenido"]


def test_guardar_el_mismo_texto_no_duplica_y_vacio_se_rechaza():
    actual = instrucciones.activa(1, "alquiler")
    resultado = instrucciones.guardar(1, actual["contenido"], "dueño", "alquiler")
    assert resultado["sin_cambios"] is True
    assert len(instrucciones.historial(1, "alquiler")) == 1

    with pytest.raises(ValueError, match="vacío"):
        instrucciones.guardar(1, "   ", "dueño", "alquiler")


def test_configuracion_convierte_horas_y_permite_apagar():
    fila = instrucciones.guardar_configuracion_recordatorios(
        1, False, 2, "horas", "dueño", maximo_recordatorios=1
    )
    assert fila["habilitado"] is False
    assert fila["intervalo_minutos"] == 120
    assert fila["maximo_recordatorios"] == 1


def test_la_pagina_muestra_el_listado_y_editores_por_agente(sesion_cliente):
    instrucciones.guardar(1, "Otra versión del supervisor.", "dueño", "supervisor")
    html = sesion_cliente.get("/agente/instrucciones").text

    for meta in instrucciones.metadatos_del_proyecto(1).values():
        assert meta["nombre"] in html
        assert meta.get("destino", meta["codigo"]) in html
    assert html.index('aria-label="Archivos de prompts"') < html.index('class="capacidades-agentes"')
    assert html.index('class="capacidades-agentes"') < html.index('class="mapa-agentes-arbol')
    assert html.index('data-abre="editar-supervisor"') < html.index('class="ramas-agentes"')
    assert 'aria-label="Editar Alquiler"' in html
    assert 'action="/agente/subagentes/alquiler" class="estado-subagente"' in html
    assert 'data-abre="datos-alquiler"' in html
    assert 'data-abre="datos-supervisor"' not in html
    assert "Edita el playbook completo" not in html
    assert 'data-carga="/agente/prompts/supervisor/historial"' in html
    assert "Configurar seguimiento" in html
    assert 'name="maximo_recordatorios"' not in html
    assert 'name="maximo_recordatorios"' in sesion_cliente.get("/mensajes?configuracion=1&seccion=cfg-seguimiento").text
    assert "CUÁNDO NO ENVIAR" in html

    historial = sesion_cliente.get("/agente/prompts/supervisor/historial").text
    assert "Historial: Orquestador" in historial
    assert "Restaurar versión" in historial


def test_el_estado_del_subagente_se_refleja_en_el_editor(sesion_cliente):
    csrf = token_csrf(sesion_cliente)
    for accion, activo, etiqueta in (
        ("desactivar", "false", "Desactivado"),
        ("activar", "true", "Publicado"),
    ):
        respuesta = sesion_cliente.post(
            "/agente/subagentes/alquiler",
            data={"csrf": csrf, "accion": accion},
        )
        assert respuesta.status_code == 200
        assert respuesta.url.params["abierto"] == "alquiler"
        editor = respuesta.text.split('id="editar-alquiler"', 1)[1].split("</dialog>", 1)[0]
        assert "data-abrir-al-cargar" in editor
        assert f'data-activo="{activo}"' in editor
        assert etiqueta in editor


def test_las_rutas_guardan_prompt_y_configuracion(sesion_cliente):
    csrf = token_csrf(sesion_cliente)
    respuesta = sesion_cliente.post(
        "/agente/prompts/recordatorio",
        data={"contenido": "Un seguimiento cordial.", "csrf": csrf},
        follow_redirects=False,
    )
    assert respuesta.status_code == 303
    assert instrucciones.activa(1, "recordatorio")["contenido"] == "Un seguimiento cordial."

    respuesta = sesion_cliente.post(
        "/agente/recordatorios/configuracion",
        data={
            "cantidad": "20", "unidad": "minutos",
            "maximo_recordatorios": "1", "csrf": csrf,
        },
        follow_redirects=False,
    )
    assert respuesta.status_code == 303
    assert instrucciones.configuracion_recordatorios(1)["habilitado"] is False
    assert instrucciones.configuracion_recordatorios(1)["intervalo_minutos"] == 20
    assert instrucciones.configuracion_recordatorios(1)["maximo_recordatorios"] == 1


def test_rechaza_una_cantidad_de_recordatorios_fuera_del_limite():
    with pytest.raises(ValueError, match="entre 1 y 5"):
        instrucciones.guardar_configuracion_recordatorios(
            1, True, 60, "minutos", "dueño", maximo_recordatorios=6
        )


def test_editor_rag_guarda_historial_y_restaura_sin_cambiar_otros_agentes(sesion_cliente):
    original = instrucciones.activa(1, "rag")
    general = instrucciones.activa(1, "general")
    assert "Responde SOLO" in original["contenido"]
    assert "{current_message}" not in original["contenido"]
    html = sesion_cliente.get("/agente/instrucciones").text
    assert "Respuestas del RAG" in html
    assert 'id="editar-rag"' in html and 'id="prompt-rag"' in html
    assert 'data-carga="/agente/prompts/rag/historial"' in html
    csrf = token_csrf(sesion_cliente)
    respuesta = sesion_cliente.post(
        "/agente/prompts/rag", data={"contenido": "Responda con brevedad y sin inventar datos.", "csrf": csrf},
        follow_redirects=False,
    )
    assert respuesta.status_code == 303
    assert instrucciones.activa(1, "rag")["version"] == 2
    historial = sesion_cliente.get("/agente/prompts/rag/historial").text
    assert "Historial: Respuestas del RAG" in historial
    respuesta = sesion_cliente.post(
        f"/agente/prompts/rag/{original['version']}/activar", data={"csrf": csrf}, follow_redirects=False,
    )
    assert respuesta.status_code == 303
    assert instrucciones.activa(1, "rag")["version"] == 3
    assert instrucciones.activa(1, "rag")["contenido"] == original["contenido"]
    assert instrucciones.activa(1, "general")["contenido"] == general["contenido"]


def test_prompt_rag_se_crea_en_proyectos_nuevos_y_la_migracion_no_pisa_ediciones():
    from pathlib import Path
    from src.db import pool
    from src.services import clientes_whatsapp
    proyecto = clientes_whatsapp.crear("Segundo proyecto")
    original = instrucciones.activa(proyecto["id"], "rag")
    assert original["version"] == 1 and "Responde SOLO" in original["contenido"]
    instrucciones.guardar(1, "Instrucciones propias de mi RAG.", "dueño", "rag")
    migracion = Path("src/db/migrations/041_editor_prompt_rag.sql").read_text()
    inicio = migracion.index("INSERT INTO proyecto_instrucciones")
    fin = migracion.index("CREATE OR REPLACE FUNCTION inicializar_prompts_del_proyecto")
    pool.ejecutar(migracion[inicio:fin])
    assert instrucciones.activa(1, "rag")["contenido"] == "Instrucciones propias de mi RAG."
    assert instrucciones.activa(1, "rag")["version"] == 2
    assert instrucciones.activa(proyecto["id"], "rag")["contenido"] == original["contenido"]

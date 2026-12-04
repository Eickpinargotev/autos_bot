from src.db import pool
from src.services import clientes_whatsapp, fragmentos, instrucciones, subagentes, usuarios
from tests.conftest import token_csrf


def test_alta_simple_es_independiente_y_permanece_vacia_al_reiniciar(sesion_admin, monkeypatch):
    cliente = sesion_admin
    original = instrucciones.guardar(1, "Prompt en uso de Enrique", "admin", "supervisor")
    assert 'name="modo_atencion"' not in cliente.get("/admin/negocios").text
    respuesta = cliente.post("/admin/negocios", data={
        "nombre": "Clínica dental", "csrf": token_csrf(cliente),
    }, follow_redirects=False)
    assert respuesta.status_code == 303
    proyecto_id = int(respuesta.headers["location"].split("?")[0].rsplit("/", 1)[1])
    proyecto = clientes_whatsapp.obtener(proyecto_id)
    assert proyecto["slug"] == "clinica-dental"
    assert proyecto["numero"] == proyecto["wasender_api_key"] == ""
    assert instrucciones.configuracion_recordatorios(proyecto_id)["habilitado"] is False
    assert proyecto["rag_habilitado"] is False
    assert {fila["tipo"] for fila in pool.consultar(
        "SELECT tipo FROM proyecto_instrucciones WHERE proyecto_id = %s AND activa", (proyecto_id,)
    )} == {"supervisor", "recordatorio", "rag"}
    assert subagentes.listar(proyecto_id) == []
    assert "Atiende al cliente en el idioma" in instrucciones.activa(proyecto_id, "supervisor")["contenido"]
    fragmentos.sembrar_catalogos_faltantes()
    for tabla in ("agente_fragmentos", "rag_chunks", "plantillas_mensaje", "palabras_clave"):
        assert not pool.consultar(f"SELECT 1 FROM {tabla} WHERE proyecto_id = %s", (proyecto_id,))
    assert instrucciones.activa(1, "supervisor")["id"] == original["id"]

    monkeypatch.setattr(usuarios, "generar_password", lambda: "clave-provisional-de-prueba")
    respuesta = cliente.post(f"/admin/negocios/{proyecto_id}/cuenta/crear", data={
        "nombre": "Dueño clínica", "csrf": token_csrf(cliente),
    }, follow_redirects=False)
    assert respuesta.status_code == 200, respuesta.text
    assert respuesta.headers["cache-control"] == "no-store"
    assert "clave-provisional-de-prueba" in respuesta.text
    assert "location" not in respuesta.headers
    cuenta = usuarios.buscar_por_usuario("Dueño clínica")
    assert cuenta["rol"] == "cliente"
    assert cuenta["debe_cambiar_password"] is True
    assert cuenta["password_hash"] != "clave-provisional-de-prueba"
    assert clientes_whatsapp.por_usuario(cuenta["id"])["id"] == proyecto_id

    respuesta = cliente.post("/login", data={
        "usuario": "Dueño clínica", "password": "clave-provisional-de-prueba",
    }, follow_redirects=False)
    assert respuesta.status_code == 303
    assert cliente.get("/", follow_redirects=False).headers["location"] == "/password"
    usuarios.cambiar_password(cuenta["id"], "nueva-clave-de-prueba")
    cliente.post("/login", data={"usuario": "Dueño clínica", "password": "nueva-clave-de-prueba"})
    editor = cliente.get("/agente/instrucciones")
    assert editor.status_code == 200
    assert editor.text.count('class="tarjeta-agente"') == 1
    assert "Atiende al cliente en el idioma" in editor.text
    assert cliente.get("/agente/prompts/rag/historial").status_code == 200
    assert cliente.post("/agente/rag/configuracion", data={
        "csrf": token_csrf(cliente), "habilitado": "1",
    }, follow_redirects=False).status_code == 303
    assert clientes_whatsapp.obtener(proyecto_id)["rag_habilitado"] is True
    assert instrucciones.configuracion_recordatorios(proyecto_id)["habilitado"] is False

    csrf = token_csrf(cliente)
    cliente.post("/agente/subagentes", data={"csrf": csrf, "nombre": "Citas"})
    assert subagentes.listar(proyecto_id) == []
    cliente.post("/agente/subagentes", data={
        "csrf": csrf, "nombre": "Citas", "descripcion": "Orienta las solicitudes de citas.",
    })
    agente = subagentes.listar(proyecto_id)[0]
    codigo = agente["tipo"]
    assert not agente["activo"]
    assert agente["descripcion"] == "Orienta las solicitudes de citas."
    assert agente["actualizado_en"] is not None
    cliente.post(f"/agente/prompts/{codigo}", data={"csrf": csrf, "contenido": "Organiza las solicitudes."})
    fecha_prompt = instrucciones.activa(proyecto_id, codigo)["creado_en"]
    assert subagentes.listar(proyecto_id)[0]["actualizado_en"] == fecha_prompt
    cliente.post(f"/agente/subagentes/{codigo}", data={
        "csrf": csrf, "accion": "renombrar", "nombre": "Citas", "descripcion": "Coordina citas pendientes.",
    })
    actualizado = subagentes.listar(proyecto_id)[0]
    assert actualizado["descripcion"] == "Coordina citas pendientes."
    assert actualizado["actualizado_en"] >= fecha_prompt
    assert "Coordina citas pendientes." in cliente.get("/agente/instrucciones").text
    cliente.post(f"/agente/subagentes/{codigo}", data={"csrf": csrf, "accion": "activar"})
    assert subagentes.listar(proyecto_id)[0]["activo"] is True
    respaldo = cliente.get("/agente/prompts.json").json()
    assert respaldo["prompts"][codigo]["contenido"] == "Organiza las solicitudes."
    assert cliente.get("/agente/prompts/general/historial").status_code == 404

    assert cliente.get("/palabras-clave").status_code == 200
    assert cliente.get("/admin/negocios").status_code == 403


def test_lienzo_de_enrique_conserva_roles_y_permite_ampliar(sesion_cliente):
    cliente = sesion_cliente
    historicos = {agente["tipo"] for agente in subagentes.listar(1)}
    assert historicos == {"general", "curso_teorico", "alquiler", "clases", "dictamen", "tramites"}
    assert clientes_whatsapp.obtener(1)["rag_habilitado"] is True
    assert instrucciones.configuracion_recordatorios(1)["habilitado"] is True

    prompt_enrique = instrucciones.activa(1, "supervisor")
    csrf = token_csrf(cliente)
    cliente.post("/agente/subagentes", data={
        "csrf": csrf, "nombre": "Pagos", "descripcion": "Atiende preguntas de pago.",
    })
    nuevo = next(agente for agente in subagentes.listar(1) if agente["tipo"] not in historicos)
    assert not nuevo["activo"]
    html = cliente.get("/agente/instrucciones").text
    assert "Orquestador" in html and "Pagos" in html
    assert "Gestiona el alquiler del vehículo" in html
    assert "Atiende preguntas de pago." in html
    assert '<time datetime="' in html
    assert instrucciones.activa(1, "supervisor") == prompt_enrique

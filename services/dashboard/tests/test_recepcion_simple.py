from src.db import pool
from src.services import clientes_whatsapp, fragmentos, instrucciones, usuarios
from tests.conftest import token_csrf


def test_alta_simple_es_independiente_y_permanece_vacia_al_reiniciar(sesion_admin, monkeypatch):
    cliente = sesion_admin
    original = instrucciones.guardar(1, "Prompt en uso de Enrique", "admin", "supervisor")
    respuesta = cliente.post("/admin/negocios", data={
        "nombre": "Clínica dental", "modo_atencion": "recepcion_simple", "csrf": token_csrf(cliente),
    }, follow_redirects=False)
    assert respuesta.status_code == 303
    proyecto_id = int(respuesta.headers["location"].split("?")[0].rsplit("/", 1)[1])
    proyecto = clientes_whatsapp.obtener(proyecto_id)
    assert proyecto["slug"] == "clinica-dental"
    assert proyecto["numero"] == proyecto["wasender_api_key"] == ""
    assert instrucciones.configuracion_recordatorios(proyecto_id)["habilitado"] is False
    assert pool.consultar(
        "SELECT tipo FROM proyecto_instrucciones WHERE proyecto_id = %s AND activa", (proyecto_id,)
    ) == [{"tipo": "supervisor"}]
    assert "Clínica dental" in instrucciones.activa(proyecto_id, "supervisor")["contenido"]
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
    assert editor.text.count('name="contenido"') == 1
    assert "Eres la recepción de Clínica dental" in editor.text
    assert cliente.get("/agente/prompts/rag/historial").status_code == 404
    assert cliente.post("/agente/prompts/rag", data={
        "csrf": token_csrf(cliente), "contenido": "Segundo prompt",
    }).status_code == 404
    assert cliente.get("/palabras-clave").status_code == 200
    assert cliente.get("/admin/negocios").status_code == 403

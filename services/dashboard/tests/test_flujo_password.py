import bcrypt
import pytest

from src.core import security
from src.db import pool
from src.services import usuarios
from tests.conftest import token_csrf


def entrar(cliente, nombre, clave):
    return cliente.post("/login", data={"usuario": nombre, "password": clave}, follow_redirects=False)


def cambiar(cliente, actual, nueva):
    return cliente.post(
        "/password", follow_redirects=False,
        data={"actual": actual, "nueva": nueva, "repetir": nueva, "csrf": token_csrf(cliente)},
    )


def test_primer_ingreso_y_reingreso_con_unicode(cliente_http):
    cuenta = usuarios.crear_para_proyecto(1, "operador", "provisional-de-prueba")
    assert entrar(cliente_http, "operador", "provisional-de-prueba").headers["location"] == "/password"
    assert cliente_http.get("/conversaciones", follow_redirects=False).headers["location"] == "/password"
    sesion_anterior = cliente_http.cookies.get("dash_sesion")
    assert "error=" in cambiar(cliente_http, "provisional-de-prueba", "provisional-de-prueba").headers["location"]
    assert "error=" in cambiar(cliente_http, "provisional-de-prueba", "á" * 129).headers["location"]
    clave = "á🔐" * 64
    assert "aviso=" in cambiar(cliente_http, "provisional-de-prueba", clave).headers["location"]
    assert security.usuario_de_sesion(sesion_anterior) is None
    assert "incorrectos" in entrar(cliente_http, "operador", "provisional-de-prueba").text
    assert entrar(cliente_http, "operador", clave).headers["location"] == "/conversaciones"
    assert cliente_http.get("/conversaciones").status_code == 200
    assert usuarios.obtener(cuenta["id"])["proyecto_id"] == 1


def test_login_migra_bcrypt_y_conserva_la_credencial(cliente_http):
    cuenta = usuarios.crear_para_proyecto(1, "cuenta-anterior", "clave-existente-123")
    anterior = bcrypt.hashpw(b"clave-existente-123", bcrypt.gensalt(rounds=4)).decode()
    pool.ejecutar(
        "UPDATE dashboard_usuarios SET password_hash = %s, debe_cambiar_password = FALSE WHERE id = %s",
        (anterior, cuenta["id"]),
    )
    assert entrar(cliente_http, "cuenta-anterior", "clave-existente-123").status_code == 303
    guardado = usuarios.buscar_por_usuario("cuenta-anterior")["password_hash"]
    assert guardado.startswith("$argon2id$")
    assert security.verificar_password("clave-existente-123", guardado)


def test_restablecimiento_revoca_sesion_y_exige_cambio(sesion_admin, monkeypatch):
    cuenta = usuarios.crear_para_proyecto(1, "cuenta-reset", "clave-antigua-123")
    token = security.crear_sesion(cuenta["id"])
    monkeypatch.setattr(usuarios, "generar_password", lambda: "temporal-ficticia-456")
    respuesta = sesion_admin.post(
        f"/admin/usuarios/{cuenta['id']}/password", data={"csrf": token_csrf(sesion_admin)},
        follow_redirects=False,
    )
    assert respuesta.status_code == 200 and respuesta.headers["cache-control"] == "no-store"
    assert "temporal-ficticia-456" in respuesta.text
    assert "temporal-ficticia-456" not in str(respuesta.url)
    assert "location" not in respuesta.headers
    assert security.usuario_de_sesion(token) is None
    sesion_admin.post("/logout")
    assert entrar(sesion_admin, "cuenta-reset", "temporal-ficticia-456").headers["location"] == "/password"


def test_guardado_y_login_con_hash_obsoleto_se_rechazan():
    cuenta = usuarios.crear_para_proyecto(1, "concurrente", "clave-antigua-123")
    anterior = usuarios.buscar_por_usuario("concurrente")["password_hash"]
    usuarios.cambiar_password(cuenta["id"], "clave-ganadora-456", hash_actual=anterior)
    with pytest.raises(usuarios.CredencialDesactualizada):
        usuarios.cambiar_password(cuenta["id"], "clave-desfasada-789", hash_actual=anterior)
    assert security.crear_sesion(cuenta["id"], hash_autenticado=anterior) is None
    assert usuarios.autenticar("concurrente", "clave-ganadora-456")


def test_un_error_revierte_el_hash_y_la_revocacion():
    from psycopg2.errors import CheckViolation

    cuenta = usuarios.crear_para_proyecto(1, "transaccion", "clave-original-123")
    anterior = usuarios.buscar_por_usuario("transaccion")["password_hash"]
    token = security.crear_sesion(cuenta["id"])
    pool.ejecutar(
        """INSERT INTO codigos_recuperacion (usuario_id, codigo_hash, expira_en)
           VALUES (%s, %s, NOW() + INTERVAL '5 minutes')""",
        (cuenta["id"], security.hashear_password("000000")),
    )
    pool.ejecutar(
        "ALTER TABLE codigos_recuperacion ADD CONSTRAINT prueba_revocacion CHECK (usado_en IS NULL)"
    )
    try:
        with pytest.raises(CheckViolation):
            usuarios.cambiar_password(cuenta["id"], "clave-nueva-456", hash_actual=anterior)
        actual = usuarios.buscar_por_usuario("transaccion")
        assert actual["password_hash"] == anterior and actual["debe_cambiar_password"]
        assert security.usuario_de_sesion(token) is not None
    finally:
        pool.ejecutar("ALTER TABLE codigos_recuperacion DROP CONSTRAINT prueba_revocacion")

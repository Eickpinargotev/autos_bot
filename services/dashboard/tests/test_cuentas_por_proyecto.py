from starlette.testclient import TestClient

from src.core import eventos, security
from src.core.config import settings
from src.db import pool
from src.db.migrate import DIRECTORIO_MIGRACIONES
from src.services import clientes_whatsapp, usuarios
from tests.conftest import token_csrf


def test_migracion_conserva_cuentas_y_sesiones_anteriores():
    migracion = DIRECTORIO_MIGRACIONES / "050_cuentas_por_proyecto.sql"
    with pool.conexion(autocommit=False) as conn, conn.cursor() as cur:
        cur.execute("""
            CREATE TEMP TABLE dashboard_usuarios (
                id integer PRIMARY KEY, usuario text, rol text, password_hash text, activo boolean
            ) ON COMMIT DROP;
            CREATE TEMP TABLE clientes_whatsapp (
                id integer PRIMARY KEY, usuario_id integer REFERENCES dashboard_usuarios(id)
            ) ON COMMIT DROP;
            CREATE TEMP TABLE dashboard_sesiones (
                token text, usuario_id integer REFERENCES dashboard_usuarios(id)
            ) ON COMMIT DROP;
            INSERT INTO dashboard_usuarios VALUES
                (1, 'recepcion', 'cliente', 'hash-existente', TRUE),
                (2, 'administrador', 'admin', 'hash-admin', TRUE),
                (3, 'inactiva', 'cliente', 'hash-inactiva', FALSE);
            INSERT INTO clientes_whatsapp VALUES (42, 1), (43, NULL), (44, 3);
            INSERT INTO dashboard_sesiones VALUES ('sesion-existente', 1);
        """)
        cur.execute(migracion.read_text())
        cur.execute("SELECT usuario, password_hash, activo, proyecto_id FROM dashboard_usuarios ORDER BY id")
        assert cur.fetchall() == [
            ("recepcion", "hash-existente", True, 42),
            ("administrador", "hash-admin", True, None),
            ("inactiva", "hash-inactiva", False, 44),
        ]
        cur.execute("SELECT token, usuario_id FROM dashboard_sesiones")
        assert cur.fetchall() == [("sesion-existente", 1)]
        conn.rollback()


def test_dos_cuentas_comparten_reportes_y_solo_se_revoca_el_acceso_elegido(sesion_admin):
    proyecto = clientes_whatsapp.crear("Proyecto del equipo")["id"]
    ajeno = clientes_whatsapp.crear("Proyecto ajeno")["id"]
    recepcion = usuarios.crear("recepcion", "clave-recepcion-1", "cliente", debe_cambiar=False)
    encargado = usuarios.crear("encargado", "clave-encargado-1", "cliente", debe_cambiar=False)
    cuentas = "/admin/negocios/" + str(proyecto) + "/cuenta"
    csrf = token_csrf(sesion_admin)
    for cuenta in (recepcion, encargado):
        respuesta = sesion_admin.post(cuentas, data={"usuario_id": cuenta["id"], "csrf": csrf}, follow_redirects=False)
        assert respuesta.status_code == 303
        assert "aviso=" in respuesta.headers["location"]

    rechazado = sesion_admin.post(
        f"/admin/negocios/{ajeno}/cuenta",
        data={"usuario_id": encargado["id"], "csrf": csrf},
        follow_redirects=False,
    )
    assert "error=" in rechazado.headers["location"]
    assert usuarios.obtener(encargado["id"])["proyecto_id"] == proyecto
    for nombre in ("recepcion", "encargado"):
        assert f"Entrar como {nombre}" in sesion_admin.get(f"/admin/negocios/{proyecto}").text

    propio = pool.consultar_uno(
        "INSERT INTO reportes (proyecto_id, nombre, numero, problema) VALUES (%s, 'Ana', '1', 'Reporte propio') RETURNING id",
        (proyecto,),
    )["id"]
    externo = pool.consultar_uno(
        "INSERT INTO reportes (proyecto_id, nombre, numero, problema) VALUES (%s, 'Ana', '1', 'Reporte ajeno') RETURNING id",
        (ajeno,),
    )["id"]

    clientes = [TestClient(sesion_admin.app), TestClient(sesion_admin.app)]
    try:
        for navegador, cuenta in zip(clientes, (recepcion, encargado)):
            ingreso = navegador.post(
                "/login",
                data={"usuario": cuenta["usuario"], "password": f"clave-{cuenta['usuario']}-1"},
                follow_redirects=False,
            )
            assert ingreso.status_code == 303
            identidad = security.usuario_de_sesion(navegador.cookies[settings.SESSION_COOKIE_NAME])
            assert identidad["_proyecto"]["id"] == proyecto
            assert eventos.ambito_para(identidad) == f"p{proyecto}"
            pagina = navegador.get("/reportes?pendientes=1")
            assert "Reporte propio" in pagina.text and "Reporte ajeno" not in pagina.text

        for reporte in (externo, propio):
            revision = clientes[1].post(
                f"/reportes/{reporte}/revisado",
                data={"csrf": token_csrf(clientes[1])}, follow_redirects=False,
            )
            assert revision.status_code == 303
        assert "Reporte propio" not in clientes[0].get("/reportes/lista?pendientes=1").text
        assert pool.consultar_uno("SELECT revisado FROM reportes WHERE id = %s", (externo,))["revisado"] is False

        admin = usuarios.buscar_por_usuario("admin_test")
        soporte = security.crear_sesion(admin["id"])
        usuarios.iniciar_suplantacion(soporte, admin["id"], encargado["id"])
        assert security.usuario_de_sesion(soporte)["_proyecto"]["id"] == proyecto
        assert sesion_admin.post(
            cuentas + "/desvincular",
            data={"usuario_id": encargado["id"], "csrf": csrf}, follow_redirects=False,
        ).status_code == 303

        assert security.usuario_de_sesion(soporte)["rol"] == "admin"
        assert pool.consultar_uno(
            "SELECT fin_en FROM accesos_suplantacion WHERE objetivo_id = %s", (encargado["id"],)
        )["fin_en"]
        assert usuarios.obtener(encargado["id"])["proyecto_id"] is None
        assert clientes[1].get("/reportes", follow_redirects=False).status_code == 303
        assert clientes[0].get("/reportes").status_code == 200
    finally:
        for navegador in clientes:
            navegador.close()

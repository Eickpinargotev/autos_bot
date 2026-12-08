"""Periodos de facturación: el "reset" y su reversión.

Lo que se protege: cerrar un periodo NO puede perder información, y un cierre
por error debe poder deshacerse.
"""

from datetime import datetime

import pytest

from src.db import pool
from src.services import facturacion


def _evento(real: int, cliente: int, categoria: str = "llm", periodo_id: int | None = None):
    periodo_id = periodo_id or facturacion.periodo_abierto()["id"]
    pool.ejecutar(
        """
        INSERT INTO uso_eventos (periodo_id, client_id, canal, categoria, origen,
                                 mensajes, costo_real_microusd, costo_cliente_microusd)
        VALUES (%s, '506', 'whatsapp', %s, 'agente', 1, %s, %s)
        """,
        (periodo_id, categoria, real, cliente),
    )


def test_los_totales_suman_lo_registrado():
    _evento(1000, 1600)
    _evento(500, 800)

    totales = facturacion.totales_de_periodo(facturacion.periodo_abierto()["id"])

    assert totales["real_microusd"] == 1500
    assert totales["cliente_microusd"] == 2400
    assert totales["margen_microusd"] == 900


def test_el_control_real_acumula_sin_tarifas_ni_cortes():
    _evento(1000, 9999)
    facturacion.cerrar_periodo("admin")
    _evento(500, 8888)

    totales = facturacion.totales_reales()
    categorias = facturacion.desglose_real_por_categoria()

    assert totales["real_microusd"] == 1500
    assert "cliente_microusd" not in totales
    assert sum(c["real_microusd"] for c in categorias) == 1500
    assert all("cliente_microusd" not in c for c in categorias)


def test_la_pantalla_admin_solo_presenta_costos_reales(sesion_admin):
    cuerpo = sesion_admin.get("/admin/costos").text
    assert "Consumo real" in cuerpo
    assert "Costo real" in cuerpo
    assert "Histórico diario" in cuerpo
    assert "Mensajes recibidos" in cuerpo
    assert "Histórico diario" not in sesion_admin.get("/admin/costos/totales").text
    assert "Facturado" not in cuerpo
    assert "Tarifa" not in cuerpo
    assert "Margen" not in cuerpo


def test_historico_cruza_medianoche_local_y_separa_mensajes_de_costo():
    inicio = pool.consultar_uno("SELECT started_at FROM conversation_audit_coverage")["started_at"]
    pool.ejecutar("UPDATE conversation_audit_coverage SET started_at = '2026-12-05 20:00+00'")
    try:
        pool.ejecutar(
            """
            INSERT INTO conversation_audit (proyecto_id, canal, client_id, event_type, source, occurred_at)
            VALUES (1, 'whatsapp', '506', 'message_received', 'test', '2026-12-05 19:00+00'),
                   (1, 'whatsapp', '506', 'message_received', 'test', '2026-12-06 05:59+00'),
                   (1, 'whatsapp', '506', 'message_received', 'test', '2026-12-06 06:00+00'),
                   (1, 'whatsapp', '506', 'human_message', 'test', '2026-12-06 07:00+00'),
                   (1, 'whatsapp', '506', 'group_event', 'test', '2026-12-06 08:00+00')
            """
        )
        pool.ejecutar(
            """
            INSERT INTO uso_eventos (periodo_id, categoria, modelo, ts, costo_real_microusd)
            VALUES (%s, 'llm', 'modelo-a', '2026-12-05 05:59+00', 1000000),
                   (%s, 'llm', 'modelo-a', '2026-12-06 05:59+00', 2000000),
                   (%s, 'llm', 'modelo-b', '2026-12-06 06:00+00', 3000000),
                   (%s, 'audio', 'audio', '2026-12-06 06:01+00', 500000)
            """,
            (facturacion.periodo_abierto()["id"],) * 4,
        )
        datos = facturacion.historico_real_diario(datetime.fromisoformat("2026-12-07T16:00:00+00:00"))
    finally:
        pool.ejecutar("UPDATE conversation_audit_coverage SET started_at = %s", (inicio,))

    assert len(datos) == 90
    sin_datos, parcial, completo, hoy = datos[-4:]
    assert (sin_datos["fecha"], sin_datos["mensajes"], sin_datos["costo"]) == ("2026-12-04", None, 1)
    assert (parcial["fecha"], parcial["mensajes"], parcial["mensajes_parciales"], parcial["costo"]) == (
        "2026-12-05", 1, True, 2,
    )
    assert completo == {
        "fecha": "2026-12-06", "mensajes": 1, "mensajes_parciales": False,
        "costo": 3.5, "modelos": [{"nombre": "modelo-b", "llamadas": 1, "usd": 3}],
    }
    assert hoy["mensajes"] == 0 and hoy["costo"] == 0


def test_descargar_diagnostico_agrega_costos_y_eventos_sin_datos_del_contacto(sesion_admin):
    _evento(1_250_000, 0)
    pool.ejecutar(
        """
        UPDATE uso_eventos SET client_id = 'contacto-privado', modelo = 'modelo-a',
            tokens_entrada = 1500, tokens_cacheados = 1000, tokens_salida = 100
        """
    )
    pool.ejecutar(
        """
        INSERT INTO conversation_audit (proyecto_id, canal, client_id, event_type, source, metadata)
        VALUES (1, 'whatsapp', 'contacto-privado', 'message_received', 'test', '{}'),
               (1, 'whatsapp', 'contacto-privado', 'decision', 'test', '{"branch": "advertising"}'),
               (1, 'whatsapp', 'contacto-privado', 'decision', 'test', '{"branch": "keyword"}')
        """
    )

    respuesta = sesion_admin.get("/admin/costos/diagnostico.json")
    assert respuesta.status_code == 200
    assert 'filename="diagnostico-consumo.json"' in respuesta.headers["content-disposition"]
    assert respuesta.headers["cache-control"] == "no-store"
    assert "contacto-privado" not in respuesta.text
    datos = respuesta.json()
    assert len(datos["resumen_diario"]) == 90
    uso, = datos["uso_diario"]
    assert uso["proyecto_id"] == 1 and uso["modelo"] == "modelo-a" and uso["origen"] == "agente"
    assert uso["tokens_cacheados"] == 1000 and uso["eventos"] == 1 and uso["costo_real_usd"] == 1.25
    assert sum(fila["mensajes_recibidos"] for fila in datos["actividad_diaria"]) == 1
    assert sum(fila["entradas_flujo_publicidad"] for fila in datos["actividad_diaria"]) == 1


def test_descargar_diagnostico_requiere_admin(sesion_cliente):
    assert sesion_cliente.get("/admin/costos/diagnostico.json").status_code == 403


def test_cerrar_congela_los_totales_y_deja_el_nuevo_en_cero():
    _evento(1000, 1600)
    anterior = facturacion.periodo_abierto()["id"]

    nuevo = facturacion.cerrar_periodo("admin", "cierre de julio")

    assert nuevo["id"] != anterior
    cerrado = pool.consultar_uno("SELECT * FROM periodos_facturacion WHERE id = %s", (anterior,))
    assert cerrado["cerrado_en"] is not None
    assert cerrado["cerrado_por"] == "admin"
    assert cerrado["total_cliente_microusd"] == 1600      # congelado, no recalculado
    assert facturacion.totales_de_periodo(nuevo["id"])["cliente_microusd"] == 0


def test_cerrar_no_borra_los_eventos():
    """El cliente ve cero, pero el dato sigue ahí para auditarlo."""
    _evento(1000, 1600)
    facturacion.cerrar_periodo("admin")

    fila = pool.consultar_uno("SELECT COUNT(*) AS total FROM uso_eventos")
    assert fila["total"] == 1


def test_reincorporar_devuelve_el_consumo_al_periodo_actual():
    _evento(1000, 1600)
    anterior = facturacion.periodo_abierto()["id"]
    nuevo = facturacion.cerrar_periodo("admin")
    _evento(200, 320)

    assert facturacion.totales_de_periodo(nuevo["id"])["cliente_microusd"] == 320
    assert facturacion.reincorporar_periodo(anterior) is True
    assert facturacion.totales_de_periodo(nuevo["id"])["cliente_microusd"] == 1920


def test_no_se_puede_reincorporar_dos_veces():
    anterior = facturacion.periodo_abierto()["id"]
    facturacion.cerrar_periodo("admin")

    assert facturacion.reincorporar_periodo(anterior) is True
    assert facturacion.reincorporar_periodo(anterior) is False


def test_no_se_puede_reincorporar_el_periodo_abierto():
    abierto = facturacion.periodo_abierto()["id"]
    assert facturacion.reincorporar_periodo(abierto) is False


def test_solo_puede_haber_un_periodo_abierto():
    """Lo garantiza un índice único parcial: dos abiertos partirían la factura en dos."""
    import psycopg2

    with pytest.raises(psycopg2.Error):
        pool.ejecutar("INSERT INTO periodos_facturacion (nota) VALUES ('segundo abierto')")


def test_el_desglose_separa_llm_de_codigo():
    _evento(1000, 1600, "llm")
    _evento(0, 2000, "codigo")

    por_categoria = {c["categoria"]: c for c in facturacion.desglose_por_categoria(
        facturacion.periodo_abierto()["id"]
    )}

    assert por_categoria["llm"]["real_microusd"] == 1000
    assert por_categoria["codigo"]["real_microusd"] == 0     # no le cuesta nada al proveedor
    assert por_categoria["codigo"]["cliente_microusd"] == 2000


def test_una_tarifa_nueva_no_reescribe_lo_ya_facturado():
    _evento(1000, 1600)
    antes = facturacion.totales_de_periodo(facturacion.periodo_abierto()["id"])["cliente_microusd"]

    facturacion.crear_tarifa(
        {
            "modelo": "gpt-5.4-mini",
            "precio_input_usd_1m": 0.75,
            "precio_cached_input_usd_1m": 0.075,
            "precio_output_usd_1m": 4.50,
            "multiplicador_llm": 3.0,          # margen muy distinto
            "precio_mensaje_codigo_microusd": 9999,
        },
        "admin",
    )

    despues = facturacion.totales_de_periodo(facturacion.periodo_abierto()["id"])["cliente_microusd"]
    assert despues == antes == 1600
    assert float(facturacion.tarifa_vigente()["multiplicador_llm"]) == 3.0

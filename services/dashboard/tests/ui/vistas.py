"""Genera las pantallas de prueba en memoria sin acceder a PostgreSQL."""

import json
from datetime import datetime
import jinja2
from src.core import navegacion as nav

e = jinja2.Environment(
    loader=jinja2.FileSystemLoader("src/templates"),
    autoescape=True,
    undefined=jinja2.ChainableUndefined,
)
for f, value in dict(
    hora="10:12",
    fecha="12/12/2026 10:12",
    dia_clave="20261212",
    dia_largo="sábado 12 de diciembre de 2026",
    tiempo="2 horas",
    usd="$125.08",
).items():
    e.filters[f] = lambda x, *a, v=value: v
rutas = dict(
    conversaciones="/conversaciones",
    reportes="/reportes",
    preguntas="/preguntas",
    rag="/conocimiento",
    instrucciones="/agente/instrucciones",
    fragmentos="/agente/fragmentos",
    plantillas="/mensajes",
    palabras_clave="/palabras-clave",
    registros="/registros",
    enviar="/enviar",
    envios="/envios",
    negocios="/admin/negocios",
    negocio="/admin/negocios/1",
    incidencias="/admin/incidencias",
    costos="/admin/negocios/1/costos",
    usuarios="/admin/usuarios",
    configuracion="/admin/configuracion",
    login="/login",
    password="/password",
    recuperar="/recuperar",
    error="/error",
)


def render(name, **kwargs):
    return e.get_template(name + ".html").render(**kwargs)


n = dict(
    id=1,
    nombre="Centro de Formación",
    usuario_id=1,
    numero="593000000000",
    slug="centro-formacion",
    cuenta="operador",
    activo=True,
    zona_horaria="America/Guayaquil",
    ultimo_evento_en=1,
    eventos_recibidos=95,
    cuentas=2,
)
data = {}
for nombre, ruta in rutas.items():
    adm = ruta.startswith("/admin")
    p = n if (not adm or nombre == "negocio") else None
    u = (
        dict(id=2, usuario="administrador" if adm else "operador")
        if nombre not in ["login", "recuperar", "error"]
        else None
    )
    ctx = dict(
        usuario=u,
        es_admin=adm,
        proyecto=p,
        request=dict(url=dict(path=ruta), query_params={}),
        secciones=nav.secciones_para(adm, ruta),
        migas=nav.migas(adm, ruta),
        miga_final=n["nombre"] if nombre == "negocio" else "",
        pendientes={"/reportes": 3, "/preguntas": 9},
        csrf="ejemplo",
        configurado=True,
        negocio=n,
        negocios=[dict(n, id=i, nombre="Proyecto " + str(i)) for i in range(1, 14)],
        zonas=[n["zona_horaria"]],
        cuentas=[
            dict(
                id=1,
                usuario="Operador",
                rol="cliente",
                negocio=n["nombre"],
                negocio_id=1,
                activo=True,
            )
        ],
        resumen=dict(
            conversaciones=152, clientes=80, reportes_pendientes=5, ultima_actividad=1
        ),
        retencion_dias=12,
        retencion_horas=24,
        retencion_pendientes_dias=7,
        limite=1600,
        valores={},
        config_recordatorios=dict(
            habilitado=True, cantidad=2, unidad="horas", maximo_recordatorios=2
        ),
    )
    if nombre == "negocio":
        ctx["cuentas"].append(dict(id=2, usuario="Recepción", activo=True))
    if nombre == "costos":
        ctx.update(
            nombre_proyecto=n["nombre"],
            miga_final="Consumo real",
            migas=[*ctx["migas"], dict(etiqueta=n["nombre"], url="/admin/negocios/1")],
            categorias=[dict(categoria="llm", eventos=8, real_microusd=1000)],
            origenes=[dict(origen="Recepción", categoria="llm", eventos=8, real_microusd=1000)],
            url_costos=ruta,
            historico=[
                dict(fecha=f"2026-12-{i:02d}", costo=i/10, mensajes=i, modelos=[])
                for i in range(1, 13)
            ],
        )
    if nombre == "plantillas":
        ctx.update(
            plantillas=[
                dict(
                    id=i,
                    clave=t,
                    partes=[
                        dict(
                            texto="Hola, gracias por comunicarte con nosotros.",
                            id=i,
                            orden=1,
                        )
                    ],
                    problemas=["Adjunto no disponible"] if i == 2 else [],
                )
                for i, t in enumerate(
                    [
                        "bienvenida",
                        "precios",
                        "inscripciones",
                        "promociones",
                        "ubicacion",
                    ],
                    1,
                )
            ],
            tiempos_publicidad=[dict(cantidad=i, unidad="horas") for i in [1, 2, 3]],
            textos_publicidad=["Mensaje de prueba"] * 3,
        )
    if nombre == "rag":
        ctx.update(
            chunks=[
                dict(
                    id=i,
                    contenido="El horario de atención para las inscripciones es de lunes a viernes, entre las 8:00 y las 16:00.",
                    largo=99,
                    activo=i != 2,
                )
                for i in range(1, 6)
            ]
        )
    if nombre == "registros":
        ctx.update(
            registros=[
                dict(
                    id=i,
                    registro="59300000000" + str(i),
                    nombre="Ana García",
                    palabra_clave="transporte",
                )
                for i in range(1, 6)
            ]
        )
    if nombre == "reportes":
        ctx.update(
            reportes=[
                dict(
                    id=i,
                    nombre="Ana García",
                    numero="593000000000",
                    problema="Consulta por matrícula",
                    link_whatsapp="#",
                    caduca_en=1,
                )
                for i in range(1, 6)
            ]
        )
    if nombre == "preguntas":
        ctx.update(
            preguntas=[
                dict(
                    id=i,
                    client_id="593000000000",
                    canal="whatsapp",
                    pregunta="¿Hay cursos los domingos?",
                )
                for i in range(1, 6)
            ]
        )
    if nombre == "instrucciones":
        types = {
            "supervisor": "Orquestador",
            "recordatorio": "Seguimiento inteligente",
            "rag": "Conocimiento",
            "asesor": "Asesor",
            "alquiler": "Alquiler",
            "consultas": "Consultas generales",
        }
        ctx.update(
            tipos=list(types),
            agentes=[dict(tipo=t) for t in ("asesor", "alquiler", "consultas")],
            modelos={
                t: dict(
                    recomendado=("modelo-a", "low"),
                    opciones=[
                        dict(modelo="modelo-a", esfuerzos=["low", "high"]),
                        dict(modelo="modelo-b", esfuerzos=["none"]),
                    ],
                ) for t in types
            },
            prompts={
                t: dict(
                    meta=dict(
                        nombre=nm,
                        activo=True if t in ("asesor", "alquiler", "consultas") else None,
                        codigo=t,
                        descripcion="Gestiona las respuestas a las consultas recibidas de los clientes del proyecto.",
                    ),
                    activa=dict(version=4, creado_en=datetime(2026, 12, 12), contenido="Texto de ejemplo."),
                )
                for t, nm in types.items()
            },
        )
    if nombre == "fragmentos":
        ctx.update(
            categorias=[
                dict(
                    id=1,
                    nombre="Cursos",
                    codigo="CURSOS",
                    activa=True,
                    fragmentos=[
                        dict(
                            id=1,
                            fragment_id="CURSOS.Horarios",
                            mensajes=["Información del curso"],
                            version=2,
                            activo=True,
                        )
                    ],
                )
            ]
        )
    if nombre == "palabras_clave":
        ctx.update(
            palabras=[
                dict(
                    id=1,
                    palabra="transporte",
                    pausa_horas=48,
                    activa=True,
                    mensajes=[
                        dict(
                            id=1,
                            orden=1,
                            tipo="mensaje",
                            texto="Información de transporte",
                            activo=True,
                        )
                    ],
                    recordatorios=[],
                )
            ],
            max_minutos=2880,
        )
    if nombre == "enviar":
        ctx.update(
            categorias={"mensaje": "Mensajes", "palabra_clave": "Palabras clave"},
            canales=["telegram", "whatsapp"],
            opciones={
                "mensaje": [dict(id=1, etiqueta="bienvenida", piezas=2)],
                "palabra_clave": [dict(id=1, etiqueta="transporte", piezas=1)],
            },
        )
    if nombre == "envios":
        ctx.update(
            lotes=[
                dict(
                    id=i,
                    total=120,
                    canal="whatsapp",
                    etiqueta="Inscripciones",
                    estado="en curso" if i == 1 else "terminada",
                    porcentaje=60 if i == 1 else 100,
                    errores=3,
                    quedan=48 if i == 1 else 0,
                    enviados=69 if i == 1 else 117,
                )
                for i in [1, 2]
            ]
        )
    if nombre == "incidencias":
        ctx.update(
            incidencias=[
                dict(
                    id=1,
                    envio_id=22,
                    estado="abierta",
                    detalle="Tiempo de espera agotado",
                    reportado_por="Operador",
                )
            ]
        )
    data[ruta] = render(nombre, **ctx)
    if nombre == "conversaciones":
        convs = [
            dict(canal="whatsapp", client_id="59300000000" + str(i), nombre=t)
            for i, t in enumerate(
                [
                    "Ana García",
                    "Carlos Méndez",
                    "Elena Duarte",
                    "Mario Pérez",
                    "María Arias",
                ],
                1,
            )
        ]
        data["/conversaciones/lista"] = render(
            "_conversaciones_negocio", conversaciones=convs, **ctx
        )
        ctx.update(
            canal="whatsapp",
            client_id=convs[0]["client_id"],
            resumen=convs[0],
            en_el_final=True,
            mensajes=[
                dict(
                    id=i,
                    author="cliente" if i % 2 else "ia",
                    direction="inbound" if i % 2 else "outbound",
                    text=m,
                    message_type="text",
                    created_at=1,
                )
                for i, m in enumerate(
                    [
                        "Buenas tardes. Me interesa el curso.",
                        "Tenemos cupos para este sábado. ¿Qué horario prefieres?",
                        "En la mañana, por favor. ¿Puedo reservar un cupo?",
                    ],
                    1,
                )
            ],
        )
        data["/conversaciones/whatsapp/" + convs[0]["client_id"]] = render(
            "_conversacion_hilo", **ctx
        )
    if nombre == "rag":
        data["/conocimiento/1/detalle"] = render(
            "_chunk_detalle", chunk=ctx["chunks"][0], **ctx
        )
    if nombre == "negocio":
        ctx["cuentas"].append(dict(id=2, usuario="Recepción", activo=True))
    if nombre == "costos":
        ctx.update(
            nombre_proyecto=n["nombre"],
            miga_final="Consumo real",
            migas=[*ctx["migas"], dict(etiqueta=n["nombre"], url="/admin/negocios/1")],
            categorias=[dict(categoria="llm", eventos=8, real_microusd=1000)],
            origenes=[dict(origen="Recepción", categoria="llm", eventos=8, real_microusd=1000)],
            url_costos=ruta,
            historico=[
                dict(fecha=f"2026-12-{i:02d}", costo=i/10, mensajes=i, modelos=[])
                for i in range(1, 13)
            ],
        )
    if nombre == "plantillas":
        data["/mensajes/1/detalle"] = render(
            "_mensaje_detalle", plantilla=ctx["plantillas"][0], **ctx
        )
print(json.dumps(dict(data=data, pages=rutas)))

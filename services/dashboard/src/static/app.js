/* Comportamientos del panel: refresco de fragmentos, edición en línea,
   dos de navegación (menú lateral y menú de cuenta), copiar al portapapeles,
   avisos flotantes, ventanas <dialog>, sus categorías y el visor de
   conversaciones y carga incremental de registros. Todo lo demás son
   formularios HTML normales con POST y
   redirección, que funcionan aunque este archivo no cargue. */

(function () {
  "use strict";

  /* 1. Fragmentos que se actualizan solos.

        <div data-vivo="reportes" data-refrescar="/reportes/lista">…</div>

        El servidor mantiene abierto /eventos y avisa por ahí de QUÉ cambió
        («reportes», «uso»…), nunca de datos. Al llegar el aviso, cada fragmento
        que escuche ese tema vuelve a pedirse. No se consulta nada mientras no
        pase nada, y una consulta del servidor sirve para todas las pestañas
        abiertas a la vez.

        `data-cada` sigue existiendo como respaldo: si el flujo no se puede
        establecer (un proxy que no lo deja pasar, un navegador antiguo), se cae
        al refresco por reloj de siempre y la pantalla nunca queda peor que
        antes. */

  var RESPALDO_TRAS = 3;     // reconexiones fallidas antes de rendirse
  var CIERRA_OCULTA = 60000; // ms de pestaña oculta antes de soltar la conexión
  var CADA_RESPALDO = 10000; // ritmo del refresco por reloj, si toca usarlo

  var flujo = null;
  var fallos = 0;
  var respaldo = null;
  var temporizadorCierre = null;
  var pendienteAlVolver = false;
  var flujoAbiertoAlgunaVez = false;

  function vivos(tema) {
    // Se buscan en el momento y no al cargar la página: así un fragmento que
    // llegó dentro de otro fragmento (o de una ventana flotante) también se
    // actualiza. Antes solo se enganchaba lo que existía al arrancar.
    return Array.prototype.filter.call(
      document.querySelectorAll("[data-refrescar]"),
      function (nodo) {
        if (!tema) return true;
        var suyos = (nodo.getAttribute("data-vivo") || "").split(/[\s,]+/);
        return suyos.indexOf(tema) >= 0;
      }
    );
  }

  /* Pintar sin estropear lo que estabas haciendo.

     Reemplazar por las bravas tiene tres problemas que se notan todos: borra lo
     que estás escribiendo en una celda, cierra la ventana que tuvieras abierta
     dentro y te devuelve al principio de la tabla. */
  function pintar(nodo, html) {
    // Lo más frecuente es que no haya cambiado nada visible: sin esto habría un
    // repintado (y su parpadeo) en cada aviso.
    if (nodo.innerHTML === html) return;

    if (nodo.contains(document.activeElement) && document.activeElement !== document.body) {
      // Estás escribiendo aquí dentro. Se aparca y se pinta al salir del campo.
      nodo.dataset.pendiente = html;
      return;
    }
    if (nodo.querySelector("dialog[open]")) {
      nodo.dataset.pendiente = html;
      return;
    }

    var desplazado = nodo.scrollTop;
    var tabla = nodo.querySelector(".tabla-scroll");
    var lateralmente = tabla ? tabla.scrollLeft : 0;

    nodo.innerHTML = html;
    delete nodo.dataset.pendiente;

    nodo.scrollTop = desplazado;
    var nueva = nodo.querySelector(".tabla-scroll");
    if (nueva) nueva.scrollLeft = lateralmente;
  }

  // Lo que quedó aparcado se pinta en cuanto sueltas el campo o cierras la
  // ventana, no en el siguiente aviso: si no, un dato viejo se quedaría en
  // pantalla hasta que volviera a cambiar algo.
  function pintarPendientes() {
    document.querySelectorAll("[data-pendiente]").forEach(function (nodo) {
      if (nodo.contains(document.activeElement) && document.activeElement !== document.body) return;
      if (nodo.querySelector("dialog[open]")) return;
      var html = nodo.dataset.pendiente;
      delete nodo.dataset.pendiente;
      pintar(nodo, html);
    });
  }
  document.addEventListener("focusout", function () { setTimeout(pintarPendientes, 0); });
  document.addEventListener("close", pintarPendientes, true);

  function refrescar(nodo) {
    var url = nodo.getAttribute("data-refrescar");
    if (!url || nodo.dataset.enVuelo === "1") return;
    nodo.dataset.enVuelo = "1";
    fetch(url, { headers: { "X-Fragmento": "1" } })
      .then(function (r) { return r.ok ? r.text() : null; })
      .then(function (html) { if (html !== null) pintar(nodo, html); })
      .catch(function () { /* un fallo puntual de red no debe romper la página */ })
      .then(function () { delete nodo.dataset.enVuelo; });
  }

  // El ID detecta filas nuevas, incluso si WhatsApp las entregó tarde.
  // Usa el mismo orden que el servidor, incluidas las referencias entre mensajes.
  function ordenarMensajesChat(chat) {
    var ids = new Set();
    var mensajes = Array.from(chat.querySelectorAll("[data-id][data-instante]"))
      .filter(function (mensaje) {
        if (ids.has(mensaje.dataset.id)) {
          mensaje.remove();
          return false;
        }
        ids.add(mensaje.dataset.id);
        return true;
      })
      .sort(function (a, b) {
        return Number(a.dataset.instante) - Number(b.dataset.instante) ||
          Number(a.dataset.orden) - Number(b.dataset.orden) ||
          Number(b.dataset.profundidad) - Number(a.dataset.profundidad) ||
          Number(a.dataset.id) - Number(b.dataset.id);
      });

    chat.querySelectorAll(".separador-dia, .vacio").forEach(function (nodo) {
      nodo.remove();
    });
    var dia = "";
    var fragmento = document.createDocumentFragment();
    mensajes.forEach(function (mensaje) {
      if (dia !== mensaje.dataset.dia) {
        dia = mensaje.dataset.dia;
        var separador = document.createElement("div");
        separador.className = "separador-dia";
        var fecha = document.createElement("span");
        fecha.textContent = mensaje.dataset.diaLargo;
        separador.appendChild(fecha);
        fragmento.appendChild(separador);
      }
      fragmento.appendChild(mensaje);
    });
    chat.appendChild(fragmento);
  }

  function estirarChat(chat) {
    if (chat.dataset.enVuelo === "1") {
      // Puede entrar otro aviso mientras todavía se está leyendo el anterior
      // (es habitual: primero se guarda lo que escribió el cliente y enseguida
      // la respuesta del bot). No se puede ignorar: si la primera consulta ya
      // salió de Postgres, ese segundo mensaje quedaría invisible hasta el
      // próximo aviso o hasta recargar la página.
      chat.dataset.colaPendiente = "1";
      return;
    }
    chat.dataset.enVuelo = "1";

    var url = chat.getAttribute("data-cola") +
              "&desde=" + encodeURIComponent(chat.dataset.ultimoId || "0");

    fetch(url, { headers: { "X-Fragmento": "1" } })
      .then(async function (r) {
        if (!r.ok) return;
        var html = await r.text();
        var cursor = Number(r.headers.get("X-Chat-Cursor") || "0");
        var pausa = r.headers.get("X-Chat-Pausa");
        var hilo = chat.closest("[data-estructura-chat]");
        var estados = hilo && hilo.querySelector(".estados-chat");
        if (pausa !== null && estados) {
          var indicador = estados.querySelector("[data-pausa-ia]");
          if (pausa) {
            if (!indicador) {
              indicador = document.createElement("span");
              indicador.className = "pastilla alerta";
              indicador.setAttribute("data-pausa-ia", "");
              estados.prepend(indicador);
            }
            indicador.textContent = decodeURIComponent(pausa);
          } else if (indicador) {
            indicador.remove();
          }
        }
        var desplazador = chat.closest("[data-mensajes-scroll]") || chat;
        var abajo = desplazador.scrollHeight - desplazador.scrollTop - desplazador.clientHeight < 80;
        var presentes = new Map(Array.from(chat.querySelectorAll("[data-id]"),
          function (nodo) { return [nodo.dataset.id, nodo]; }));
        var antes = presentes.size;
        var ancla = Array.from(presentes.values()).find(function (mensaje) {
          return mensaje.getBoundingClientRect().bottom > desplazador.getBoundingClientRect().top;
        });
        var posicionAncla = ancla ? ancla.getBoundingClientRect().top : 0;
        var fragmento = document.createElement("template");
        fragmento.innerHTML = html;
        var ultimoId = Number(chat.dataset.ultimoId || 0);
        var cargadoCompleto = !chat.querySelector("[data-mensajes-anteriores]");
        fragmento.content.querySelectorAll("[data-id]").forEach(function (mensaje) {
          var anterior = presentes.get(mensaje.dataset.id);
          if (anterior) {
            anterior.replaceWith(mensaje);
            if (ancla === anterior) ancla = mensaje;
          } else if (Number(mensaje.dataset.id) <= ultimoId && !cargadoCompleto) {
            mensaje.remove();
          }
        });
        if (fragmento.content.querySelector("[data-id]") || html.trim()) {
          chat.appendChild(fragmento.content);
          ordenarMensajesChat(chat);
        }
        chat.dataset.ultimoId = String(Math.max(ultimoId, cursor));

        if (abajo || chat.dataset.forzarAbajo === "1") {
          desplazador.scrollTop = desplazador.scrollHeight;
          delete chat.dataset.forzarAbajo;
          ocultarAvisoNuevos(desplazador);
        } else {
          if (ancla) desplazador.scrollTop += ancla.getBoundingClientRect().top - posicionAncla;
          var nuevos = chat.querySelectorAll("[data-id]").length - antes;
          if (nuevos > 0) mostrarAvisoNuevos(desplazador, nuevos);
        }
      })
      .catch(function () { /* lo reintenta el flujo o el respaldo */ })
      .then(function () {
        delete chat.dataset.enVuelo;
        if (chat.dataset.colaPendiente === "1") {
          delete chat.dataset.colaPendiente;
          estirarChat(chat);
        }
      });
  }

  function ocultarAvisoNuevos(desplazador) {
    var boton = desplazador && desplazador.querySelector("[data-mensajes-nuevos]");
    if (!boton) return;
    boton.hidden = true;
    boton.dataset.total = "0";
  }

  function mostrarAvisoNuevos(desplazador, cantidad) {
    var boton = desplazador && desplazador.querySelector("[data-mensajes-nuevos]");
    if (!boton) return;
    var total = Number(boton.dataset.total || 0) + Number(cantidad || 0);
    boton.dataset.total = String(total);
    boton.textContent = total + (total === 1 ? " mensaje nuevo" : " mensajes nuevos");
    boton.hidden = false;
  }

  function estirarChats() {
    document.querySelectorAll("[data-cola]").forEach(function (chat) {
      estirarChat(chat);
    });
  }

  // Puesta al día completa. Importa que incluya las colas del chat: durante
  // una desconexión no llega ningún tema que las dispare y los fragmentos
  // normales por sí solos no añaden las burbujas nuevas.
  function ponerAlDia() {
    estirarChats();
    actualizarListasConversaciones();
    vivos(null).forEach(refrescar);
  }

  function refrescarTema(tema) {
    // Con la pestaña de fondo no se pide nada: se pone al día al volver.
    if (document.hidden) {
      pendienteAlVolver = true;
      return;
    }
    if (tema === "conversaciones") {
      estirarChats();
      actualizarListasConversaciones();
    }
    if (tema === "bloqueos") refrescarHilosActivos();
    vivos(tema).forEach(refrescar);
  }

  function activarRespaldo() {
    if (respaldo) return;
    respaldo = setInterval(function () {
      if (document.hidden) return;
      ponerAlDia();
    }, CADA_RESPALDO);
  }

  function abrirFlujo() {
    if (flujo || respaldo || !window.EventSource) return;

    flujo = new EventSource("/eventos");

    flujo.onopen = function () {
      fallos = 0;
      // EventSource se reconecta sin crear otro objeto. El servidor empieza
      // entonces con una foto nueva como referencia y no reenvía lo ocurrido
      // durante el corte; por eso hay que pedir explícitamente lo que falte.
      if (flujoAbiertoAlgunaVez) ponerAlDia();
      flujoAbiertoAlgunaVez = true;
    };

    flujo.onmessage = function (e) {
      (e.data || "").split(",").forEach(function (tema) {
        if (tema) refrescarTema(tema);
      });
    };

    flujo.onerror = function () {
      // EventSource reconecta solo; solo hay que contar los intentos para saber
      // cuándo dejar de insistir y encender el respaldo.
      if (flujo && flujo.readyState === EventSource.CLOSED) {
        flujo = null;
      }
      if (++fallos >= RESPALDO_TRAS) {
        cerrarFlujo();
        activarRespaldo();
      }
    };
  }

  function cerrarFlujo() {
    if (!flujo) return;
    flujo.close();
    flujo = null;
  }

  /* El flujo lo abre el CONTENIDO de la página, no el armazón.

     `[data-secundario]` (el menú lateral) se actualiza si hay flujo, pero no lo
     abre: está en todas las pantallas, y dejándolo abrir se llevaba una de las
     seis conexiones que Chrome permite por origen en HTTP/1.1 en CADA página,
     incluidas las de catálogo que no tienen nada que refrescar. Al sexto cambio
     de pestaña el navegador se quedaba sin ranuras y todo se quedaba pensando. */
  function necesitanFlujo() {
    return document.querySelectorAll(
      "[data-refrescar]:not([data-secundario]), [data-cola], [data-conv-inicio]"
    ).length;
  }

  if (necesitanFlujo()) {
    abrirFlujo();

    /* Al salir de la página se suelta la conexión a mano. El navegador acabaría
       haciéndolo, pero no siempre a tiempo: la petición de la página siguiente
       sale ANTES de que se descarte la actual, así que una ranura que se libera
       tarde es una ranura que a la siguiente le falta. `pagehide` es el evento
       que sí se dispara al navegar (y también al volver atrás). */
    window.addEventListener("pagehide", cerrarFlujo);

    /* Con la pestaña de fondo se suelta la conexión al minuto. No es por
       ahorrar servidor —una conexión dormida no cuesta— sino por el navegador:
       en HTTP/1.1 solo permite seis conexiones por origen y cada EventSource
       ocupa una. Con siete pestañas del panel abiertas, la séptima se quedaba
       esperando para siempre. */
    document.addEventListener("visibilitychange", function () {
      if (document.hidden) {
        temporizadorCierre = setTimeout(cerrarFlujo, CIERRA_OCULTA);
        return;
      }
      clearTimeout(temporizadorCierre);
      abrirFlujo();
      // Puesta al día: mientras no mirabas pudo cambiar cualquier cosa.
      if (pendienteAlVolver || !flujo) {
        pendienteAlVolver = false;
        ponerAlDia();
      }
    });
  }

  /* 2. Menú lateral.
        En escritorio se pliega (y la preferencia se recuerda); en pantalla
        estrecha se abre sobre el contenido con un velo que lo cierra. */
  // El ancho sale del CSS (`--bp-lateral`), no de un número escrito aquí: la
  // media query y esta comprobación tienen que ser el MISMO valor, y estando en
  // dos archivos se quedaba uno sin actualizar.
  var anchoLateral = getComputedStyle(document.documentElement)
    .getPropertyValue("--bp-lateral").trim() || "900px";
  var ESTRECHO = "(max-width: " + anchoLateral + ")";
  var velo = document.querySelector(".velo");

  function esEstrecho() {
    return window.matchMedia(ESTRECHO).matches;
  }

  var lateral = document.getElementById("lateral");
  var botonLateral = document.querySelector("button[data-alternar='lateral']");

  function pintarVelo() {
    if (!lateral) return;
    var movil = esEstrecho();
    var abierto = movil ? document.body.classList.contains("lateral-abierto") :
      !document.body.classList.contains("lateral-plegado");
    velo.hidden = !(movil && abierto);
    lateral.inert = !abierto;
    document.querySelector("main").inert = movil && abierto;
    document.body.classList.toggle("menu-movil-activo", movil && abierto);
    botonLateral.setAttribute("aria-expanded", String(abierto));
  }

  if (localStorage.getItem("lateral") === "plegado") {
    document.body.classList.add("lateral-plegado");
  }

  pintarVelo();
  document.addEventListener("click", function (e) {
    var disparador = e.target.closest && e.target.closest("[data-alternar='lateral']");
    if (!disparador) return;

    if (esEstrecho()) {
      document.body.classList.toggle("lateral-abierto");
      pintarVelo();
      if (lateral.inert) botonLateral.focus();
      else lateral.querySelector("nav a")?.focus();
      return;
    }

    var plegado = document.body.classList.toggle("lateral-plegado");
    localStorage.setItem("lateral", plegado ? "plegado" : "abierto");
    pintarVelo();
  });

  // Al pasar a escritorio se descarta el estado de móvil: si no, el velo
  // quedaría tapando el panel al girar el teléfono o ensanchar la ventana.
  window.matchMedia(ESTRECHO).addEventListener("change", function () {
    document.body.classList.remove("lateral-abierto");
    pintarVelo();
  });

  /* 3. Menú de cuenta (arriba a la derecha). */
  document.addEventListener("click", function (e) {
    var contenedor = document.querySelector("[data-menu]");
    if (!contenedor) return;

    var menu = contenedor.querySelector(".menu");
    var abre = e.target.closest && e.target.closest("[data-abre-menu]");

    if (abre && contenedor.contains(abre)) {
      menu.hidden = !menu.hidden;
      abre.setAttribute("aria-expanded", String(!menu.hidden));
      return;
    }
    // Cualquier clic fuera lo cierra.
    if (!menu.hidden && !menu.contains(e.target)) {
      menu.hidden = true;
      contenedor.querySelector("[data-abre-menu]").setAttribute("aria-expanded", "false");
    }
  });

  document.addEventListener("click", function (e) {
    var nodo = e.target.closest("[data-copiar]");
    if (!nodo) return;
    var valor = nodo.dataset.copiar || nodo.textContent.trim();
    if (!navigator.clipboard) {
      mostrarAviso("Portapapeles no disponible", true);
      return;
    }
    navigator.clipboard.writeText(valor).then(function () {
      mostrarAviso("Copiado");
    }).catch(function () { mostrarAviso("No se pudo copiar", true); });
  });

  function mostrarAviso(texto, error) {
    var aviso = document.createElement("div");
    aviso.className = "toast" + (error ? " malo" : "");
    aviso.setAttribute("role", error ? "alert" : "status");
    aviso.textContent = texto;
    var dialogo = document.querySelector("dialog[open]:not(.solapado)");
    if (dialogo) {
      var avisos = dialogo.querySelector(".avisos");
      if (!avisos) {
        avisos = document.createElement("div");
        avisos.className = "avisos";
        dialogo.append(avisos);
      }
      avisos.append(aviso);
    } else document.querySelector(".avisos")?.append(aviso);
    setTimeout(function () { aviso.remove(); }, error ? 7000 : 4000);
  }

  /* 5. Avisos flotantes (abajo a la derecha).
        Los de éxito se van solos a los 4 s; los errores esperan a que los
        cierres, porque un error que desaparece sin que lo leas no sirve. */
  document.querySelectorAll(".toast[data-auto]").forEach(function (toast) {
    setTimeout(function () { toast.remove(); }, 4000);
  });

  document.addEventListener("click", function (e) {
    var cerrar = e.target.closest && e.target.closest(".toast .cerrar");
    if (cerrar) cerrar.closest(".toast").remove();
  });

  /* 6. Ventanas flotantes.
        <button data-abre="config">…</button> abre <dialog id="config">.
        Se usa el <dialog> nativo: trae el foco atrapado, el fondo inerte y el
        cierre con Escape sin escribir nada de eso a mano.

        Los formularios que cambian algo irreversible (regenerar el webhook,
        eliminar) viven dentro de su propio <dialog> de confirmación, así que
        no hace falta un confirm() aparte. */
  var cargasFragmento = new WeakMap();
  var dialogos = [];
  var restaurandoEditor = false;
  var formulariosModificados = new WeakSet();

  function enfocarDisparador(disparador) {
    if (!disparador?.isConnected) return;
    var opciones = disparador.closest(".opciones");
    if (opciones && !opciones.open) opciones.querySelector("summary").focus();
    else disparador.focus({ preventScroll: true });
  }

  function abrirDialogo(dialogo, disparador) {
    if (!dialogo || dialogo.open) return;
    var padre = dialogos.at(-1)?.dialogo;
    if (padre && !padre.contains(dialogo)) padre.classList.add("solapado");
    dialogos.push({ dialogo: dialogo, disparador: disparador });
    if (disparador?.matches("[data-abre]") && dialogo.classList.contains("editor-panel") &&
        !restaurandoEditor) {
      history.pushState({ editor: dialogo.id }, "", location.href);
    }
    var titulo = dialogo.querySelector(".cabecera h2");
    if (titulo && !dialogo.hasAttribute("aria-labelledby")) {
      titulo.id ||= dialogo.id + "-titulo";
      dialogo.setAttribute("aria-labelledby", titulo.id);
    }
    dialogo.showModal();
  }

  function cerrarEditor(dialogo) {
    var pendientes = Array.from(dialogo.querySelectorAll("form")).filter(function (form) {
      return form.closest("dialog") === dialogo && formulariosModificados.has(form);
    });
    if (dialogo.classList.contains("editor-panel") && pendientes.length) {
      if (restaurandoEditor) history.pushState({ editor: dialogo.id }, "", location.href);
      var confirmar = document.getElementById("confirmar-salida");
      abrirDialogo(confirmar, document.activeElement);
      confirmar.querySelector("[data-descartar]").onclick = function () {
        pendientes.forEach(function (form) {
          var lista = form.querySelector("[data-lista-mensajes]");
          if (lista && filasOriginales.has(lista)) {
            lista.replaceChildren(...filasOriginales.get(lista));
            filasOriginales.delete(lista);
            renumerarMensajes(form);
          }
          form.reset();
          form.querySelectorAll("[data-revela], [data-pausa-indefinida]").forEach(function (campo) {
            campo.dispatchEvent(new Event("change", { bubbles: true }));
          });
          form.querySelectorAll("textarea").forEach(function (campo) {
            campo.dispatchEvent(new Event("input", { bubbles: true }));
          });
          formulariosModificados.delete(form);
        });
        confirmar.close();
        dialogo.close();
      };
      return;
    }
    dialogo.close();
  }

  document.addEventListener("cancel", function (e) {
    e.preventDefault();
    cerrarEditor(e.target);
  }, true);
  document.addEventListener("close", function (e) {
    var indice = dialogos.findIndex(function (entrada) { return entrada.dialogo === e.target; });
    if (indice < 0) return;
    var entrada = dialogos.splice(indice, 1)[0];
    if (history.state?.editor === e.target.id) history.back();
    var ultimo = dialogos.at(-1);
    if (ultimo) ultimo.dialogo.classList.remove("solapado");
    if (!ultimo || ultimo.dialogo.contains(entrada.disparador)) enfocarDisparador(entrada.disparador);
  }, true);
  window.addEventListener("popstate", function (evento) {
    var id = evento.state?.editor;
    var abiertos = dialogos.filter(function (entrada) { return entrada.dialogo.open; });
    var ultimo = abiertos.at(-1)?.dialogo;
    var editor = abiertos.findLast(function (entrada) {
      return entrada.dialogo.classList.contains("editor-panel");
    })?.dialogo;
    if (id === editor?.id) return;

    restaurandoEditor = true;
    try {
      var destino = id ? document.getElementById(id) : null;
      var disparador = id && document.querySelector('[data-abre="' + CSS.escape(id) + '"]');
      if (destino && !destino.open && disparador) {
        disparador.click();
      } else if (editor && ultimo === editor) {
        cerrarEditor(editor);
      } else if (editor && ultimo) {
        history.pushState({ editor: editor.id }, "", location.href);
        cerrarEditor(ultimo);
      }
    } finally {
      restaurandoEditor = false;
    }
  });

  function marcarCambio(e) {
    var form = e.target.closest(".editor-panel form");
    if (form && !e.target.matches("[data-buscar-modelo]")) formulariosModificados.add(form);
  }
  document.addEventListener("input", marcarCambio);
  document.addEventListener("change", marcarCambio);
  document.addEventListener("submit", function (e) {
    formulariosModificados.delete(e.target);
  });

  function abrirDesde(elemento, objetivo) {
    // Un control PROPIO dentro de algo que abre ventana manda sobre él. Pasa en
    // las bandas del conocimiento: la banda entera abre la edición, pero lleva
    // dentro el visto de activar/desactivar. Sin esto, pulsar el visto enviaría
    // su formulario Y abriría la ventana encima.
    var control = elemento.closest("button, a, input, label, select, textarea, [data-copiar]");
    if (control && control !== objetivo && objetivo.contains(control)) return false;

    var destino = document.getElementById(objetivo.getAttribute("data-abre"));
    if (!destino || !destino.showModal) return false;
    abrirDialogo(destino, objetivo);
    return true;
  }

  document.addEventListener("click", function (e) {
    var siguiente = e.target.closest("[data-siguiente-dialogo]");
    if (siguiente) {
      var anterior = siguiente.closest("dialog");
      anterior.close();
      abrirDialogo(document.getElementById(siguiente.dataset.siguienteDialogo), null);
      return;
    }
    var abre = e.target.closest && e.target.closest("[data-abre]");
    if (abre && abrirDesde(e.target, abre)) return;

    var cierra = e.target.closest && e.target.closest("[data-cierra]");
    if (cierra) {
      var dialogo = cierra.closest("dialog");
      if (dialogo) cerrarEditor(dialogo);
    }
  });

  // Lo que se pulsa con el ratón se abre también con el teclado. Un <article>
  // que abre una ventana no es un botón para el navegador, así que Enter y
  // Espacio hay que atenderlos a mano o la página no se puede usar sin ratón.
  document.addEventListener("keydown", function (e) {
    if (e.key !== "Enter" && e.key !== " ") return;
    var abre = e.target.closest && e.target.closest("[data-abre][tabindex]");
    if (!abre || abre !== e.target) return;
    e.preventDefault();
    // click() recorre también los comportamientos de carga diferida asociados
    // al elemento; llamar solo abrirDesde() abría una ventana vacía al usar
    // teclado en Mensajes.
    abre.click();
  });

  /* 7b. Ventanas que se abren solas al cargar.
        <dialog data-abrir-al-cargar>: tras guardar, el servidor redirige aquí y
        marca la ventana en la que estabas. Sin esto, cada guardado te devolvía
        a la lista y había que volver a buscar el mensaje y abrir sus dos
        ventanas otra vez.

        Se abren de la más externa a la más interna (por orden en el documento),
        que es como quedan apiladas: al cerrar la de arriba aparece la de
        debajo, igual que si las hubieras abierto tú. */
  document.querySelectorAll("dialog[data-abrir-al-cargar]").forEach(function (dialogo) {
    abrirDialogo(dialogo, null);
    if (dialogo.hasAttribute("data-carga-inicial")) cargarFragmento(dialogo);
  });

  /* 7c. Un switch que enseña u oculta lo que depende de él.
        <input type="checkbox" data-revela="media-3"> muestra u oculta #media-3.
        Es solo presentación: quien decide de verdad si hay adjunto es el valor
        del switch al enviar el formulario, así que si este archivo no carga se
        ven todos los campos y el formulario funciona igual. */
  document.querySelectorAll("[data-revela]").forEach(function (interruptor) {
    var destino = document.getElementById(interruptor.getAttribute("data-revela"));
    if (!destino) return;

    interruptor.addEventListener("change", function () {
      destino.hidden = !interruptor.checked;
    });
  });

  /* 7e. Un desplegable que filtra a otro.
        <select data-filtra="referencia_id"> deja visibles en #referencia_id solo
        las <option data-grupo="..."> de la categoría elegida.

        Se mandan las tres listas de una vez y se filtran aquí en vez de recargar
        la página al cambiar de categoría: recargar perdería la lista de números
        que ya se había pegado en el formulario. */
  document.querySelectorAll("[data-filtra]").forEach(function (maestro) {
    var destino = document.getElementById(maestro.getAttribute("data-filtra"));
    if (!destino) return;

    function filtrar() {
      var grupo = maestro.value;
      var primera = -1;
      Array.prototype.forEach.call(destino.options, function (opcion, i) {
        var suya = opcion.getAttribute("data-grupo") === grupo;
        opcion.hidden = !suya;
        if (suya && primera < 0 && !opcion.disabled) primera = i;
      });

      var actual = destino.selectedOptions[0];
      if (actual && !actual.hidden && !actual.disabled) return;

      // Se mueve por ÍNDICE, nunca por `value`. Los tres orígenes son tablas
      // distintas y sus ids se repiten: el mensaje 1 y la palabra clave 1
      // conviven en esta lista. Asignando por valor, el desplegable se posaba en
      // la primera opción con ese id —la de otra categoría— y la pantalla
      // enseñaba un nombre mientras se enviaba otro.
      destino.selectedIndex = primera;
    }

    maestro.addEventListener("change", filtrar);
    filtrar();
  });

  /* 7f. Cargar un fragmento dentro de un elemento al pulsar.
        <button data-carga="/ruta" data-carga-en="id-destino">

        Lo usan las sesiones de envío: el detalle de una tanda (qué número falló
        y por qué) se pide al ABRIR su ventana, no al pintar la lista. Con veinte
        sesiones serían veinte consultas en cada refresco de las barras. */
  function cargarFragmento(disparador, ruta) {
    var destino = document.getElementById(disparador.dataset.cargaEn);
    var url = ruta || disparador.dataset.carga || disparador.dataset.cargaInicial;
    if (!destino || !url) return false;
    cargasFragmento.get(destino)?.abort();
    var solicitud = new AbortController();
    cargasFragmento.set(destino, solicitud);
    destino.innerHTML = '<p class="vacio" role="status">Cargando…</p>';
    destino.setAttribute("aria-busy", "true");

    fetch(url, { headers: { "X-Fragmento": "1" }, signal: solicitud.signal })
      .then(function (r) {
        if (!r.ok || r.redirected) throw new Error();
        return r.text();
      })
      .then(function (html) {
        if (solicitud.signal.aborted) return;
        destino.innerHTML = html;
        var operador = destino.closest("dialog");
        var titulo = destino.querySelector(".cabecera h2");
        if (titulo && operador) {
          titulo.id ||= operador.id + "-titulo";
          operador.setAttribute("aria-labelledby", titulo.id);
        }
        prepararEditores(destino);
        iniciarContadores(destino);
        if (operador?.open) {
          var foco = destino.querySelector(".cabecera button, .cuerpo input");
          if (foco) foco.focus({ preventScroll: true });
          destino.querySelectorAll("dialog[data-abrir-al-cargar]").forEach(function (dialogo) {
            abrirDialogo(dialogo, foco);
          });
        }
      })
      .catch(function () {
        if (solicitud.signal.aborted) return;
        destino.innerHTML = '<div class="cuerpo"><p role="alert">No se pudo cargar.</p><button type="button">Reintentar</button> <button type="button" data-cierra>Cerrar</button></div>';
        destino.querySelector("button").addEventListener("click", function () { cargarFragmento(disparador, url); });
      })
      .finally(function () {
        if (cargasFragmento.get(destino) === solicitud) destino.removeAttribute("aria-busy");
      });
    return true;
  }

  document.addEventListener("click", function (e) {
    var disparador = e.target.closest && e.target.closest("[data-carga]");
    if (!disparador) return;
    var control = e.target.closest("button, a, input, label, select, textarea");
    if (control && control !== disparador && disparador.contains(control)) return;
    // Si es un enlace se carga en su sitio en vez de navegar fuera.
    e.preventDefault();
    cargarFragmento(disparador);
  });

  // Los editores cargados por fragmento también pueden revelar sus campos de
  // adjunto. Delegar el cambio evita tener que volver a registrar listeners.
  document.addEventListener("change", function (e) {
    var interruptor = e.target.closest && e.target.closest("[data-revela]");
    if (!interruptor) return;
    var destino = document.getElementById(interruptor.getAttribute("data-revela"));
    if (destino) destino.hidden = !interruptor.checked;
  });

  /* Editor de cadenas de fragmentos. Los textareas comparten `name=mensajes`;
     su orden en el DOM es exactamente el orden que recibe FastAPI. */
  var filasOriginales = new WeakMap();
  function renumerarMensajes(editor) {
    if (!editor) return;
    editor.querySelectorAll("[data-lista-mensajes] .editor-mensaje").forEach(function (fila, i) {
      var numero = fila.querySelector(".numero-mensaje");
      if (numero) numero.textContent = String(i + 1);
      fila.querySelector("textarea").setAttribute("aria-label", "Mensaje " + (i + 1));
      fila.querySelector("[data-mensaje-subir]").disabled = !fila.previousElementSibling;
      fila.querySelector("[data-mensaje-bajar]").disabled = !fila.nextElementSibling;
    });
  }

  document.addEventListener("click", function (e) {
    var boton = e.target.closest && e.target.closest(
      "[data-mensaje-agregar], [data-mensaje-subir], [data-mensaje-bajar], [data-mensaje-quitar]"
    );
    if (!boton) return;
    var editor = boton.closest("[data-editor-mensajes]");
    var lista = editor && editor.querySelector("[data-lista-mensajes]");
    if (!lista) return;
    if (!filasOriginales.has(lista)) filasOriginales.set(lista, Array.from(lista.children));
    formulariosModificados.add(editor);
    if (boton.hasAttribute("data-mensaje-agregar")) {
      var fila = document.createElement("div");
      fila.className = "editor-mensaje";
      fila.innerHTML = '<span class="numero-mensaje"></span><textarea name="mensajes" rows="5" required></textarea>' +
        '<span class="controles-mensaje"><button type="button" class="mini" data-mensaje-subir aria-label="Subir">↑</button>' +
        '<button type="button" class="mini" data-mensaje-bajar aria-label="Bajar">↓</button>' +
        '<button type="button" class="mini" data-mensaje-quitar aria-label="Quitar">×</button></span>';
      lista.appendChild(fila);
      fila.querySelector("textarea").focus();
    } else {
      var actual = boton.closest(".editor-mensaje");
      if (!actual) return;
      if (boton.hasAttribute("data-mensaje-subir") && actual.previousElementSibling) {
        lista.insertBefore(actual, actual.previousElementSibling);
      } else if (boton.hasAttribute("data-mensaje-bajar") && actual.nextElementSibling) {
        lista.insertBefore(actual.nextElementSibling, actual);
      } else if (boton.hasAttribute("data-mensaje-quitar")) {
        if (lista.querySelectorAll(".editor-mensaje").length > 1) actual.remove();
        else actual.querySelector("textarea").value = "";
      }
    }
    renumerarMensajes(editor);
  });

  /* 7d. Contador de caracteres.
        <textarea data-contador="2000"> pinta debajo cuántos lleva y se pone en
        rojo al pasarse. El límite se aplica igual en el servidor: esto solo
        evita escribir de más para enterarte al guardar. */
  function iniciarContadores(raiz) {
    raiz.querySelectorAll("[data-contador]").forEach(function (campo) {
      if (campo.dataset.contadorActivo) return;
      campo.dataset.contadorActivo = "1";
      var limite = Number(campo.dataset.contador);
      var salida = document.createElement("p");
      salida.className = "contador";
      campo.after(salida);
      function pintar() {
        salida.textContent = campo.value.length + " / " + limite;
        salida.classList.toggle("pasado", campo.value.length > limite);
      }
      campo.addEventListener("input", pintar);
      pintar();
    });
  }
  iniciarContadores(document);

  function prepararEditores(raiz) {
    raiz.querySelectorAll("[data-editor-mensajes]").forEach(renumerarMensajes);
    var editores = Array.from(raiz.querySelectorAll("dialog.editor-panel"));
    if (raiz.closest) {
      var exterior = raiz.closest("dialog.editor-panel");
      if (exterior) {
        editores.push(exterior);
        if (raiz.parentNode === exterior) raiz.setAttribute("data-editor-contenido", "");
      }
    }
    editores.forEach(function (editor) {
      editor.querySelectorAll("form").forEach(function (form, indice) {
        if (form.closest("dialog") !== editor || form.matches("[data-configuracion-mensajes]")) return;
        var pie = form.querySelector(".pie-dialogo-prompt") || Array.from(form.children).find(function (nodo) {
          return nodo.matches(".linea") && nodo.querySelector(".primario");
        });
        if (!pie || pie.querySelector("input, select, textarea")) return;
        pie.classList.add("pie-editor", "pie-editor-local");
        if (!editor.querySelector(".dialogo-secciones")) {
          form.id ||= editor.id + "-formulario-" + indice;
          pie.querySelectorAll("button:not([type=button])").forEach(function (boton) {
            boton.setAttribute("form", form.id);
          });
          var cuerpo = pie.closest(".cuerpo");
          if (cuerpo && cuerpo !== form) {
            var contenedorPie = editor.querySelector(":scope > [data-editor-contenido]") || editor;
            contenedorPie.append(pie);
            cuerpo.classList.add("cuerpo-con-pie");
          }
        }
      });
    });
  }
  prepararEditores(document);

  document.addEventListener("click", function (e) {
    document.querySelectorAll(".opciones[open]").forEach(function (opciones) {
      if (!opciones.contains(e.target) || e.target.closest(".opciones-lista [data-abre]")) opciones.open = false;
    });
  });

  document.addEventListener("keydown", function (e) {
    if (e.key !== "Escape" || document.querySelector("dialog[open]")) return;
    var opciones = e.target.closest(".opciones[open]");
    if (opciones) {
      opciones.open = false;
      opciones.querySelector("summary").focus();
      return;
    }
    var menu = document.querySelector("[data-menu] .menu:not([hidden])");
    if (menu) {
      menu.hidden = true;
      var boton = document.querySelector("[data-abre-menu]");
      boton.setAttribute("aria-expanded", "false");
      boton.focus();
    } else if (document.body.classList.contains("lateral-abierto")) {
      document.body.classList.remove("lateral-abierto");
      pintarVelo();
      botonLateral.focus();
    }
  });

  /* 7. Categorías dentro de una ventana flotante.
        <nav> con <button data-pestana="cfg-general"> y secciones [data-panel]
        con ese id. Sin esto, la configuración de un cliente sería un formulario
        interminable en una sola columna.

        Es solo mostrar y ocultar: cada sección es un formulario normal que
        funciona por su cuenta, así que si este archivo no carga, se ven todas
        seguidas y se pueden usar igual. */
  document.addEventListener("click", function (e) {
    var boton = e.target.closest && e.target.closest("[data-pestana]");
    if (!boton) return;
    var contenedor = boton.closest("[data-pestanas]");
    if (!contenedor) return;

    contenedor.querySelectorAll("[data-pestana]").forEach(function (otro) {
      otro.classList.toggle("activo", otro === boton);
      otro.setAttribute("aria-pressed", String(otro === boton));
    });
    var destino = boton.getAttribute("data-pestana");
    var seccion = boton.closest("form")?.elements.seccion;
    if (seccion) seccion.value = destino;
    contenedor.querySelectorAll("[data-panel]").forEach(function (panel) {
      panel.hidden = panel.id !== destino;
    });
  });

  /* Publicidad: los ejemplos son texto literal, nunca HTML ni expresiones. */
  var ejemplosPublicidad = {
    dia: "lunes 26 de octubre", hora: "8:00 a. m.", valor: "10000",
    enlace: "https://chat.whatsapp.com/EJEMPLO"
  };
  document.querySelectorAll("[data-editor-publicidad]").forEach(function (editor) {
    var campo = editor.querySelector("[data-texto-publicidad]");
    var previa = editor.querySelector("[data-previa-publicidad]");
    function actualizar() {
      previa.textContent = campo.value.replace(/\{(dia|hora|valor|enlace)\}/g, function (_, clave) {
        return ejemplosPublicidad[clave];
      });
      var resto = campo.value.replace(/\{(dia|hora|valor|enlace)\}/g, "");
      campo.setCustomValidity(/[{}]/.test(resto) ? "Usa solamente {dia}, {hora}, {valor} y {enlace}, con sus llaves completas." :
        (!campo.value.trim() ? "Escribe el texto del recordatorio." : ""));
    }
    campo.addEventListener("input", actualizar);
    editor.querySelectorAll("[data-inserta-variable]").forEach(function (boton) {
      boton.addEventListener("click", function () {
        var variable = "{" + boton.getAttribute("data-inserta-variable") + "}";
        if (campo.value.length - (campo.selectionEnd - campo.selectionStart) + variable.length > 2000) return;
        campo.setRangeText(variable, campo.selectionStart, campo.selectionEnd, "end");
        campo.focus();
        actualizar();
      });
    });
    actualizar();
  });
  document.querySelectorAll("[data-configuracion-mensajes]").forEach(function (formulario) {
    function mostrarCampo(campo) {
      var panel = campo && campo.closest("[data-panel]");
      var seccion = panel ? panel.id : formulario.elements.seccion.value;
      var boton = formulario.querySelector('[data-pestana="' + CSS.escape(seccion) + '"]') ||
        formulario.querySelector("[data-pestana]");
      if (boton) boton.click();
    }
    mostrarCampo(formulario.querySelector('[aria-invalid="true"]'));
    // Mostrar el primer error, aunque otros controles de secciones ocultas fallen.
    var mostrandoError = false;
    formulario.addEventListener("invalid", function (evento) {
      if (mostrandoError) return;
      mostrandoError = true;
      mostrarCampo(evento.target);
      Promise.resolve().then(function () { mostrandoError = false; });
    }, true);
  });

  /* 8. Visor de conversaciones del negocio (las dos columnas del <dialog>).

        Todo se pide al servidor como fragmento y se inyecta: la lista, el
        filtro por ID y el chat. Así abrir un chat no recarga el perfil ni
        cierra la ventana, que es el motivo de que sea flotante.

        No hay estado ni plantillas aquí: el HTML lo arma Jinja, igual que en la
        página completa. Este bloque solo decide QUÉ pedir y DÓNDE ponerlo. */
  var cargasDeHilo = new WeakMap();
  var borradores = new Map();
  var respuestasPendientes = new Set();

  function traerA(url, destino, opciones) {
    if (!destino) return;
    var contenedor = destino.closest("[data-conv-inicio]");
    var clave = contenedor.dataset.convActiva;
    var anterior = cargasDeHilo.get(destino);
    if (anterior) anterior.abort();
    var solicitud = new AbortController();
    cargasDeHilo.set(destino, solicitud);
    var cambiar = destino.dataset.hilo !== clave;
    if (cambiar) {
      destino.innerHTML = '<p class="vacio" role="status">Cargando conversación…</p>';
      delete destino.dataset.hilo;
    }
    destino.setAttribute("aria-busy", "true");
    fetch(url, { headers: { "X-Fragmento": "1" }, signal: solicitud.signal })
      .then(function (r) {
        if (!r.ok) throw new Error();
        return r.text();
      })
      .then(function (html) {
        if (solicitud.signal.aborted || contenedor.dataset.convActiva !== clave) return;
        if (!cambiar && destino.dataset.hilo === clave) {
          var documento = new DOMParser().parseFromString(html, "text/html");
          var estados = documento.querySelector(".estados-chat");
          var actuales = destino.querySelector(".estados-chat");
          if (estados && actuales && (opciones?.actualizarEstado ||
              (!actuales.contains(document.activeElement) && !actuales.querySelector("[open]")))) {
            actuales.replaceWith(estados);
            if (opciones?.actualizarEstado) estados.querySelector("summary")?.focus();
          }
          return;
        }
        var nuevo = new DOMParser().parseFromString(html, "text/html");
        if (nuevo.querySelector("[data-conversacion]")?.dataset.conversacion !== clave) throw new Error();
        destino.innerHTML = html;
        destino.dataset.hilo = clave;
        var campo = destino.querySelector("[data-conv-responder] textarea");
        if (campo) {
          campo.value = borradores.get(clave) || "";
          campo.form.querySelector("[type=submit]").disabled = respuestasPendientes.has(clave);
        }
        var desplazador = destino.querySelector("[data-mensajes-scroll]");
        if (desplazador) desplazador.scrollTop = desplazador.scrollHeight;
        if (opciones && opciones.enfocar) {
          var encabezado = destino.querySelector(".identidad-chat strong");
          if (encabezado) encabezado.focus({ preventScroll: true });
        }
      })
      .catch(function () {
        if (solicitud.signal.aborted || contenedor.dataset.convActiva !== clave || !cambiar) return;
        destino.innerHTML = '<div class="vacio" role="alert">No se pudo cargar la conversación. <button type="button" data-reintenta-hilo>Reintentar</button></div>';
        destino.querySelector("button").addEventListener("click", function () {
          traerA(url, destino, opciones);
        });
      })
      .finally(function () {
        if (cargasDeHilo.get(destino) === solicitud) destino.removeAttribute("aria-busy");
      });
  }

  document.addEventListener("input", function (e) {
    var campo = e.target.closest("[data-conv-responder] textarea");
    if (campo) borradores.set(campo.closest("[data-conv-detalle]").dataset.hilo, campo.value);
  });

  function terminarCargaLista(contenedor, panel) {
    delete panel.dataset.enVuelo;
    panel.removeAttribute("aria-busy");
    if (panel.dataset.consultaPendiente !== undefined) {
      var consulta = panel.dataset.consultaPendiente;
      delete panel.dataset.consultaPendiente;
      delete panel.dataset.listaPendiente;
      delete panel.dataset.masPendiente;
      actualizarListaConversaciones(contenedor, consulta);
    } else if (panel.dataset.masPendiente === "1") {
      delete panel.dataset.masPendiente;
      var boton = panel.querySelector("[data-conv-mas]");
      if (boton) boton.click();
      else if (panel.dataset.listaPendiente === "1") {
        delete panel.dataset.listaPendiente;
        actualizarListaConversaciones(contenedor);
      }
    } else if (panel.dataset.listaPendiente === "1") {
      delete panel.dataset.listaPendiente;
      actualizarListaConversaciones(contenedor);
    }
  }

  function actualizarListaConversaciones(contenedor, consulta) {
    if (!contenedor) return;
    if (contenedor.tagName === "DIALOG" && !contenedor.open) return;
    var panel = contenedor.querySelector("[data-conv-panel]");
    var base = contenedor.getAttribute("data-conv-inicio");
    if (!panel || !base) return;
    var filtrar = typeof consulta === "string";

    if (panel.dataset.enVuelo === "1") {
      // Compartir el bloqueo con «Cargar más»: ninguna respuesta puede borrar
      // una tanda que acaba de incorporarse. Conservar también filtros nuevos.
      panel.dataset.listaPendiente = "1";
      if (filtrar) panel.dataset.consultaPendiente = consulta;
      return;
    }

    var campo = panel.querySelector("[data-conv-buscar] input[name=q]");
    if (!filtrar) consulta = panel.dataset.consulta || "";
    panel.dataset.enVuelo = "1";
    panel.setAttribute("aria-busy", "true");
    var listaAnterior = panel.querySelector("[data-conv-lista-scroll]");
    var items = panel.querySelectorAll("[data-conv-hasta]");
    var url = base + "?q=" + encodeURIComponent(consulta);
    if (!filtrar && items.length) {
      url += "&hasta=" + encodeURIComponent(items[items.length - 1].getAttribute("data-conv-hasta"));
    }

    fetch(url, { headers: { "X-Fragmento": "1" } })
      .then(function (r) { return r.ok ? r.text() : Promise.reject(); })
      .then(function (html) {
        // Tomar la posición al recibir la respuesta: se puede seguir leyendo
        // o abrir otro chat mientras la petición viaja.
        var desplazado = listaAnterior ? listaAnterior.scrollTop : 0;
        var anclas = [];
        if (!filtrar && listaAnterior && desplazado > 0) {
          var borde = listaAnterior.getBoundingClientRect().top;
          listaAnterior.querySelectorAll("[data-conv-clave]").forEach(function (item) {
            var rect = item.getBoundingClientRect();
            if (rect.bottom > borde && rect.top < borde + listaAnterior.clientHeight) {
              anclas.push({ clave: item.getAttribute("data-conv-clave"), y: rect.top - borde });
            }
          });
        }
        var borrador = campo ? campo.value : consulta;
        var retomarCampo = campo && document.activeElement === campo;
        var rango = retomarCampo ? [campo.selectionStart, campo.selectionEnd] : null;
        panel.innerHTML = html;
        panel.dataset.consulta = consulta;
        var campoNuevo = panel.querySelector("[data-conv-buscar] input[name=q]");
        if (!filtrar && campoNuevo) campoNuevo.value = borrador;
        if (retomarCampo && campoNuevo && !campoNuevo.closest("[inert]")) {
          campoNuevo.focus({ preventScroll: true });
          if (rango[0] !== null) campoNuevo.setSelectionRange(rango[0], rango[1]);
        }
        var listaNueva = panel.querySelector("[data-conv-lista-scroll]");
        if (listaNueva) {
          listaNueva.scrollTop = filtrar ? 0 : desplazado;
          anclas.some(function (ancla) {
            var item = listaNueva.querySelector('[data-conv-clave="' + CSS.escape(ancla.clave) + '"]');
            if (!item) return false;
            listaNueva.scrollTop += item.getBoundingClientRect().top -
              listaNueva.getBoundingClientRect().top - ancla.y;
            return true;
          });
        }

        var activa = contenedor.dataset.convActiva || "";
        panel.querySelectorAll("[data-conv]").forEach(function (item) {
          var seleccionado = item.dataset.convClave === activa;
          item.classList.toggle("activo", seleccionado);
          item.setAttribute("aria-pressed", String(seleccionado));
        });
        // Que un filtro no incluya el chat abierto no significa que fue borrado.
        // Solo la acción explícita de eliminar limpia el detalle.
      })
      .catch(function () {
        // Una caída transitoria no debe borrar lo que se estaba leyendo.
        if (!listaAnterior) {
          panel.innerHTML = '<p class="mensaje error">No se pudo cargar. <button type="button" class="mini" data-reintenta-conversaciones>Reintentar</button></p>';
        }
      })
      .then(function () { terminarCargaLista(contenedor, panel); });
  }

  function actualizarListasConversaciones() {
    // Solo se consultan ventanas abiertas. Esto conserva la carga diferida y
    // hace que un chat nuevo aparezca (o suba al primer lugar) en tiempo real.
    document.querySelectorAll("[data-conv-inicio]").forEach(function (contenedor) {
      if (contenedor.tagName !== "DIALOG" || contenedor.open) {
        actualizarListaConversaciones(contenedor);
      }
    });
  }

  function refrescarHilosActivos() {
    document.querySelectorAll("[data-conv-inicio]").forEach(function (contenedor) {
      var activa = contenedor.dataset.convActiva || "";
      if (!activa) return;
      var item = contenedor.querySelector('[data-conv-clave="' + CSS.escape(activa) + '"]');
      var partes = activa.split(":");
      var url = item ? item.getAttribute("data-conv") :
        "/conversaciones/" + encodeURIComponent(partes.shift()) + "/" +
        encodeURIComponent(partes.join(":")) + "?fragmento=1";
      traerA(url, contenedor.querySelector("[data-conv-detalle]"));
    });
  }

  // La lista se carga al abrir la ventana, no al cargar la página: si el
  // administrador nunca la abre, no se consulta la base. Se vuelve a pedir en
  // cada apertura para recuperar cualquier cambio ocurrido mientras estaba
  // cerrada.
  document.querySelectorAll("[data-conv-inicio]").forEach(function (dialogo) {
    if (dialogo.tagName !== "DIALOG") {
      actualizarListaConversaciones(dialogo, new URL(location.href).searchParams.get("q") || "");
      return;
    }
    var observador = function () {
      if (!dialogo.open) return;
      actualizarListaConversaciones(dialogo);
    };
    // `showModal()` no dispara ningún evento propio, así que se observa el
    // atributo `open`, que es lo que sí cambia.
    new MutationObserver(observador).observe(dialogo, { attributes: true, attributeFilter: ["open"] });
  });

  function seleccionarConversacion(contenedor, clave, url, enfocar) {
    var detalle = contenedor.querySelector("[data-conv-detalle]");
    contenedor.dataset.convActiva = clave;
    contenedor.classList.toggle("chat-abierto", Boolean(clave));
    contenedor.querySelectorAll("[data-conv]").forEach(function (item) {
      var activa = item.dataset.convClave === clave;
      item.classList.toggle("activo", activa);
      item.setAttribute("aria-pressed", String(activa));
    });
    if (clave) {
      traerA(url, detalle, { enfocar: enfocar });
      return;
    }
    var solicitud = cargasDeHilo.get(detalle);
    if (solicitud) solicitud.abort();
    delete detalle.dataset.hilo;
    detalle.removeAttribute("aria-busy");
    detalle.innerHTML = '<p class="vacio">Selecciona una conversación</p>';
    if (enfocar) contenedor.querySelector(".conv-lista input")?.focus({ preventScroll: true });
  }

  function navegarConversacion(contenedor, clave, remplazar) {
    var url = new URL(location.href);
    if (clave) url.searchParams.set("chat", clave);
    else url.searchParams.delete("chat");
    if (url.href !== location.href) history[remplazar ? "replaceState" : "pushState"](null, "", url);
    abrirChatDeURL(contenedor, true);
  }

  function abrirChatDeURL(contenedor, enfocar) {
    var clave = new URL(location.href).searchParams.get("chat") || "";
    var separador = clave.indexOf(":");
    var canal = clave.slice(0, separador);
    var id = clave.slice(separador + 1);
    var url = (canal === "whatsapp" || canal === "telegram") && id
      ? "/conversaciones/" + canal + "/" + encodeURIComponent(id) + "?fragmento=1"
      : "";
    seleccionarConversacion(contenedor, url ? clave : "", url, enfocar);
  }

  var paginaConversaciones = document.querySelector(".conversaciones-pagina");
  if (paginaConversaciones) {
    abrirChatDeURL(paginaConversaciones, false);
    window.addEventListener("popstate", function () {
      var parametros = new URL(location.href).searchParams;
      var clave = parametros.get("chat") || "";
      var consulta = parametros.get("q") || "";
      var panel = paginaConversaciones.querySelector("[data-conv-panel]");
      if (consulta !== (panel.dataset.consulta || "") || panel.dataset.enVuelo === "1") {
        actualizarListaConversaciones(paginaConversaciones, consulta);
      }
      if (clave !== paginaConversaciones.dataset.convActiva) abrirChatDeURL(paginaConversaciones, true);
    });
  }

  document.addEventListener("click", function (e) {
    var item = e.target.closest("[data-conv]");
    if (item) {
      var contenedor = item.closest("[data-conv-inicio]");
      navegarConversacion(contenedor, item.dataset.convClave, false);
    }
    var volver = e.target.closest("[data-conv-volver]");
    if (volver) navegarConversacion(volver.closest("[data-conv-inicio]"), "", false);
  });

  document.addEventListener("click", function (e) {
    var boton = e.target.closest && e.target.closest("[data-mensajes-nuevos]");
    if (!boton) return;
    var desplazador = boton.closest("[data-mensajes-scroll]");
    desplazador.scrollTop = desplazador.scrollHeight;
    ocultarAvisoNuevos(desplazador);
  });

  document.addEventListener("scroll", function (e) {
    var desplazador = e.target.closest && e.target.closest("[data-mensajes-scroll]");
    if (!desplazador) return;
    if (desplazador.scrollHeight - desplazador.scrollTop - desplazador.clientHeight < 80) {
      ocultarAvisoNuevos(desplazador);
    }
  }, true);

  // El historial antiguo se antepone sin perder el mensaje que estaba arriba.
  document.addEventListener("click", function (e) {
    var boton = e.target.closest && e.target.closest("[data-mensajes-anteriores]");
    if (!boton || boton.dataset.enVuelo === "1") return;
    boton.dataset.enVuelo = "1";
    var chat = boton.closest(".chat");
    var desplazador = chat && chat.closest("[data-mensajes-scroll]");
    var alturaAnterior = desplazador ? desplazador.scrollHeight : 0;
    fetch(boton.getAttribute("data-mensajes-anteriores"), { headers: { "X-Fragmento": "1" } })
      .then(function (r) { return r.ok ? r.text() : Promise.reject(); })
      .then(function (html) {
        var temporal = document.createElement("div");
        temporal.innerHTML = html;
        var chatNuevo = temporal.querySelector(".chat");
        if (!chatNuevo) throw new Error();
        var siguienteBoton = chatNuevo.querySelector("[data-mensajes-anteriores]");
        if (siguienteBoton) siguienteBoton.remove();
        boton.remove();
        var fragmento = document.createDocumentFragment();
        Array.from(chatNuevo.childNodes).forEach(function (nodo) {
          fragmento.appendChild(nodo);
        });
        chat.insertBefore(fragmento, chat.firstChild);
        if (siguienteBoton) chat.insertBefore(siguienteBoton, chat.firstChild);
        ordenarMensajesChat(chat);
        if (desplazador) desplazador.scrollTop += desplazador.scrollHeight - alturaAnterior;
      })
      .catch(function () { boton.textContent = "No se pudo cargar. Reintentar"; })
      .then(function () { delete boton.dataset.enVuelo; });
  });

  document.addEventListener("submit", function (e) {
    var form = e.target.closest && e.target.closest("[data-conv-buscar]");
    if (!form) return;
    e.preventDefault();
    var q = (form.querySelector("input[name=q]") || {}).value || "";
    var url = new URL(location.href);
    if (q) url.searchParams.set("q", q);
    else url.searchParams.delete("q");
    history.replaceState(history.state, "", url);
    actualizarListaConversaciones(form.closest("[data-conv-inicio]"), q);
  });

  document.addEventListener("click", function (e) {
    var boton = e.target.closest && e.target.closest("[data-conv-mas]");
    if (!boton || boton.dataset.enVuelo === "1") return;
    var contenedor = boton.closest("[data-conv-inicio]");
    var lista = boton.closest("[data-conv-lista-scroll]");
    if (!contenedor || !lista) return;
    var panel = contenedor.querySelector("[data-conv-panel]");
    if (panel.dataset.enVuelo === "1") {
      panel.dataset.masPendiente = "1";
      return;
    }
    panel.dataset.enVuelo = "1";
    panel.setAttribute("aria-busy", "true");
    boton.dataset.enVuelo = "1";
    boton.textContent = "Cargando…";
    var url = contenedor.getAttribute("data-conv-inicio") +
      "?cursor=" + encodeURIComponent(boton.getAttribute("data-conv-mas"));
    if (panel.dataset.consulta) url += "&q=" + encodeURIComponent(panel.dataset.consulta);
    fetch(url, { headers: { "X-Fragmento": "1" } })
      .then(function (r) { return r.ok ? r.text() : Promise.reject(); })
      .then(function (html) {
        var temporal = document.createElement("div");
        temporal.innerHTML = "<ul>" + html + "</ul>";
        var filaBoton = boton.closest("li");
        Array.from(temporal.querySelector("ul").children).forEach(function (fila) {
          lista.insertBefore(fila, filaBoton);
        });
        filaBoton.remove();
      })
      .catch(function () {
        boton.textContent = "No se pudo cargar. Reintentar";
        delete boton.dataset.enVuelo;
      })
      .then(function () { terminarCargaLista(contenedor, panel); });
  });

  document.addEventListener("click", function (e) {
    var boton = e.target.closest && e.target.closest("[data-reintenta-conversaciones]");
    if (boton) actualizarListaConversaciones(boton.closest("[data-conv-inicio]"),
      new URL(location.href).searchParams.get("q") || "");
  });

  // Bloquear y eliminar desde el hilo no recarga la página. Tras un bloqueo se
  // vuelve a pedir el hilo; tras borrar se limpian las dos columnas juntas.
  document.addEventListener("submit", function (e) {
    var form = e.target.closest && e.target.closest("[data-conv-accion]");
    if (!form) return;
    e.preventDefault();
    var contenedor = form.closest("[data-conv-inicio]");
    if (!contenedor || form.dataset.enVuelo === "1") return;
    var clave = contenedor.dataset.convActiva;
    form.dataset.enVuelo = "1";
    fetch(form.action, {
      method: "POST",
      body: new FormData(form),
      headers: { "X-Fragmento": "1" }
    })
      .then(function (r) { return r.json().then(function (j) { return { ok: r.ok, json: j }; }); })
      .then(function (resultado) {
        if (!resultado.ok && !resultado.json.eliminada) throw new Error(resultado.json.error || "No se pudo guardar");
        if (form.getAttribute("data-conv-accion") === "eliminar") {
          borradores.delete(clave);
          if (contenedor.dataset.convActiva === clave) navegarConversacion(contenedor, "", true);
          actualizarListaConversaciones(contenedor);
          return;
        }
        var activa = contenedor.dataset.convActiva;
        var item = activa && contenedor.querySelector('[data-conv-clave="' + CSS.escape(activa) + '"]');
        if (item && activa === clave) {
          traerA(item.getAttribute("data-conv"), contenedor.querySelector("[data-conv-detalle]"), { actualizarEstado: true });
        }
      })
      .catch(function () {
        form.insertAdjacentHTML("beforebegin", '<p class="mensaje error">No se pudo guardar. Inténtalo otra vez.</p>');
      })
      .then(function () { delete form.dataset.enVuelo; });
  });

  // Responder desde el panel conserva el borrador si WasenderAPI falla. En
  // éxito, la cola normal añade la burbuja sin repintar ni perder el scroll.
  document.addEventListener("submit", function (e) {
    var form = e.target.closest && e.target.closest("[data-conv-responder]");
    if (!form) return;
    e.preventDefault();
    var contenedor = form.closest("[data-conv-inicio]");
    var clave = contenedor.dataset.convActiva;
    if (respuestasPendientes.has(clave) || form.closest("[data-conv-detalle]").dataset.hilo !== clave) return;
    respuestasPendientes.add(clave);
    var campo = form.querySelector("textarea");
    var texto = campo.value;
    var boton = form.querySelector("[type=submit]");
    form.dataset.enVuelo = "1";
    boton.disabled = true;
    form.querySelectorAll(".mensaje.error").forEach(function (n) { n.remove(); });

    fetch(form.action, {
      method: "POST",
      body: new FormData(form),
      headers: { "X-Fragmento": "1" }
    })
      .then(function (r) { return r.json().then(function (j) { return { ok: r.ok, json: j }; }); })
      .then(function (resultado) {
        if (!resultado.ok) throw new Error(resultado.json.error || "No se pudo enviar");
        if (borradores.get(clave) === texto) borradores.delete(clave);
        var activo = contenedor.querySelector("[data-conv-responder] textarea");
        if (contenedor.dataset.convActiva === clave && activo && activo.value === texto) activo.value = "";
        var hilo = form.closest("[data-estructura-chat]");
        var chat = hilo && hilo.querySelector("[data-cola]");
        if (chat) {
          chat.dataset.forzarAbajo = "1";
          estirarChat(chat);
        }
        actualizarListasConversaciones();
      })
      .catch(function (error) {
        var aviso = document.createElement("p");
        aviso.className = "mensaje error";
        aviso.setAttribute("role", "alert");
        aviso.textContent = error.message || "No se pudo enviar";
        var formularioActual = contenedor.dataset.convActiva === clave &&
          contenedor.querySelector("[data-conv-responder]");
        if (formularioActual) formularioActual.prepend(aviso);
        else mostrarAviso(aviso.textContent, true);
      })
      .finally(function () {
        delete form.dataset.enVuelo;
        respuestasPendientes.delete(clave);
        boton.disabled = false;
        if (contenedor.dataset.convActiva === clave) {
          var activo = contenedor.querySelector("[data-conv-responder] [type=submit]");
          if (activo) activo.disabled = false;
        }
      });
  });

  // Configuración del proyecto: no viaja en cada página; se carga al abrir y
  // vuelve a pedir solo su fragmento después de guardar o buscar.
  function cargarConfiguracion(dialogo, url) {
    var destino = dialogo && dialogo.querySelector("[data-carga-destino]");
    if (!destino || dialogo.dataset.enVuelo === "1") return;
    dialogo.dataset.enVuelo = "1";
    destino.setAttribute("aria-busy", "true");
    fetch(url || dialogo.getAttribute("data-carga-dialogo"), { headers: { "X-Fragmento": "1" } })
      .then(function (r) { return r.ok ? r.text() : Promise.reject(); })
      .then(function (html) { destino.innerHTML = html; })
      .catch(function () { destino.innerHTML = '<p class="mensaje error">No se pudo cargar. <button type="button" class="mini" data-reintenta-configuracion>Reintentar</button></p>'; })
      .then(function () {
        destino.removeAttribute("aria-busy");
        delete dialogo.dataset.enVuelo;
      });
  }

  document.querySelectorAll("[data-carga-dialogo]").forEach(function (dialogo) {
    new MutationObserver(function () {
      if (dialogo.open) cargarConfiguracion(dialogo);
    }).observe(dialogo, { attributes: true, attributeFilter: ["open"] });
  });

  document.addEventListener("click", function (e) {
    var boton = e.target.closest && e.target.closest("[data-reintenta-configuracion]");
    if (boton) cargarConfiguracion(boton.closest("[data-carga-dialogo]"));
  });

  document.addEventListener("submit", function (e) {
    var form = e.target.closest && e.target.closest("[data-config-proyecto-form], [data-config-proyecto-buscar]");
    if (!form) return;
    e.preventDefault();
    var dialogo = form.closest("[data-carga-dialogo]");
    if (!dialogo) return;
    if (form.hasAttribute("data-config-proyecto-buscar")) {
      var q = (form.querySelector("[name=q]") || {}).value || "";
      cargarConfiguracion(dialogo, form.action + (q ? "?q=" + encodeURIComponent(q) : ""));
      return;
    }
    fetch(form.action, {
      method: "POST", body: new FormData(form), headers: { "X-Fragmento": "1" }
    }).then(function (r) {
      return r.json().then(function (j) {
        if (!r.ok) throw new Error(j.error || "No se pudo guardar");
        var q = (dialogo.querySelector("[data-config-proyecto-buscar] [name=q]") || {}).value || "";
        var base = dialogo.getAttribute("data-carga-dialogo");
        cargarConfiguracion(dialogo, base + (q ? "?q=" + encodeURIComponent(q) : ""));
        refrescarHilosActivos();
      });
    }).catch(function (error) {
      form.insertAdjacentHTML("beforebegin", '<p class="mensaje error">' + error.message + '</p>');
    });
  });

  /* 10. Registros: la tabla empieza con diez filas. Un observador pide la
     siguiente tanda solo cuando su testigo se acerca a la pantalla. */
  function observarSiguienteRegistro(testigo) {
    if (!testigo || testigo.dataset.observado === "1") return;
    testigo.dataset.observado = "1";
    var observador = new IntersectionObserver(function (entradas) {
      if (entradas.some(function (entrada) { return entrada.isIntersecting; })) {
        observador.disconnect();
        cargarSiguienteRegistro(testigo);
      }
    }, { rootMargin: "300px 0px" });
    testigo._observadorRegistros = observador;
    observador.observe(testigo);
  }

  function cargarSiguienteRegistro(testigo) {
    if (!testigo || testigo.dataset.enVuelo === "1") return;
    testigo.dataset.enVuelo = "1";
    var estado = testigo.querySelector("[data-registros-estado]");
    var reintentar = testigo.querySelector("[data-registros-reintentar]");
    if (estado) estado.textContent = "Cargando más…";
    if (reintentar) reintentar.hidden = true;
    fetch(testigo.getAttribute("data-registros-siguiente"), { headers: { "X-Fragmento": "1" } })
      .then(function (respuesta) { return respuesta.ok ? respuesta.text() : Promise.reject(); })
      .then(function (html) {
        testigo.insertAdjacentHTML("beforebegin", html);
        var tabla = testigo.parentElement;
        testigo.remove();
        observarSiguienteRegistro(tabla && tabla.querySelector("[data-registros-siguiente]"));
      })
      .catch(function () {
        delete testigo.dataset.enVuelo;
        if (estado) estado.textContent = "No se pudo cargar la siguiente tanda.";
        if (reintentar) reintentar.hidden = false;
      });
  }

  document.querySelectorAll("[data-registros-siguiente]").forEach(observarSiguienteRegistro);

  document.addEventListener("click", function (e) {
    var boton = e.target.closest && e.target.closest("[data-registros-reintentar]");
    if (!boton) return;
    var testigo = boton.closest("[data-registros-siguiente]");
    if (testigo && testigo._observadorRegistros) testigo._observadorRegistros.disconnect();
    cargarSiguienteRegistro(testigo);
  });
  document.addEventListener("submit", function (evento) {
    var form = evento.target.closest("[data-confirmar]");
    if (!form) return;
    evento.preventDefault();
    var confirmar = document.getElementById("confirmar-operacion");
    confirmar.querySelector("h2").textContent = form.dataset.confirmar;
    var impacto = confirmar.querySelector("[data-impacto]");
    impacto.textContent = form.dataset.impacto || "";
    impacto.hidden = !impacto.textContent;
    var aplicar = confirmar.querySelector("[data-aceptar]");
    aplicar.textContent = evento.submitter.textContent.trim();
    aplicar.disabled = false;
    aplicar.onclick = function () {
      aplicar.disabled = true;
      HTMLFormElement.prototype.submit.call(form);
    };
    abrirDialogo(confirmar, evento.submitter);
  });

  var registrarEnvio = document.querySelector("[data-envio]");
  if (registrarEnvio) {
    var confirmacion = document.getElementById("confirmar-envio");
    var accionEnvio = confirmacion.querySelector("[data-confirmar-envio]");
    var errorEnvio = confirmacion.querySelector("[data-error-envio]");
    var detalleEnvio = confirmacion.querySelector("[data-detalle-envio]");
    var salidaDestinos = registrarEnvio.querySelector("[data-resumen-destinos]");
    var fechaEnvio = registrarEnvio.elements.empieza_en;
    var consultaDestinos;
    var esperaDestinos;
    var enviando = false;

    function mostrarFecha() {
      var programado = registrarEnvio.elements.momento.value === "programar";
      registrarEnvio.querySelector("[data-fecha-envio]").hidden = !programado;
      fechaEnvio.disabled = !programado;
      fechaEnvio.required = programado;
      accionEnvio.textContent = programado ? "Programar envío" : "Enviar ahora";
    }

    function contarDestinos() {
      consultaDestinos?.abort();
      var solicitud = new AbortController();
      consultaDestinos = solicitud;
      var datos = new FormData();
      datos.set("destinos", registrarEnvio.elements.destinos.value);
      datos.set("csrf", registrarEnvio.elements.csrf.value);
      return fetch("/enviar/destinatarios", { method: "POST", body: datos, signal: solicitud.signal })
        .then(function (respuesta) {
          if (!respuesta.ok || respuesta.redirected) throw new Error();
          return respuesta.json();
        });
    }

    function textoDestinos(datos) {
      function cantidad(n, nombre) {
        return n + " " + nombre + (n === 1 ? "" : "s");
      }
      return [cantidad(datos.validos, "válido"), cantidad(datos.repetidos, "repetido"),
              cantidad(datos.rechazados, "inválido")].join(" · ");
    }

    mostrarFecha();
    registrarEnvio.elements.momento.addEventListener("change", mostrarFecha);
    registrarEnvio.elements.destinos.addEventListener("input", function () {
      clearTimeout(esperaDestinos);
      consultaDestinos?.abort();
      salidaDestinos.textContent = "";
      if (!registrarEnvio.elements.destinos.value.trim()) return;
      esperaDestinos = setTimeout(function () {
        contarDestinos().then(function (datos) {
          salidaDestinos.textContent = textoDestinos(datos);
        }).catch(function (error) {
          if (error.name !== "AbortError") salidaDestinos.textContent = "Validación no disponible";
        });
      }, 350);
    });

    registrarEnvio.addEventListener("submit", function (evento) {
      evento.preventDefault();
      if (enviando) return;
      clearTimeout(esperaDestinos);
      detalleEnvio.replaceChildren();
      accionEnvio.disabled = true;
      errorEnvio.hidden = true;
      abrirDialogo(confirmacion, evento.submitter);
      detalleEnvio.textContent = "Validando destinatarios…";
      contarDestinos().then(function (datos) {
        if (!confirmacion.open) return;
        detalleEnvio.replaceChildren();
        [
          ["Mensaje", registrarEnvio.elements.referencia_id.selectedOptions[0].textContent.trim()],
          ["Canal", registrarEnvio.elements.canal.selectedOptions[0].textContent.trim()],
          ["Destinatarios", textoDestinos(datos)],
          ["Inicio", fechaEnvio.disabled ? "Ahora" : fechaEnvio.value.replace("T", " · ")]
        ].forEach(function (par) {
          var fila = document.createElement("div");
          fila.className = "dato";
          var etiqueta = document.createElement("dt");
          etiqueta.textContent = par[0];
          var valor = document.createElement("dd");
          valor.textContent = par[1];
          fila.append(etiqueta, valor);
          detalleEnvio.append(fila);
        });
        if (!datos.validos) {
          errorEnvio.hidden = false;
          errorEnvio.textContent = "Añade al menos un número válido.";
        } else accionEnvio.disabled = false;
      }).catch(function (error) {
        if (error.name === "AbortError" || !confirmacion.open) return;
        detalleEnvio.replaceChildren();
        errorEnvio.hidden = false;
        errorEnvio.textContent = "No se pudieron validar los números. Vuelve a intentarlo.";
      });
    });
    confirmacion.addEventListener("close", function () { consultaDestinos?.abort(); });
    accionEnvio.addEventListener("click", function () {
      if (enviando || accionEnvio.disabled) return;
      enviando = true;
      accionEnvio.disabled = true;
      HTMLFormElement.prototype.submit.call(registrarEnvio);
    });
  }

  var filtrosEnvio = document.querySelector("[data-filtros-envios]");
  if (filtrosEnvio) {
    var seccionEnvios = document.querySelector('[data-refrescar="/envios/sesiones"]');
    var urlEnvios = new URL(location.href);
    var filtrosDisponibles = Array.from(filtrosEnvio.querySelectorAll("[data-filtro-envio]"));
    var filtroActual = urlEnvios.searchParams.get("estado") || "todos";
    if (!filtrosDisponibles.some(function (boton) { return boton.dataset.filtroEnvio === filtroActual; })) filtroActual = "todos";

    function filtrarEnvios() {
      filtrosDisponibles.forEach(function (boton) {
        boton.setAttribute("aria-pressed", String(boton.dataset.filtroEnvio === filtroActual));
      });
      var sesiones = Array.from(seccionEnvios.querySelectorAll("[data-sesion-estado]"));
      sesiones.forEach(function (sesion) {
        sesion.hidden = filtroActual !== "todos" && (filtroActual === "errores" ?
          Number(sesion.dataset.errores) === 0 : sesion.dataset.sesionEstado !== filtroActual);
        sesion.classList.toggle("sesion-enfocada", location.hash === "#" + sesion.id);
      });
      var vacio = document.querySelector("[data-envios-sin-resultados]");
      if (vacio) vacio.hidden = !(sesiones.length && sesiones.every(function (sesion) { return sesion.hidden; }));
    }

    filtrosEnvio.addEventListener("click", function (evento) {
      var boton = evento.target.closest("[data-filtro-envio]");
      if (!boton) return;
      filtroActual = boton.dataset.filtroEnvio;
      urlEnvios.searchParams.set("estado", filtroActual);
      history.replaceState(null, "", urlEnvios);
      filtrarEnvios();
    });
    new MutationObserver(filtrarEnvios).observe(seccionEnvios, { childList: true });
    filtrarEnvios();
    var loteAbierto = urlEnvios.searchParams.get("lote");
    if (loteAbierto && /^\d+$/.test(loteAbierto)) {
      var disparador = seccionEnvios.querySelector('[data-abre="destinos-' + loteAbierto + '"]');
      if (disparador) {
        abrirDesde(disparador, disparador);
        var destino = urlEnvios.searchParams.get("fallidos") === "1" ? "?fallidos=1" : "";
        cargarFragmento(disparador, disparador.dataset.carga + destino);
      }
    }
  }

  document.querySelectorAll("[data-busca-catalogo]").forEach(function (barra) {
    var lista = document.querySelector("[data-resultados]");
    var buscador = barra.querySelector("input");
    var selector = barra.querySelector("select");
    var ubicacionCatalogo = new URL(location.href);
    buscador.value = ubicacionCatalogo.searchParams.get("q") || "";
    if (selector && ubicacionCatalogo.searchParams.has("estado")) {
      var estado = ubicacionCatalogo.searchParams.get("estado");
      if (Array.from(selector.options).some(function (opcion) { return opcion.value === estado; })) {
        selector.value = estado;
      }
    }
    var entradas = Array.from(lista.querySelectorAll("[data-catalogo-item]"));
    var vacio = document.querySelector("[data-catalogo-vacio]");
    function normalizar(valor) {
      return valor.normalize("NFD").replace(/\p{M}/gu, "").toLocaleLowerCase("es");
    }
    lista.querySelectorAll(".desplegar-categoria").forEach(function (boton) {
      boton.addEventListener("click", function () {
        var grupo = document.getElementById(boton.getAttribute("aria-controls"));
        grupo.hidden = !grupo.hidden;
        boton.setAttribute("aria-expanded", String(!grupo.hidden));
      });
    });
    function filtrar() {
      var texto = normalizar(buscador.value.trim());
      entradas.forEach(function (entrada) {
        entrada.hidden = (texto && !normalizar(entrada.textContent).includes(texto)) ||
          (selector && selector.value && !entrada.dataset.catalogoItem.split(" ").includes(selector.value));
      });
      if (vacio) vacio.hidden = !entradas.length || entradas.some(function (entrada) { return !entrada.hidden; });
      lista.querySelectorAll(".categoria-fragmentos").forEach(function (grupo) {
        var filas = Array.from(grupo.querySelectorAll("[data-catalogo-item]"));
        grupo.hidden = Boolean(texto && filas.every(function (fila) { return fila.hidden; }));
        var boton = grupo.querySelector(".desplegar-categoria");
        if (texto && !grupo.hidden && boton?.getAttribute("aria-expanded") === "false") boton.click();
      });
    }
    function conservarFiltros() {
      var url = new URL(location.href);
      if (buscador.value.trim()) url.searchParams.set("q", buscador.value.trim());
      else url.searchParams.delete("q");
      if (selector?.value) url.searchParams.set("estado", selector.value);
      else url.searchParams.delete("estado");
      if (url.href !== location.href) history.replaceState(history.state, "", url);
      filtrar();
    }
    barra.addEventListener("input", conservarFiltros);
    barra.addEventListener("submit", function (evento) { evento.preventDefault(); conservarFiltros(); });
    barra.querySelector("[data-limpiar-catalogo]").addEventListener("click", function () {
      buscador.value = "";
      if (selector) selector.value = "";
      conservarFiltros();
      buscador.focus();
    });
    filtrar();
  });


  document.querySelectorAll("[data-mapa-agentes]").forEach(function (mapa) {
    var ventana = mapa.querySelector(".mapa-agentes-desplazamiento");
    var arbol = mapa.querySelector(".mapa-agentes-arbol");
    var controles = mapa.querySelector("[data-mapa-controles]");
    var izquierda = controles.querySelector('[data-mapa-avance="-1"]');
    var derecha = controles.querySelector('[data-mapa-avance="1"]');
    var teniaDesborde = false;

    function actualizarControles() {
      var limite = Math.max(0, ventana.scrollWidth - ventana.clientWidth);
      var desborda = limite > 1;
      if (desborda && !teniaDesborde) ventana.scrollLeft = limite / 2;
      teniaDesborde = desborda;
      controles.hidden = !desborda;
      izquierda.disabled = ventana.scrollLeft <= 1;
      derecha.disabled = ventana.scrollLeft >= limite - 1;
    }

    controles.addEventListener("click", function (e) {
      var boton = e.target.closest("[data-mapa-avance]");
      if (!boton) return;
      ventana.scrollBy({
        left: Number(boton.dataset.mapaAvance) * ventana.clientWidth * 0.8,
        behavior: window.matchMedia("(prefers-reduced-motion: reduce)").matches ? "instant" : "smooth",
      });
    });
    ventana.addEventListener("scroll", actualizarControles, { passive: true });
    if (window.ResizeObserver) {
      var observador = new ResizeObserver(actualizarControles);
      observador.observe(ventana);
      observador.observe(arbol);
    }
    actualizarControles();
  });
})();

document.querySelectorAll("[data-configuracion-modelo]").forEach((panel) => {
  const selector = panel.querySelector("[data-selector-modelo]");
  const resumen = selector.querySelector("summary");
  const busqueda = panel.querySelector("[data-buscar-modelo]");
  const actual = panel.querySelector("[data-modelo-actual]");
  const valor = panel.querySelector("[data-modelo-valor]");
  const esfuerzo = panel.querySelector("[data-esfuerzo-agente]");
  const opciones = Array.from(panel.querySelectorAll("[data-modelo]"));
  const vacio = panel.querySelector("[data-modelos-vacio]");
  const inicial = valor.value;
  const nombreInicial = actual.textContent;
  const nivelesIniciales = Array.from(esfuerzo.options, opcion => opcion.cloneNode(true));
  const deshabilitado = esfuerzo.disabled;
  valor.form.addEventListener("reset", () => {
    valor.value = inicial;
    actual.textContent = nombreInicial;
    opciones.forEach(item => item.setAttribute("aria-pressed", String(item.dataset.modelo === inicial)));
    esfuerzo.replaceChildren(...nivelesIniciales.map(opcion => opcion.cloneNode(true)));
    esfuerzo.disabled = deshabilitado;
  });

  function filtrar() {
    const consulta = busqueda.value.trim().toLowerCase();
    opciones.forEach((opcion) => {
      opcion.hidden = !opcion.textContent.toLowerCase().includes(consulta);
    });
    vacio.hidden = opciones.some((opcion) => !opcion.hidden);
  }

  busqueda.addEventListener("input", filtrar);
  const modal = selector.closest("dialog");
  modal?.addEventListener("pointerdown", (evento) => {
    if (selector.open && !selector.contains(evento.target)) selector.open = false;
  });
  modal?.addEventListener("close", () => { selector.open = false; });
  selector.addEventListener("toggle", () => {
    if (selector.open) {
      busqueda.value = "";
      filtrar();
      selector.querySelector(".selector-modelo-lista").scrollTop = 0;
      busqueda.focus({ preventScroll: true });
    }
  });
  selector.addEventListener("keydown", (evento) => {
    if (evento.key === "Escape" && selector.open) {
      evento.preventDefault();
      evento.stopPropagation();
      selector.open = false;
      resumen.focus();
    }
  });

  opciones.forEach((opcion) => opcion.addEventListener("click", () => {
    const modelo = opcion.dataset.modelo;
    const anterior = esfuerzo.value;
    const niveles = opcion.dataset.esfuerzos.split(",").filter(Boolean);
    valor.value = modelo;
    valor.dispatchEvent(new Event("change", { bubbles: true }));
    actual.textContent = opcion.firstChild.textContent.trim();
    opciones.forEach((item) => item.setAttribute("aria-pressed", String(item === opcion)));

    const nivelesUI = niveles.map((nivel) => new Option(nivel === "none" ? "Sin razonamiento" : nivel, nivel));
    if (modelo === "recomendado") {
      const etiqueta = niveles.length && esfuerzo.dataset.recomendado
        ? "Heredado · " + esfuerzo.dataset.recomendado : "Heredado";
      nivelesUI.unshift(new Option(etiqueta, "heredado"));
    }
    esfuerzo.replaceChildren(...nivelesUI);
    esfuerzo.disabled = niveles.length === 0 || (niveles.length === 1 && niveles[0] === "none");
    if (!esfuerzo.disabled && nivelesUI.some((nivel) => nivel.value === anterior)) esfuerzo.value = anterior;
    selector.open = false;
    resumen.focus();
  }));
});

// El campo de horas solo se envía cuando la pausa tiene vencimiento.
document.querySelectorAll("[data-pausa-indefinida]").forEach((indefinida) => {
  const horas = document.getElementById(indefinida.dataset.pausaIndefinida);
  const sincronizar = () => { horas.disabled = indefinida.checked; };
  indefinida.addEventListener("change", sincronizar);
  sincronizar();
});

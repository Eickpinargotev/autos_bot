(() => {
  const panel = document.querySelector("[data-costos-historico]");
  if (!panel) return;

  const historial = JSON.parse(panel.querySelector("[data-datos]").textContent);
  const botones = [...panel.querySelectorAll("[data-serie]")];
  const periodo = panel.querySelector("[data-periodo]");
  const dia = panel.querySelector("[data-dia]");
  const canvas = panel.querySelector("canvas");
  const contexto = canvas.getContext("2d");
  const resumen = panel.querySelector("[data-resumen]");
  const modelos = panel.querySelector("[data-modelos]");
  const cobertura = panel.querySelector("[data-cobertura]");
  const sinSeries = panel.querySelector("[data-sin-series]");
  const numero = new Intl.NumberFormat("es-CR");
  const moneda = new Intl.NumberFormat("es-CR", {
    style: "currency", currency: "USD", currencyDisplay: "narrowSymbol", maximumFractionDigits: 4,
  });
  const ajustar = { izquierda: 52, derecha: 47, arriba: 26, abajo: 24 };
  let dias = [];
  let seleccionado = historial.at(-1);
  dia.value = seleccionado.fecha;

  function maximo(valores, minimo) {
    const max = Math.max(minimo, ...valores);
    const orden = 10 ** Math.floor(Math.log10(max));
    const paso = [1, 2, 5, 10].find((opcion) => opcion * orden >= max);
    return paso * orden;
  }

  function dibujar() {
    if (!contexto || canvas.hidden) return;

    const { width: ancho, height: alto } = canvas.getBoundingClientRect();
    const escala = window.devicePixelRatio || 1;
    canvas.width = Math.round(ancho * escala);
    canvas.height = Math.round(alto * escala);
    contexto.setTransform(escala, 0, 0, escala, 0, 0);
    const { izquierda, derecha, arriba, abajo } = ajustar;
    const anchoGrafico = ancho - izquierda - derecha;
    const base = alto - abajo;
    if (anchoGrafico <= 0) return;

    const estilos = getComputedStyle(panel);
    const color = (variable) => estilos.getPropertyValue(variable).trim();
    const verMensajes = botones[0].getAttribute("aria-pressed") === "true";
    const verCosto = botones[1].getAttribute("aria-pressed") === "true";
    const hayMensajes = verMensajes && dias.some((dato) => dato.mensajes !== null);
    const maxCosto = maximo(dias.map((dato) => dato.costo), 0.01);
    const maxMensajes = 4 * maximo(dias.map((dato) => (dato.mensajes ?? 0) / 4), 1);
    const pasoX = anchoGrafico / dias.length;
    const x = (indice) => izquierda + pasoX * (indice + 0.5);
    const y = (valor, max) => base - valor / max * (base - arriba);

    contexto.font = "11px system-ui, sans-serif";
    contexto.textBaseline = "middle";
    contexto.textAlign = "right";
    contexto.fillStyle = color("--serie-costo");
    if (verCosto) contexto.fillText("USD", izquierda - 7, 8);
    contexto.fillStyle = color("--serie-mensajes");
    if (verMensajes) contexto.fillText("Mensajes", ancho - 1, 8);

    for (let indice = 0; indice <= 4; indice++) {
      const proporcion = indice / 4;
      const altura = y(proporcion, 1);
      contexto.strokeStyle = color("--borde");
      contexto.beginPath();
      contexto.moveTo(izquierda, altura);
      contexto.lineTo(ancho - derecha, altura);
      contexto.stroke();
      if (verCosto) {
        contexto.fillStyle = color("--serie-costo");
        contexto.textAlign = "right";
        contexto.fillText(moneda.format(maxCosto * proporcion), izquierda - 7, altura, izquierda - 9);
      }
      if (hayMensajes) {
        contexto.fillStyle = color("--serie-mensajes");
        contexto.textAlign = "left";
        contexto.fillText(numero.format(maxMensajes * proporcion), ancho - derecha + 7, altura, derecha - 9);
      }
    }

    if (verCosto) {
      contexto.beginPath();
      dias.forEach((dato, indice) => {
        const altura = y(dato.costo, maxCosto);
        if (indice === 0) contexto.moveTo(x(0), altura);
        else contexto.lineTo(x(indice), altura);
      });
      contexto.strokeStyle = color("--serie-costo");
      contexto.lineWidth = 2;
      contexto.stroke();
      contexto.lineTo(x(dias.length - 1), base);
      contexto.lineTo(x(0), base);
      contexto.fillStyle = color("--serie-costo-fondo");
      contexto.fill();
    }

    if (hayMensajes) {
      contexto.fillStyle = color("--serie-mensajes");
      const anchoBarra = Math.min(18, pasoX * 0.58);
      dias.forEach((dato, indice) => {
        if (dato.mensajes === null) return;
        const altura = y(dato.mensajes, maxMensajes);
        contexto.globalAlpha = dato.mensajes_parciales ? 0.36 : 0.72;
        contexto.fillRect(x(indice) - anchoBarra / 2, altura, anchoBarra, base - altura);
      });
      contexto.globalAlpha = 1;
    }

    contexto.strokeStyle = color("--suave");
    contexto.lineWidth = 1;
    contexto.setLineDash([3, 3]);
    contexto.beginPath();
    const posicion = x(dias.indexOf(seleccionado));
    contexto.moveTo(posicion, arriba);
    contexto.lineTo(posicion, base);
    contexto.stroke();
    contexto.setLineDash([]);

    contexto.textAlign = "center";
    contexto.fillStyle = color("--suave");
    const etiquetas = Math.min(dias.length, Math.max(2, Math.floor(anchoGrafico / 48)));
    for (let etiqueta = 0; etiqueta < etiquetas; etiqueta++) {
      const indice = Math.round(etiqueta * (dias.length - 1) / (etiquetas - 1));
      const [, mes, fecha] = dias[indice].fecha.split("-");
      contexto.fillText(fecha + "/" + mes, x(indice), alto - 7);
    }
  }

  function actualizar() {
    dias = historial.slice(-Number(periodo.value));
    dia.min = dias[0].fecha;
    dia.max = dias.at(-1).fecha;
    seleccionado = dias.find((dato) => dato.fecha === dia.value) ?? dias.at(-1);
    dia.value = seleccionado.fecha;
    const visibles = new Set(botones.filter((boton) => boton.getAttribute("aria-pressed") === "true")
      .map((boton) => boton.dataset.serie));
    sinSeries.hidden = visibles.size > 0;
    canvas.hidden = visibles.size === 0;
    cobertura.hidden = !visibles.has("mensajes") || dias.every((dato) => dato.mensajes !== null && !dato.mensajes_parciales);

    const valores = [];
    if (visibles.has("mensajes")) {
      valores.push(seleccionado.mensajes === null
        ? "Mensajes recibidos sin datos"
        : numero.format(seleccionado.mensajes) + " mensajes recibidos" +
          (seleccionado.mensajes_parciales ? " (cobertura parcial)" : ""));
    }
    if (visibles.has("costo")) valores.push(moneda.format(seleccionado.costo) + " de costo real");
    resumen.textContent = valores.join(" · ");
    modelos.parentElement.hidden = !visibles.has("costo");
    modelos.replaceChildren();
    const filas = seleccionado.modelos.map(({ nombre, llamadas, usd }) =>
      nombre + " · " + numero.format(llamadas) + (llamadas === 1 ? " llamada · " : " llamadas · ") + moneda.format(usd));
    for (const texto of filas.length ? filas : ["Sin llamadas a modelos de texto registradas."]) {
      const fila = document.createElement("li");
      fila.textContent = texto;
      modelos.append(fila);
    }
    dibujar();
  }

  for (const boton of botones) {
    boton.addEventListener("click", () => {
      boton.setAttribute("aria-pressed", boton.getAttribute("aria-pressed") !== "true");
      actualizar();
    });
  }
  periodo.addEventListener("change", actualizar);
  dia.addEventListener("change", actualizar);
  canvas.addEventListener("click", (evento) => {
    const rect = canvas.getBoundingClientRect();
    const proporcion = (evento.clientX - rect.left - ajustar.izquierda) /
      (rect.width - ajustar.izquierda - ajustar.derecha);
    const indice = Math.floor(proporcion * dias.length);
    if (!dias[indice]) return;
    dia.value = dias[indice].fecha;
    actualizar();
  });

  panel.hidden = false;
  actualizar();
  new ResizeObserver(dibujar).observe(canvas);
})();

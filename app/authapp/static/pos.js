/* POS: rejilla de productos, teclado numérico del ticket, modales de
   cliente/serie, cobro con cálculo de cambio y arqueo del cierre.
   No depende de librerías externas. */
(function () {
  "use strict";

  // ------------------------------------------------------------ utilidades

  var eur = new Intl.NumberFormat("es-ES", { style: "currency", currency: "EUR" });

  // '1.234,56' o '1234.56' -> 1234.56 ; algo no numérico -> NaN
  function num(texto) {
    if (typeof texto !== "string") texto = String(texto == null ? "" : texto);
    var t = texto.trim().replace(/\s/g, "");
    if (!t) return NaN;
    if (t.indexOf(",") >= 0) t = t.replace(/\./g, "").replace(",", ".");
    return Number(t);
  }

  // 1234.5 -> '1.234,5' (para el display del teclado)
  function es(dec) {
    var t = String(dec);
    if (t.indexOf(".") >= 0) t = t.replace(".", ",");
    return t;
  }

  function $(sel, ctx) { return (ctx || document).querySelector(sel); }
  function $$(sel, ctx) { return Array.prototype.slice.call((ctx || document).querySelectorAll(sel)); }

  function ocultar(el) { if (el) el.hidden = true; }
  function mostrar(el) { if (el) el.hidden = false; }

  var seccion = document.getElementById("pos-venta");

  // ------------------------------------------------------------- modales

  function abrirModal(id) {
    var overlay = document.getElementById(id);
    if (!overlay) return;
    overlay.hidden = false;
    var foco = overlay.querySelector("input:not([type=hidden]), button, select");
    if (foco) foco.focus();
  }

  function cerrarModal(overlay) {
    if (!overlay) return;
    overlay.hidden = true;
  }

  document.addEventListener("click", function (ev) {
    var cerrar = ev.target.closest ? ev.target.closest("[data-cierra]") : null;
    if (cerrar) {
      cerrarModal(document.getElementById(cerrar.getAttribute("data-cierra")));
      return;
    }
    // Clic fuera del diálogo (sobre el fondo): cierra.
    if (ev.target.classList && ev.target.classList.contains("modal-overlay")) {
      ev.target.hidden = true;
    }
  });

  document.addEventListener("keydown", function (ev) {
    if (ev.key !== "Escape") return;
    var abierto = $$(".modal-overlay").filter(function (o) { return !o.hidden; })[0];
    if (abierto) cerrarModal(abierto);
  });

  // ================================================== rejilla de productos

  var grid = document.getElementById("pos-grid");
  var buscar = document.getElementById("pos-buscar");
  var catalogo = [];          // catálogo completo (orden alfabético)
  var formAnadir = document.getElementById("form-anadir");

  function anadir(productoId, serieId) {
    if (!formAnadir) return;
    formAnadir.producto_id.value = productoId;
    formAnadir.serie_id.value = serieId || "";
    formAnadir.cantidad.value = "1";
    formAnadir.submit();
  }

  function pintarGrid(lista) {
    if (!grid) return;
    grid.innerHTML = "";
    if (!lista.length) {
      var vacio = document.createElement("p");
      vacio.className = "pos-grid-vacio muted";
      vacio.textContent = "Sin resultados.";
      grid.appendChild(vacio);
      return;
    }
    lista.forEach(function (p) {
      var btn = document.createElement("button");
      btn.type = "button";
      btn.className = "pos-prod";
      var stockNum = Number(p.stock);
      if (p.rastreo !== "serie" && stockNum <= 0) btn.classList.add("agotado");

      // Foto del producto (si tiene): arriba, en miniatura.
      if (p.foto) {
        var img = document.createElement("img");
        img.className = "pos-prod-foto";
        img.src = p.foto;
        img.alt = "";
        img.loading = "lazy";
        img.onerror = function () { img.remove(); };   // si falla, no rompe la tarjeta
        btn.appendChild(img);
      }

      var nombre = document.createElement("strong");
      nombre.textContent = p.nombre;
      var detalle = document.createElement("small");
      detalle.textContent = p.rastreo === "serie"
        ? "por nº de serie"
        : (stockNum > 0 ? "stock " + p.stock : "agotado");
      var precio = document.createElement("span");
      precio.className = "pos-prod-precio";
      precio.textContent = Number(p.precio).toLocaleString("es-ES", {
        minimumFractionDigits: 2, maximumFractionDigits: 2
      }) + " €";

      btn.appendChild(nombre);
      btn.appendChild(detalle);
      btn.appendChild(precio);
      btn.addEventListener("click", function () { elegirProducto(p); });
      grid.appendChild(btn);
    });
  }

  function elegirProducto(p) {
    if (p.rastreo === "serie") {
      abrirSerie(p);
      return;
    }
    // Se vende aunque no haya stock: el botón sigue siendo clicable.
    anadir(p.id, "");
  }

  function filtrar() {
    var q = (buscar ? buscar.value : "").trim().toLowerCase();
    if (!q) { pintarGrid(catalogo); return; }
    pintarGrid(catalogo.filter(function (p) {
      return p.nombre.toLowerCase().indexOf(q) >= 0 ||
             (p.codigo || "").indexOf(q) >= 0;
    }));
  }

  function cargarCatalogo() {
    if (!grid || !seccion) return;
    fetch(seccion.dataset.urlProductosApi, { headers: { "Accept": "application/json" } })
      .then(function (r) { return r.json(); })
      .then(function (lista) {
        catalogo = lista;
        pintarGrid(catalogo);
      })
      .catch(function () {
        grid.innerHTML = "";
        var err = document.createElement("p");
        err.className = "pos-grid-vacio muted";
        err.textContent = "No se pudo cargar el catálogo.";
        grid.appendChild(err);
      });
  }

  if (buscar) {
    var filtroTimer = null;
    buscar.addEventListener("input", function () {
      clearTimeout(filtroTimer);
      filtroTimer = setTimeout(filtrar, 120);
    });

    // Enter: código de barras o primer resultado (lector automático).
    buscar.addEventListener("keydown", function (ev) {
      if (ev.key !== "Enter") return;
      ev.preventDefault();
      var q = buscar.value.trim();
      if (!q) return;
      var exacto = null;
      catalogo.forEach(function (p) {
        if (p.codigo && p.codigo === q) exacto = p;
      });
      var visibles = catalogo.filter(function (p) {
        return !q || p.nombre.toLowerCase().indexOf(q.toLowerCase()) >= 0 ||
               (p.codigo || "").indexOf(q) >= 0;
      });
      var elegido = exacto || visibles[0];
      if (elegido) {
        buscar.value = "";
        elegirProducto(elegido);
      }
    });
  }

  // ============================================== selección de línea + teclado

  var teclado = document.getElementById("pos-teclado");
  var estadoTecla = document.getElementById("tecla-estado");
  var pantalla = document.getElementById("tecla-valor");
  var formLinea = document.getElementById("form-linea");

  var modo = "cantidad";   // cantidad | precio | descuento
  var buffer = "";         // lo que se va tecleando

  function lineaActiva() { return $(".pos-linea.activa"); }

  function valorActual() {
    var linea = lineaActiva();
    if (!linea) return null;
    if (modo === "cantidad") return linea.getAttribute("data-cantidad");
    if (modo === "precio") return linea.getAttribute("data-precio");
    return linea.getAttribute("data-descuento");
  }

  function pintarPantalla() {
    if (!pantalla) return;
    var linea = lineaActiva();
    if (!linea) {
      pantalla.textContent = "—";
      if (estadoTecla) estadoTecla.textContent = "Elige una línea del pedido";
      return;
    }
    var nombre = linea.querySelector(".pos-linea-info strong");
    if (estadoTecla) {
      estadoTecla.textContent = (nombre ? nombre.textContent : "Línea") +
        " · " + ({ cantidad: "Cantidad", precio: "Precio", descuento: "Descuento" }[modo]);
    }
    var texto = buffer !== "" ? es(buffer) : es(valorActual() || "0");
    if (modo === "precio") {
      pantalla.textContent = num(texto).toLocaleString("es-ES", {
        minimumFractionDigits: 2, maximumFractionDigits: 2
      }) + " €";
    } else if (modo === "descuento") {
      pantalla.textContent = texto + " %";
    } else {
      pantalla.textContent = texto;
    }
  }

  function seleccionar(linea) {
    $$(".pos-linea").forEach(function (l) { l.classList.remove("activa"); });
    if (linea) linea.classList.add("activa");
    buffer = "";
    pintarPantalla();
  }

  document.addEventListener("click", function (ev) {
    var linea = ev.target.closest ? ev.target.closest(".pos-linea") : null;
    if (!linea) return;
    // El botón ✕ de borrar tiene su propio formulario: no roba la selección.
    if (ev.target.closest("form")) return;
    seleccionar(linea);
  });

  // Modo del teclado (campo que se edita).
  if (teclado) {
    $$(".pos-teclado-modos button", teclado).forEach(function (btn) {
      btn.addEventListener("click", function () {
        $$(".pos-teclado-modos button", teclado).forEach(function (b) {
          b.classList.remove("activo");
        });
        btn.classList.add("activo");
        modo = btn.getAttribute("data-modo");
        buffer = "";
        pintarPantalla();
      });
    });

    // Teclas numéricas.
    $$(".pos-teclado-teclas button", teclado).forEach(function (btn) {
      btn.addEventListener("click", function () {
        var tecla = btn.getAttribute("data-tecla");
        if (tecla === "aplicar") { aplicar(); return; }
        if (!lineaActiva()) {
          if (estadoTecla) estadoTecla.textContent = "Elige una línea del pedido primero";
          return;
        }
        if (tecla === "C") { buffer = ""; pintarPantalla(); return; }
        if (tecla === "borrar") { buffer = buffer.slice(0, -1); pintarPantalla(); return; }
        if (tecla === "," && buffer.indexOf(",") >= 0) return;
        buffer = (buffer === "" && tecla !== ",") ? tecla : buffer + tecla;
        pintarPantalla();
      });
    });
  }

  function aplicar() {
    var linea = lineaActiva();
    if (!linea || !formLinea) return;
    var valor = buffer !== "" ? buffer : String(valorActual() == null ? "" : valorActual());
    if (valor === "" || isNaN(num(valor))) {
      if (estadoTecla) estadoTecla.textContent = "Escribe un valor con las teclas";
      return;
    }
    var numero = num(valor);
    if (modo === "cantidad" && numero <= 0) {
      if (estadoTecla) estadoTecla.textContent = "La cantidad debe ser mayor que cero";
      return;
    }
    if (modo === "precio" && numero < 0) {
      if (estadoTecla) estadoTecla.textContent = "El precio no puede ser negativo";
      return;
    }
    if (modo === "descuento" && (numero < 0 || numero > 100)) {
      if (estadoTecla) estadoTecla.textContent = "El descuento va de 0 a 100 %";
      return;
    }

    var id = linea.getAttribute("data-linea");
    formLinea.action = seccion.dataset.urlLineaEditar.replace("/lineas/0/editar", "/lineas/" + id + "/editar");
    formLinea.campo.value = modo;
    // Solo se envía el campo activo (los demás, disabled, no se envían).
    formLinea.cantidad.disabled = modo !== "cantidad";
    formLinea.precio_unitario.disabled = modo !== "precio";
    formLinea.descuento_pct.disabled = modo !== "descuento";
    if (modo === "cantidad") formLinea.cantidad.value = valor;
    if (modo === "precio") formLinea.precio_unitario.value = valor;
    if (modo === "descuento") formLinea.descuento_pct.value = valor;
    formLinea.submit();
  }

  // ------------------------------------------------- modal nº de serie

  function abrirSerie(p) {
    var titulo = document.getElementById("serie-producto");
    var lista = document.getElementById("serie-lista");
    if (!lista) return;
    if (titulo) titulo.textContent = p.nombre;
    lista.innerHTML = "";
    if (!p.series.length) {
      var li = document.createElement("li");
      li.className = "muted";
      li.textContent = "No hay unidades disponibles de este producto.";
      lista.appendChild(li);
    }
    p.series.forEach(function (s) {
      var li = document.createElement("li");
      var btn = document.createElement("button");
      btn.type = "button";
      btn.className = "lista-serie-opcion";
      // IMEI / número de serie de la unidad, bien visible.
      var strong = document.createElement("strong");
      strong.className = "serie-numero";
      strong.textContent = s.numero;
      btn.appendChild(strong);
      // Todos los atributos de la unidad (color, capacidad, ...).
      if (s.texto && s.texto !== "—") {
        var small = document.createElement("small");
        small.className = "muted";
        small.textContent = s.texto;
        btn.appendChild(small);
      }
      btn.addEventListener("click", function () { anadir(p.id, s.id); });
      li.appendChild(btn);
      lista.appendChild(li);
    });
    abrirModal("modal-serie");
  }

  // ------------------------------------------------- cliente del pedido

  var btnCliente = document.getElementById("btn-cliente");
  if (btnCliente) {
    btnCliente.addEventListener("click", function () { abrirModal("modal-cliente"); });
  }

  // Pestañas del modal de cliente.
  $$(".modal-pestanas .pestana").forEach(function (pestana) {
    pestana.addEventListener("click", function () {
      var modal = pestana.closest(".modal");
      $$(".modal-pestanas .pestana", modal).forEach(function (p) { p.classList.remove("activa"); });
      pestana.classList.add("activa");
      $$(".pestana-contenido", modal).forEach(function (c) {
        c.hidden = c.getAttribute("data-contenido") !== pestana.getAttribute("data-pestana");
      });
    });
  });

  // Filtrado de clientes existentes.
  var campoBuscarCliente = document.getElementById("cliente-buscar");
  if (campoBuscarCliente) {
    campoBuscarCliente.addEventListener("input", function () {
      var q = campoBuscarCliente.value.trim().toLowerCase();
      $$("#cliente-lista li").forEach(function (li) {
        if (li.id === "lista-vacia") return;
        var texto = li.getAttribute("data-texto") || li.textContent.toLowerCase();
        li.hidden = q ? texto.indexOf(q) < 0 : false;
      });
    });
  }

  function elegirCliente(id) {
    var form = document.getElementById("form-cliente");
    if (!form) return;
    form.cliente_id.value = id;
    form.submit();
  }

  $$(".lista-cliente-opcion").forEach(function (btn) {
    btn.addEventListener("click", function () { elegirCliente(btn.getAttribute("data-id")); });
  });

  // Alta rápida sin salir del pedido (JSON).
  var formRapido = document.getElementById("form-cliente-rapido");
  if (formRapido) {
    formRapido.addEventListener("submit", function (ev) {
      ev.preventDefault();
      var error = document.getElementById("cliente-error");
      ocultar(error);
      var datos = new FormData(formRapido);
      if (!seccion) return;
      fetch(seccion.dataset.urlClientesApi, { method: "POST", body: datos })
        .then(function (r) { return r.json().then(function (j) { return { ok: r.ok, j: j }; }); })
        .then(function (res) {
          if (!res.ok) {
            if (error) {
              error.textContent = res.j.error || "Revisa los datos del cliente.";
              mostrar(error);
            }
            return;
          }
          elegirCliente(res.j.id);
        })
        .catch(function () {
          if (error) { error.textContent = "No se pudo crear el cliente."; mostrar(error); }
        });
    });
  }

  // ---------------------------------------------------------- cobro

  var btnValidar = document.getElementById("btn-validar");
  if (btnValidar) {
    btnValidar.addEventListener("click", function () { abrirModal("modal-cobro"); });
  }

  // Tras cobrar: el foco va al botón "Volver a la venta".
  var btnVolver = document.getElementById("btn-volver-venta");
  if (btnVolver) btnVolver.focus();

  var formCobro = document.getElementById("form-cobro");
  if (formCobro) {
    var campoMetodo = document.getElementById("cobro-metodo");
    var campoEntregado = document.getElementById("entregado");
    var contenedorEntregado = document.getElementById("campo-entregado");
    var zonaCambio = document.getElementById("cobro-cambio");
    var valorCambio = document.getElementById("cobro-cambio-valor");
    var errorCobro = document.getElementById("cobro-error");
    var pagosJson = document.getElementById("pagos_json");
    var bloqueSimple = document.getElementById("bloque-pago-simple");
    var bloqueMixto = document.getElementById("bloque-pago-mixto");
    var btnModoMixto = document.getElementById("btn-modo-mixto");
    var btnAddPago = document.getElementById("btn-add-pago");
    var listaMixta = document.getElementById("pagos-mixtos-lista");
    var modoLabel = document.getElementById("modo-pago-label");
    var mixtoSuma = document.getElementById("mixto-suma");
    var mixtoPendiente = document.getElementById("mixto-pendiente");
    var total = seccion ? num(seccion.dataset.total) : 0;
    var modoMixto = false;

    var metodosData = [];
    try {
      var cm = document.getElementById("cobros-metodos");
      if (cm) metodosData = JSON.parse(cm.textContent || "[]");
    } catch (e) { metodosData = []; }

    function esEfectivo() {
      var activo = $(".cobro-metodo.activo");
      return activo && activo.getAttribute("data-efectivo") === "1";
    }

    function pintarCambio() {
      if (!zonaCambio || !valorCambio) return;
      ocultar(errorCobro);
      if (!esEfectivo()) { ocultar(zonaCambio); return; }
      var entregado = num(campoEntregado.value);
      if (isNaN(entregado)) { ocultar(zonaCambio); return; }
      var cambio = entregado - total;
      valorCambio.textContent = eur.format(cambio >= 0 ? cambio : 0);
      if (cambio < 0) {
        valorCambio.textContent = eur.format(-cambio) + " de menos";
        zonaCambio.classList.add("insuficiente");
      } else {
        zonaCambio.classList.remove("insuficiente");
      }
      mostrar(zonaCambio);
    }

    $$(".cobro-metodo").forEach(function (btn) {
      btn.addEventListener("click", function () {
        $$(".cobro-metodo").forEach(function (b) { b.classList.remove("activo"); });
        btn.classList.add("activo");
        if (campoMetodo) campoMetodo.value = btn.getAttribute("data-id");
        if (btn.getAttribute("data-efectivo") === "1") {
          if (contenedorEntregado) mostrar(contenedorEntregado);
          pintarBotonesRapidos();
          if (campoEntregado) campoEntregado.focus();
        } else {
          if (contenedorEntregado) ocultar(contenedorEntregado);
          ocultar(errorCobro);
        }
      });
    });

    function pintarBotonesRapidos() {
      var zona = document.getElementById("cobro-rapido");
      if (!zona || !campoEntregado) return;
      zona.innerHTML = "";
      var opciones = [total, 50, 100, 200]
        .filter(function (v, i, a) { return v >= total && a.indexOf(v) === i; })
        .slice(0, 4);
      opciones.forEach(function (v) {
        var b = document.createElement("button");
        b.type = "button";
        b.className = "chip-boton";
        b.textContent = eur.format(v);
        b.addEventListener("click", function () {
          campoEntregado.value = v.toLocaleString("es-ES", { minimumFractionDigits: 2 });
          pintarCambio();
        });
        zona.appendChild(b);
      });
      var justo = document.createElement("button");
      justo.type = "button";
      justo.className = "chip-boton chip-justo";
      justo.textContent = "Justo " + eur.format(total);
      justo.addEventListener("click", function () {
        campoEntregado.value = total.toLocaleString("es-ES", { minimumFractionDigits: 2 });
        pintarCambio();
      });
      zona.appendChild(justo);
    }

    function esEfectivoMetodo(id) {
      var m = metodosData.find(function (x) { return String(x.id) === String(id); });
      return !!(m && m.es_efectivo);
    }

    function crearFilaMixta(importe, metodoId) {
      var row = document.createElement("div");
      row.className = "pago-mixto-row";
      row.style.cssText = "display:grid;grid-template-columns:1fr 110px 120px auto;gap:.4rem;align-items:end;margin-bottom:.45rem;";
      var sel = document.createElement("select");
      sel.className = "mixto-metodo";
      metodosData.forEach(function (m) {
        var opt = document.createElement("option");
        opt.value = m.id;
        opt.textContent = m.nombre;
        if (String(m.id) === String(metodoId)) opt.selected = true;
        sel.appendChild(opt);
      });
      var inpImporte = document.createElement("input");
      inpImporte.type = "text"; inpImporte.inputMode = "decimal"; inpImporte.placeholder = "Importe";
      inpImporte.className = "mixto-importe"; inpImporte.value = importe || "";
      var inpEnt = document.createElement("input");
      inpEnt.type = "text"; inpEnt.inputMode = "decimal"; inpEnt.placeholder = "Entregado";
      inpEnt.className = "mixto-entregado";
      var btnDel = document.createElement("button");
      btnDel.type = "button"; btnDel.className = "button small button-quiet"; btnDel.textContent = "×";
      btnDel.addEventListener("click", function () { row.remove(); recalcularMixto(); });
      function syncEnt() {
        var esEf = esEfectivoMetodo(sel.value);
        inpEnt.style.visibility = esEf ? "visible" : "hidden";
        if (!esEf) inpEnt.value = "";
        recalcularMixto();
      }
      sel.addEventListener("change", syncEnt);
      inpImporte.addEventListener("input", recalcularMixto);
      inpEnt.addEventListener("input", recalcularMixto);
      row.appendChild(sel); row.appendChild(inpImporte); row.appendChild(inpEnt); row.appendChild(btnDel);
      listaMixta.appendChild(row);
      syncEnt();
    }

    function recalcularMixto() {
      if (!listaMixta) return;
      var suma = 0;
      $$(".pago-mixto-row", listaMixta).forEach(function (r) {
        var v = num($(".mixto-importe", r).value);
        if (!isNaN(v)) suma += v;
      });
      suma = Math.round(suma * 100) / 100;
      var pendiente = Math.round((total - suma) * 100) / 100;
      if (mixtoSuma) mixtoSuma.textContent = eur.format(suma);
      if (mixtoPendiente) {
        mixtoPendiente.textContent = eur.format(pendiente);
        mixtoPendiente.style.color = Math.abs(pendiente) < 0.001 ? "#16a34a" : (pendiente < 0 ? "#dc2626" : "#0f172a");
      }
    }

    function activarModoMixto(activo) {
      modoMixto = !!activo;
      if (pagosJson) pagosJson.value = "";
      if (bloqueSimple) bloqueSimple.hidden = modoMixto;
      if (bloqueMixto) bloqueMixto.hidden = !modoMixto;
      if (btnModoMixto) btnModoMixto.textContent = modoMixto ? "Pago simple" : "Pago mixto";
      if (modoLabel) modoLabel.textContent = modoMixto ? "Pago mixto" : "Pago simple";
      if (modoMixto && listaMixta && listaMixta.children.length === 0) {
        var metodoActivo = $(".cobro-metodo.activo");
        var id1 = metodoActivo ? metodoActivo.getAttribute("data-id") : (metodosData[0] && metodosData[0].id);
        var id2 = (metodosData.find(function (m) { return String(m.id) !== String(id1); }) || {}).id || id1;
        crearFilaMixta(total.toLocaleString("es-ES", { minimumFractionDigits: 2, maximumFractionDigits: 2 }), id1);
        if (String(id2) !== String(id1)) crearFilaMixta("0,00", id2);
        recalcularMixto();
      }
    }

    if (btnModoMixto) btnModoMixto.addEventListener("click", function () { activarModoMixto(!modoMixto); });
    if (btnAddPago) btnAddPago.addEventListener("click", function () {
      var pendiente = 0;
      var suma = 0;
      $$(".pago-mixto-row", listaMixta).forEach(function (r) { var v = num($(".mixto-importe", r).value); if (!isNaN(v)) suma += v; });
      pendiente = Math.max(0, Math.round((total - suma) * 100) / 100);
      var id = metodosData[0] ? metodosData[0].id : "";
      crearFilaMixta(pendiente.toLocaleString("es-ES", { minimumFractionDigits: 2, maximumFractionDigits: 2 }), id);
    });

    if (campoEntregado) {
      campoEntregado.addEventListener("input", pintarCambio);
      pintarBotonesRapidos();
    }

    formCobro.addEventListener("submit", function (ev) {
      ocultar(errorCobro);
      if (modoMixto) {
        var pagos = [];
        var suma = 0;
        var error = null;
        $$(".pago-mixto-row", listaMixta).forEach(function (r) {
          var mid = $(".mixto-metodo", r).value;
          var imp = num($(".mixto-importe", r).value);
          var entRaw = $(".mixto-entregado", r).value;
          var ent = num(entRaw);
          if (isNaN(imp) || imp <= 0) { error = "Cada pago debe tener un importe mayor que 0."; return; }
          suma += imp;
          var pago = { metodo_pago_id: parseInt(mid, 10), importe: imp.toFixed(2) };
          if (esEfectivoMetodo(mid)) {
            if (isNaN(ent) || ent < imp) { error = "El efectivo entregado es insuficiente en uno de los pagos."; return; }
            pago.entregado = ent.toFixed(2);
          }
          pagos.push(pago);
        });
        if (error) { ev.preventDefault(); if (errorCobro) { errorCobro.textContent = error; mostrar(errorCobro); } return; }
        suma = Math.round(suma * 100) / 100;
        if (Math.abs(suma - total) > 0.01) {
          ev.preventDefault();
          if (errorCobro) { errorCobro.textContent = "La suma de pagos (" + eur.format(suma) + ") debe ser igual al total (" + eur.format(total) + ")."; mostrar(errorCobro); }
          return;
        }
        if (pagosJson) pagosJson.value = JSON.stringify(pagos);
        return; // submit normal
      }

      // Simple
      if (pagosJson) pagosJson.value = "";
      if (!campoMetodo || !campoMetodo.value) {
        ev.preventDefault();
        if (errorCobro) { errorCobro.textContent = "Elige un método de pago."; mostrar(errorCobro); }
        return;
      }
      if (esEfectivo()) {
        var entregado = num(campoEntregado.value);
        if (isNaN(entregado) || entregado < total) {
          ev.preventDefault();
          if (errorCobro) {
            errorCobro.textContent = "El importe entregado es menor que el total.";
            mostrar(errorCobro);
          }
          if (campoEntregado) campoEntregado.focus();
        }
      }
    });
  }

  // ------------------------------------------------- arqueo del cierre

  var formArqueo = $("form[data-esperado]");
  if (formArqueo) {
    var esperado = num(formArqueo.getAttribute("data-esperado"));
    var conteo = document.getElementById("conteo_efectivo");
    var vistaContado = document.getElementById("arqueo-contado");
    var vistaDiferencia = document.getElementById("arqueo-diferencia");

    function pintarArqueo() {
      var valor = num(conteo.value);
      if (isNaN(valor)) {
        vistaContado.textContent = "—";
        vistaDiferencia.textContent = "—";
        vistaDiferencia.classList.remove("sobra", "falta");
        return;
      }
      var dif = valor - esperado;
      vistaContado.textContent = eur.format(valor);
      vistaDiferencia.textContent = (dif > 0 ? "+" : "") + eur.format(dif);
      vistaDiferencia.classList.toggle("sobra", dif > 0);
      vistaDiferencia.classList.toggle("falta", dif < 0);
    }

    if (conteo) conteo.addEventListener("input", pintarArqueo);
  }

  // ---------------------------------------------------------- arranque

  cargarCatalogo();
  if (pantalla) pintarPantalla();

  // ----------------------------------------------------------- cobros (historial)

  var btnCobros = document.getElementById("btn-cobros");
  var btnCobrosRef = document.getElementById("btn-cobros-refrescar");
  var cobrosLista = document.getElementById("cobros-lista");
  var cobrosEstado = document.getElementById("cobros-estado");
  var cobrosMetodos = [];
  try {
    var cm = document.getElementById("cobros-metodos");
    if (cm) cobrosMetodos = JSON.parse(cm.textContent || "[]");
  } catch (e) { cobrosMetodos = []; }

  function urlId(base, id) {
    if (!base) return "";
    // plantillas generadas con ticket_id=0: .../ticket/0/...
    return base.replace(/\/0(\/|$)/, "/" + id + "$1");
  }

  function postAjax(url, campos) {
    var fd = new FormData();
    fd.append("csrf_token", seccion ? seccion.dataset.csrf : "");
    fd.append("ajax", "1");
    Object.keys(campos || {}).forEach(function (k) { fd.append(k, campos[k]); });
    return fetch(url, { method: "POST", body: fd, headers: { "Accept": "application/json" } })
      .then(function (r) {
        return r.json().catch(function () { return { ok: false, error: "Respuesta no válida del servidor." }; })
          .then(function (j) { return { okHttp: r.ok, j: j }; });
      });
  }

  function esc(s) {
    return String(s == null ? "" : s)
      .replace(/&/g, "&amp;").replace(/</g, "&lt;")
      .replace(/>/g, "&gt;").replace(/"/g, "&quot;");
  }

  function moneyEs(v) {
    var n = Number(v);
    if (isNaN(n)) return v;
    return eur.format(n);
  }

  function renderCobros(lista) {
    if (!cobrosLista) return;
    cobrosLista.innerHTML = "";
    if (!lista || !lista.length) {
      cobrosLista.innerHTML = '<p class="muted" style="padding:0.4rem 0;">No hay cobros registrados.</p>';
      return;
    }
    var puedeAnular = seccion && seccion.dataset.puedeAnular === "1";

    lista.forEach(function (t) {
      var card = document.createElement("div");
      card.className = "cobro-item cobro-" + t.estado;
      card.dataset.id = t.id;

      var estadoChip = t.estado === "anulado"
        ? '<span class="chip chip-off">Anulado</span>'
        : '<span class="chip chip-on">Cobrado</span>';

      var metodoOpts = cobrosMetodos.map(function (m) {
        return '<option value="' + m.id + '"' + (String(m.id) === String(t.metodo_id) ? ' selected' : '') + '>' + esc(m.nombre) + '</option>';
      }).join("");

      var correoDef = t.cliente_correo || "";
      var motivo = t.motivo_anulacion ? '<div class="cobro-motivo muted">Motivo: ' + esc(t.motivo_anulacion) + '</div>' : '';

      var acciones = '';
      if (t.estado === "cobrado") {
        acciones += '<div class="cobro-acciones-bloque">' +
          '<form class="cobro-form cobro-form-metodo" data-action="metodo">' +
            '<label>Método</label>' +
            '<select name="metodo_pago_id">' + metodoOpts + '</select>' +
            '<button type="submit" class="button small">Cambiar</button>' +
          '</form>' +
        '</div>';
      }

      acciones += '<div class="cobro-acciones-bloque cobro-acciones-envio">' +
        '<form class="cobro-form cobro-form-reenviar" data-action="reenviar-ticket">' +
          '<label>Ticket</label>' +
          '<input type="email" name="correo" value="' + esc(correoDef) + '" placeholder="correo@ejemplo.com">' +
          '<button type="submit" class="button small button-quiet">Reenviar</button>' +
          '<a class="button small button-quiet" href="' + esc(urlId(seccion.dataset.urlImprimirTicket, t.id)) + '" target="_blank">Imprimir</a>' +
        '</form>' +
        '<form class="cobro-form cobro-form-reenviar" data-action="reenviar-factura">' +
          '<label>Factura</label>' +
          '<input type="email" name="correo" value="' + esc(correoDef) + '" placeholder="correo@ejemplo.com">' +
          '<button type="submit" class="button small button-quiet">Reenviar</button>' +
          '<a class="button small button-quiet" href="' + esc(urlId(seccion.dataset.urlFacturaPdf, t.id)) + '" target="_blank">Imprimir</a>' +
        '</form>' +
      '</div>';

      if (t.estado === "cobrado" && puedeAnular) {
        acciones += '<div class="cobro-acciones-bloque">' +
          '<button type="button" class="button small button-danger cobro-btn-reembolsar">Reembolsar</button>' +
        '</div>';
      } else if (t.estado === "cobrado" && !puedeAnular) {
        acciones += '<div class="cobro-acciones-bloque"><span class="muted">Tu cajero no tiene permiso para reembolsar.</span></div>';
      }

      card.innerHTML =
        '<div class="cobro-item-head">' +
          '<div><strong>' + esc(t.numero) + '</strong> ' + estadoChip +
            '<div class="muted">' + esc(t.fecha) + ' · Caja #' + esc(t.caja_id) + ' · ' + esc(t.cajero) + '</div>' +
          '</div>' +
          '<div class="cobro-item-total"><strong>' + esc(moneyEs(t.total)) + '</strong>' +
            '<div class="muted cobro-metodo-texto">' + esc(t.metodo || '—') + '</div>' +
          '</div>' +
        '</div>' +
        '<div class="cobro-item-cliente">' + (t.cliente ? ('Cliente: <strong>' + esc(t.cliente) + '</strong>' + (t.cliente_correo ? ' <span class="muted">· ' + esc(t.cliente_correo) + '</span>' : '')) : '<span class="muted">Sin cliente</span>') + '</div>' +
        motivo +
        '<div class="cobro-acciones">' + acciones + '</div>' +
        '<div class="cobro-msg" aria-live="polite"></div>';

      cobrosLista.appendChild(card);
    });
  }

  function cargarCobros() {
    if (!seccion || !cobrosLista) return;
    if (cobrosEstado) cobrosEstado.textContent = "Cargando cobros…";
    fetch(seccion.dataset.urlCobros, { headers: { "Accept": "application/json" } })
      .then(function (r) { return r.json(); })
      .then(function (data) {
        if (!data || !data.ok) {
          if (cobrosEstado) cobrosEstado.textContent = "No se pudieron cargar los cobros.";
          return;
        }
        if (cobrosEstado) cobrosEstado.textContent = data.cobros.length ? (data.cobros.length + " cobro(s), orden cronológico (más recientes primero).") : "Sin cobros.";
        renderCobros(data.cobros);
      })
      .catch(function () {
        if (cobrosEstado) cobrosEstado.textContent = "No se pudieron cargar los cobros.";
      });
  }

  if (btnCobros) {
    btnCobros.addEventListener("click", function () {
      abrirModal("modal-cobros");
      cargarCobros();
    });
  }
  if (btnCobrosRef) {
    btnCobrosRef.addEventListener("click", function () { cargarCobros(); });
  }

  if (cobrosLista) {
    cobrosLista.addEventListener("submit", function (ev) {
      var form = ev.target;
      if (!form.classList || !form.classList.contains("cobro-form")) return;
      ev.preventDefault();
      var card = form.closest(".cobro-item");
      if (!card) return;
      var id = card.dataset.id;
      var msg = card.querySelector(".cobro-msg");
      var accion = form.getAttribute("data-action");
      var url = "";
      var campos = {};
      if (accion === "metodo") {
        url = urlId(seccion.dataset.urlMetodo, id);
        campos.metodo_pago_id = (form.querySelector('select[name="metodo_pago_id"]') || {}).value || "";
      } else if (accion === "reenviar-ticket") {
        url = urlId(seccion.dataset.urlReenviarTicket, id);
        campos.correo = (form.querySelector('input[name="correo"]') || {}).value || "";
      } else if (accion === "reenviar-factura") {
        url = urlId(seccion.dataset.urlReenviarFactura, id);
        campos.correo = (form.querySelector('input[name="correo"]') || {}).value || "";
      } else {
        return;
      }
      if (msg) msg.textContent = "Procesando…";
      postAjax(url, campos).then(function (res) {
        var ok = res.okHttp && res.j && res.j.ok;
        if (msg) {
          msg.textContent = ok ? (accion === "metodo" ? "Método de pago actualizado." : ("Enviado a " + (res.j.enviado || campos.correo) + ".")) : (res.j && res.j.error ? res.j.error : "No se pudo completar la acción.");
          msg.className = "cobro-msg " + (ok ? "cobro-msg-ok" : "cobro-msg-error");
        }
        if (ok && accion === "metodo") {
          var mt = card.querySelector(".cobro-metodo-texto");
          if (mt) mt.textContent = res.j.metodo || mt.textContent;
        }
        if (ok && (accion === "reenviar-ticket" || accion === "reenviar-factura")) {
          var inp = form.querySelector('input[name="correo"]');
          if (inp && res.j.enviado) inp.value = res.j.enviado;
        }
      }).catch(function () {
        if (msg) { msg.textContent = "Error de red."; msg.className = "cobro-msg cobro-msg-error"; }
      });
    });

    cobrosLista.addEventListener("click", function (ev) {
      var btn = ev.target.closest ? ev.target.closest(".cobro-btn-reembolsar") : null;
      if (!btn) return;
      var card = btn.closest(".cobro-item");
      if (!card) return;
      var id = card.dataset.id;
      if (!window.confirm("¿Reembolsar (anular) este ticket? Se devolverá el stock y quedará registrado.")) return;
      var motivo = window.prompt("Motivo del reembolso (opcional):", "") || "";
      var msg = card.querySelector(".cobro-msg");
      if (msg) msg.textContent = "Procesando reembolso…";
      postAjax(urlId(seccion.dataset.urlAnular, id), { motivo: motivo }).then(function (res) {
        var ok = res.okHttp && res.j && res.j.ok;
        if (msg) {
          msg.textContent = ok ? "Ticket reembolsado/anulado." : (res.j && res.j.error ? res.j.error : "No se pudo reembolsar.");
          msg.className = "cobro-msg " + (ok ? "cobro-msg-ok" : "cobro-msg-error");
        }
        if (ok) cargarCobros();
      }).catch(function () {
        if (msg) { msg.textContent = "Error de red."; msg.className = "cobro-msg cobro-msg-error"; }
      });
    });
  }
})();

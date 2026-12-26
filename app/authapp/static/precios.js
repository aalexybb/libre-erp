/* Buscador de reparaciones/precios: modelo -> reparación -> color/calidad -> presupuesto. */
(function () {
  var dataNode = document.getElementById('precios-data');
  var resultados = document.getElementById('precios-resultados');
  var detalle = document.getElementById('precios-detalle');
  if (!dataNode || !resultados || !detalle) return;

  var catalogo = JSON.parse(dataNode.textContent || '[]');
  var modeloSel = null;
  var repSel = null;
  var calidadSel = null;
  var colorSel = null;
  var varianteSel = null;

  var q = document.getElementById('precios-q');
  var modoBtn = document.getElementById('precios-modo');
  var laborInput = document.getElementById('precios-labor-input');

  function euro(n) {
    return Number(n || 0).toLocaleString('es-ES', { minimumFractionDigits: 2, maximumFractionDigits: 2 }) + ' €';
  }
  function normaliza(s) {
    return String(s || '').normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLowerCase();
  }
  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }
  function esReal(nombre) {
    var n = normaliza(nombre || '');
    return n && n.indexOf('sin especificar') === -1 && n.indexOf('estandar') === -1 && n.indexOf('standard') === -1;
  }
  function colorCss(nombre) {
    var n = normaliza(nombre || '');
    var mapa = {
      'negro': '#111827', 'negra': '#111827', 'blanco': '#f8fafc', 'blanca': '#f8fafc',
      'azul oscuro': '#1e3a8a', 'azul': '#2563eb', 'verde': '#16a34a', 'rojo': '#dc2626',
      'rosa': '#ec4899', 'morado': '#7c3aed', 'violeta': '#8b5cf6', 'lila': '#a78bfa',
      'gris': '#6b7280', 'plata': '#cbd5e1', 'plateado': '#cbd5e1', 'dorado': '#d97706',
      'oro': '#d97706', 'amarillo': '#eab308', 'naranja': '#f97316', 'marron': '#92400e',
      'grafito': '#374151'
    };
    if (!esReal(nombre)) return null;
    for (var k in mapa) { if (n.indexOf(k) !== -1) return mapa[k]; }
    return '#94a3b8';
  }
  function swatch(nombre) {
    var c = colorCss(nombre);
    if (!c) return '<span class="color-swatch color-swatch-std" title="' + esc(nombre || 'Sin especificar') + '"></span>';
    var borde = (c === '#f8fafc' || c === '#cbd5e1' || c === '#eab308') ? 'border:1px solid #94a3b8;' : 'border:1px solid rgba(0,0,0,.08);';
    return '<span class="color-swatch" style="background:' + c + ';' + borde + '"></span>';
  }
  function getCalidad(v){ return v.calidad || (v.label || v.color || 'Sin especificar'); }
  function getColor(v){ return v.color && v.calidad ? v.color : (v.calidad ? 'Sin especificar' : (v.color || 'Sin especificar')); }
  function variantesRep(){ return repSel ? (repSel.variantes || []) : []; }
  function varianteActual(){
    var vs = variantesRep();
    if (!vs.length) return null;
    var v = vs.find(function(x){ return getCalidad(x)===calidadSel && getColor(x)===colorSel; });
    if (v) return v;
    v = vs.find(function(x){ return getCalidad(x)===calidadSel; });
    if (v) return v;
    return vs[0];
  }

  function recalcular() {
    varianteSel = varianteActual();
    var v = varianteSel;
    var repuesto = v ? Number(v.precio || 0) : 0;
    var mano = v ? Number(v.mano || 0) : 0;
    if (laborInput.value !== '' && laborInput.dataset.touched === '1') mano = Math.max(0, Number(laborInput.value) || 0);
    else laborInput.value = mano.toFixed(2);
    var total = Math.round((repuesto + mano) * 100) / 100;
    document.getElementById('precios-repuesto').textContent = euro(repuesto);
    document.getElementById('precios-mano').textContent = euro(mano);
    document.getElementById('precios-total').textContent = euro(total);
    document.getElementById('precios-total-hidden').value = total.toFixed(2);
    var desc = (modeloSel ? (modeloSel.marca + ' ' + modeloSel.nombre) : '') + (repSel ? ' - ' + repSel.tipo : '');
    if (v && esReal(getCalidad(v))) desc += ' (' + getCalidad(v) + ')';
    if (v && esReal(getColor(v))) desc += ' - ' + getColor(v);
    document.getElementById('precios-modelo-hidden').value = modeloSel ? (modeloSel.marca + ' ' + modeloSel.nombre) : '';
    var descEl = document.getElementById('precios-desc-hidden');
    if (descEl) descEl.value = desc;
    var stockEl = document.getElementById('precios-stock');
    if (stockEl) {
      if (!v) { stockEl.innerHTML = ''; }
      else if (!v.usa_piezas) { stockEl.innerHTML = '🔧 Esta reparación no usa repuestos de stock.'; }
      else if (!v.repuesto) { stockEl.innerHTML = '📦 Repuesto sin vincular a stock.'; }
      else {
        var st = Number(v.stock_actual || 0);
        stockEl.innerHTML = '<strong>' + st + ' en stock</strong>';
      }
    }
  }

  function ordenCalidad(nombre) {
    var n = normaliza(nombre || '');
    if (n.indexOf('econom') !== -1) return 0;
    if (n.indexOf('premium') !== -1) return 1;
    if (n.indexOf('original') !== -1) return 2;
    return 9;
  }

  function pintarVariantes() {
    var vs = variantesRep();
    var calidades = [];
    var colores = [];
    vs.forEach(function(v){
      var c=getCalidad(v), col=getColor(v);
      if (calidades.indexOf(c)===-1) calidades.push(c);
      if (colores.indexOf(col)===-1) colores.push(col);
    });
    calidades.sort(function(a,b){ return ordenCalidad(a)-ordenCalidad(b); });

    // Calidad
    var wrapCal = document.getElementById('wrap-calidad');
    var boxCal = document.getElementById('precios-calidades');
    if (calidades.length > 1) {
      wrapCal.style.display = '';
      if (!calidadSel || calidades.indexOf(calidadSel)===-1) calidadSel = calidades[0];
      boxCal.innerHTML = calidades.map(function(c){
        var act = c===calidadSel ? ' activa' : '';
        var rec = vs.some(function(v){ return getCalidad(v)===c && v.rec; }) ? '<span title="Recomendada" style="color:#f59e0b;"> ★</span>' : '';
        return '<button type="button" class="sel-btn'+act+'" data-calidad="'+esc(c)+'"><span>'+esc(c)+rec+'</span></button>';
      }).join('');
      Array.prototype.forEach.call(boxCal.querySelectorAll('[data-calidad]'), function(b){
        b.addEventListener('click', function(){ calidadSel=b.getAttribute('data-calidad'); laborInput.dataset.touched='0'; pintarVariantes(); });
      });
    } else {
      wrapCal.style.display = 'none';
      calidadSel = calidades[0] || 'Sin especificar';
    }

    // Color (filtered by selected calidad)
    var vsCal = vs.filter(function(v){ return !calidadSel || getCalidad(v)===calidadSel; });
    var colores2 = [];
    vsCal.forEach(function(v){ var col=getColor(v); if (colores2.indexOf(col)===-1) colores2.push(col); });
    var wrapCol = document.getElementById('wrap-color');
    var boxCol = document.getElementById('precios-colores');
    if (colores2.length > 1) {
      wrapCol.style.display = '';
      if (!colorSel || colores2.indexOf(colorSel)===-1) colorSel = colores2[0];
      boxCol.innerHTML = colores2.map(function(c){
        var act = c===colorSel ? ' activa' : '';
        var rec = vsCal.some(function(v){ return getColor(v)===c && v.rec; }) ? '<span title="Recomendada" style="color:#f59e0b;"> ★</span>' : '';
        return '<button type="button" class="sel-btn'+act+'" data-color="'+esc(c)+'">'+swatch(c)+'<span>'+esc(c)+rec+'</span></button>';
      }).join('');
      Array.prototype.forEach.call(boxCol.querySelectorAll('[data-color]'), function(b){
        b.addEventListener('click', function(){ colorSel=b.getAttribute('data-color'); laborInput.dataset.touched='0'; pintarVariantes(); });
      });
    } else {
      wrapCol.style.display = 'none';
      colorSel = colores2[0] || 'Sin especificar';
    }
    recalcular();
  }

  function pintarReps() {
    var caja = document.getElementById('precios-reps');
    var reps = modeloSel ? (modeloSel.reparaciones || []) : [];
    if (!repSel || !reps.find(function (r) { return r.tipo === repSel.tipo; })) repSel = reps[0] || null;
    caja.innerHTML = reps.map(function (r) {
      var act = repSel && r.tipo === repSel.tipo ? ' activa' : '';
      var pmin = Math.min.apply(null, (r.variantes||[]).map(function(v){return Number(v.precio||0);}));
      var pmax = Math.max.apply(null, (r.variantes||[]).map(function(v){return Number(v.precio||0);}));
      var ptxt = (isFinite(pmin) && isFinite(pmax)) ? (pmin===pmax ? euro(pmin) : euro(pmin)+' - '+euro(pmax)) : '';
      return '<button type="button" class="sel-btn' + act + '" data-rep="' + esc(r.tipo) + '"><span>' + esc(r.tipo) + '</span><span class="var-precio muted"> · ' + ptxt + '</span></button>';
    }).join('') || '<p class="muted">No hay reparaciones disponibles.</p>';
    Array.prototype.forEach.call(caja.querySelectorAll('[data-rep]'), function (b) {
      b.addEventListener('click', function () {
        var tipo = b.getAttribute('data-rep');
        repSel = reps.find(function (r) { return r.tipo === tipo; }) || null;
        calidadSel = null; colorSel = null; varianteSel = null;
        laborInput.dataset.touched = '0';
        pintarReps(); pintarVariantes();
      });
    });
  }

  function elegir(m) {
    modeloSel = m;
    repSel = null;
    calidadSel = null;
    colorSel = null;
    varianteSel = null;
    laborInput.dataset.touched = '0';
    document.getElementById('precios-nombre').textContent = m.marca + ' ' + m.nombre;
    document.getElementById('precios-refs').textContent = m.referencias || '';
    detalle.hidden = false;
    pintarReps();
    pintarVariantes();
    Array.prototype.forEach.call(resultados.querySelectorAll('.precios-opcion'), function (b) {
      b.classList.toggle('activa', b.getAttribute('data-key') === m.key);
    });
    detalle.scrollIntoView({ behavior: 'smooth', block: 'start' });
  }

  function buscar() {
    var texto = normaliza(q.value.trim());
    var lista = catalogo.filter(function (m) {
      if (!texto) return true;
      var hay = normaliza(m.marca + ' ' + m.nombre + ' ' + (m.referencias || ''));
      return hay.indexOf(texto) !== -1;
    }).slice(0, 50);
    resultados.innerHTML = lista.map(function (m) {
      var nrep = (m.reparaciones || []).length;
      return '<button type="button" class="precios-opcion" data-key="' + esc(m.key) + '">' +
        '<strong>' + esc(m.marca + ' ' + m.nombre) + '</strong>' +
        '<span>' + esc(m.referencias || '') + '</span>' +
        '<span class="muted">' + nrep + ' reparación' + (nrep === 1 ? '' : 'es') + '</span></button>';
    }).join('') || '<p class="muted">Sin resultados.</p>';
    Array.prototype.forEach.call(resultados.querySelectorAll('.precios-opcion'), function (b) {
      b.addEventListener('click', function () {
        var key = b.getAttribute('data-key');
        var m = catalogo.find(function (x) { return x.key === key; });
        if (m) elegir(m);
      });
    });
  }

  q.addEventListener('input', buscar);
  laborInput.addEventListener('input', function () { laborInput.dataset.touched = '1'; recalcular(); });
  modoBtn.addEventListener('click', function () {
    var cliente = document.body.classList.toggle('modo-cliente');
    modoBtn.textContent = cliente ? '🔧 Vista técnica' : '👁 Vista cliente';
    document.getElementById('precios-label').textContent = cliente ? 'Preu final:' : 'Total a pagar:';
  });

  // Enviar presupuesto modal
  var modal = document.getElementById('modal-enviar-presupuesto');
  var btnEnv = document.getElementById('btn-enviar-presupuesto');
  function abrirModal() {
    if (!modeloSel || !repSel) { alert('Selecciona un modelo y una reparación.'); return; }
    var total = document.getElementById('precios-total').textContent;
    var resumen = (modeloSel.marca + ' ' + modeloSel.nombre) + '\n' +
      'Reparación: ' + repSel.tipo + '\n' +
      (varianteSel && esReal(getCalidad(varianteSel)) ? 'Calidad: ' + getCalidad(varianteSel) + '\n' : '') +
      (varianteSel && esReal(getColor(varianteSel)) ? 'Color: ' + getColor(varianteSel) + '\n' : '') +
      'Precio: ' + total;
    document.getElementById('env-resumen').textContent = resumen;
    document.getElementById('env-status').textContent = '';
    modal.style.display = 'block';
  }
  function cerrarModal() { modal.style.display = 'none'; }
  if (btnEnv) btnEnv.addEventListener('click', abrirModal);
  document.getElementById('env-cerrar').addEventListener('click', cerrarModal);
  modal.addEventListener('click', function (e) { if (e.target === modal) cerrarModal(); });

  async function enviar(tipo) {
    var status = document.getElementById('env-status');
    status.textContent = 'Enviando...';
    var payload = {
      tipo: tipo,
      telefono: document.getElementById('env-tel').value.trim(),
      correo: document.getElementById('env-correo').value.trim(),
      modelo: modeloSel ? (modeloSel.marca + ' ' + modeloSel.nombre) : '',
      reparacion: repSel ? repSel.tipo : '',
      color: (varianteSel ? varianteSel.color : ''),
      precio: document.getElementById('precios-total').textContent
    };
    try {
      var csrf = document.querySelector('input[name="csrf_token"]').value;
      var r = await fetch(window.PRECIOS_ENVIAR_URL || '/precios/enviar-presupuesto', {
        method: 'POST', headers: {'Content-Type':'application/json', 'X-CSRF-Token': csrf},
        body: JSON.stringify(payload)
      });
      var j = await r.json();
      if (j.ok) {
        status.textContent = j.msg || 'Enviado.';
        if (j.wa_url) window.open(j.wa_url, '_blank');
      } else {
        status.textContent = 'Error: ' + (j.error || 'No se pudo enviar');
      }
    } catch (e) { status.textContent = 'Error de red.'; }
  }
  document.getElementById('env-wa').addEventListener('click', function () { enviar('whatsapp'); });
  document.getElementById('env-mail').addEventListener('click', function () { enviar('email'); });

  buscar();
})();

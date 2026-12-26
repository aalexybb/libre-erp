/* Constructor de filtros avanzados para listados.
 * Requiere un contenedor con:
 *   data-af-config='[{"key":"..","label":"..","type":"text|number|date|choice|bool","choices":[["v","etiqueta"]]}]'
 *   data-af-rules='[...]'  data-af-match='all|any'
 * y dentro: .af-rows, .af-match, input[name=af_match], input[name=af_filters]
 */
(function () {
  "use strict";

  var OPS = {
    text: [
      ["eq", "es igual a"],
      ["neq", "no es igual a"],
      ["contains", "contiene"],
      ["ncontains", "no contiene"]
    ],
    number: [
      ["eq", "es igual a"],
      ["neq", "no es igual a"],
      ["gt", "mayor que"],
      ["lt", "menor que"],
      ["between", "está entre"]
    ],
    date: [
      ["eq", "es igual a"],
      ["neq", "no es igual a"],
      ["gt", "después de"],
      ["lt", "antes de"],
      ["between", "está entre"]
    ],
    choice: [
      ["eq", "es igual a"],
      ["neq", "no es igual a"]
    ],
    bool: [
      ["eq", "es igual a"],
      ["neq", "no es igual a"]
    ]
  };

  function q(sel, ctx) { return (ctx || document).querySelector(sel); }
  function qa(sel, ctx) { return Array.prototype.slice.call((ctx || document).querySelectorAll(sel)); }

  function parseJSONAttr(el, attr, fallback) {
    try { return JSON.parse(el.getAttribute(attr) || ""); } catch (e) { return fallback; }
  }

  function fieldByKey(config, key) {
    for (var i = 0; i < config.length; i++) {
      if (config[i].key === key) return config[i];
    }
    return config[0] || null;
  }

  function init(root) {
    var config = parseJSONAttr(root, "data-af-config", []);
    var rules = parseJSONAttr(root, "data-af-rules", []);
    var matchInit = root.getAttribute("data-af-match") || "all";
    if (!config.length) return;

    var rows = q(".af-rows", root);
    var matchSel = q(".af-match", root);
    var addBtn = q(".af-add", root);
    var hiddenMatch = q('input[name="af_match"]', root);
    var hiddenFilters = q('input[name="af_filters"]', root);
    var form = root.closest("form");
    if (!rows || !form) return;

    if (matchSel) matchSel.value = matchInit === "any" ? "any" : "all";

    function opsFor(type) { return OPS[type] || OPS.text; }

    function makeSelect(options, value, cls) {
      var s = document.createElement("select");
      if (cls) s.className = cls;
      options.forEach(function (o) {
        var opt = document.createElement("option");
        opt.value = o[0];
        opt.textContent = o[1];
        if (String(o[0]) === String(value)) opt.selected = true;
        s.appendChild(opt);
      });
      return s;
    }

    function valueControl(field, op, value, value2) {
      var wrap = document.createElement("div");
      wrap.className = "af-value";
      var type = field.type || "text";

      function mkInput(val, placeholder, inputType) {
        var inp = document.createElement("input");
        inp.type = inputType || "text";
        inp.className = "af-v";
        inp.value = val || "";
        if (placeholder) inp.placeholder = placeholder;
        return inp;
      }

      if (op === "between") {
        var t = (type === "date") ? "date" : (type === "number" ? "text" : "text");
        var i1 = mkInput(value, "desde", t);
        var i2 = mkInput(value2, "hasta", t);
        if (type === "number") { i1.inputMode = "decimal"; i2.inputMode = "decimal"; }
        i1.className = "af-v af-v1";
        i2.className = "af-v af-v2";
        var sep = document.createElement("span");
        sep.className = "af-sep";
        sep.textContent = "y";
        wrap.appendChild(i1);
        wrap.appendChild(sep);
        wrap.appendChild(i2);
        return wrap;
      }

      if (type === "choice") {
        var choices = (field.choices || []).slice();
        choices.unshift(["", "— Selecciona —"]);
        wrap.appendChild(makeSelect(choices, value, "af-v"));
        return wrap;
      }
      if (type === "bool") {
        wrap.appendChild(makeSelect([["1", "Sí"], ["0", "No"]], value || "1", "af-v"));
        return wrap;
      }
      if (type === "date") {
        wrap.appendChild(mkInput(value, "", "date"));
        return wrap;
      }
      var inp = mkInput(value, "Valor", "text");
      if (type === "number") inp.inputMode = "decimal";
      wrap.appendChild(inp);
      return wrap;
    }

    function refreshRow(row) {
      var fieldSel = q(".af-field", row);
      var opSel = q(".af-op", row);
      var valWrap = q(".af-value", row);
      var field = fieldByKey(config, fieldSel.value);
      if (!field) return;
      var ops = opsFor(field.type || "text");
      var curOp = opSel.value;
      var found = false;
      ops.forEach(function (o) { if (o[0] === curOp) found = true; });
      if (!found) curOp = ops[0][0];
      opSel.innerHTML = "";
      ops.forEach(function (o) {
        var opt = document.createElement("option");
        opt.value = o[0]; opt.textContent = o[1];
        if (o[0] === curOp) opt.selected = true;
        opSel.appendChild(opt);
      });
      // preservar valores si es posible
      var v = "", v2 = "";
      if (valWrap) {
        var v1el = q(".af-v1", valWrap) || q(".af-v", valWrap);
        var v2el = q(".af-v2", valWrap);
        if (v1el) v = v1el.value;
        if (v2el) v2 = v2el.value;
        valWrap.parentNode.removeChild(valWrap);
      }
      row.insertBefore(valueControl(field, curOp, v, v2), q(".af-remove", row));
    }

    function addRow(rule) {
      rule = rule || {};
      var row = document.createElement("div");
      row.className = "af-row";

      var fieldOpts = config.map(function (f) { return [f.key, f.label]; });
      var fieldSel = makeSelect(fieldOpts, rule.field || config[0].key, "af-field");
      var opSel = document.createElement("select");
      opSel.className = "af-op";
      var removeBtn = document.createElement("button");
      removeBtn.type = "button";
      removeBtn.className = "af-remove";
      removeBtn.title = "Quitar filtro";
      removeBtn.setAttribute("aria-label", "Quitar filtro");
      removeBtn.textContent = "✕";

      row.appendChild(fieldSel);
      row.appendChild(opSel);
      row.appendChild(removeBtn); // placeholder position; refreshRow inserts value before it
      rows.appendChild(row);
      // set op after structure
      opSel.value = rule.op || "";
      refreshRow(row);
      // if rule had specific op, re-apply
      if (rule.op) {
        var ops = opsFor((fieldByKey(config, fieldSel.value) || {}).type || "text");
        var ok = false;
        ops.forEach(function (o) { if (o[0] === rule.op) ok = true; });
        if (ok) { opSel.value = rule.op; refreshRow(row); }
      }
      // re-fill values after refresh (refresh tried to preserve but first time empty)
      if (rule.value != null || rule.value2 != null) {
        var vw = q(".af-value", row);
        if (vw) {
          var v1el = q(".af-v1", vw) || q(".af-v", vw);
          var v2el = q(".af-v2", vw);
          if (v1el && rule.value != null) v1el.value = rule.value;
          if (v2el && rule.value2 != null) v2el.value = rule.value2;
        }
      }

      fieldSel.addEventListener("change", function () { refreshRow(row); });
      opSel.addEventListener("change", function () {
        var field = fieldByKey(config, fieldSel.value) || {};
        var vw = q(".af-value", row);
        var v = "", v2 = "";
        if (vw) {
          var v1el = q(".af-v1", vw) || q(".af-v", vw);
          var v2el = q(".af-v2", vw);
          if (v1el) v = v1el.value; if (v2el) v2 = v2el.value;
          vw.parentNode.removeChild(vw);
        }
        row.insertBefore(valueControl(field, opSel.value, v, v2), removeBtn);
      });
      removeBtn.addEventListener("click", function () {
        if (row.parentNode) row.parentNode.removeChild(row);
      });
    }

    if (rules && rules.length) {
      rules.forEach(function (r) { addRow(r); });
    } else {
      addRow(null);
    }

    if (addBtn) addBtn.addEventListener("click", function () { addRow(null); });

    form.addEventListener("submit", function () {
      var out = [];
      qa(".af-row", rows).forEach(function (row) {
        var fieldSel = q(".af-field", row);
        var opSel = q(".af-op", row);
        var vw = q(".af-value", row);
        if (!fieldSel || !opSel) return;
        var v = "", v2 = "";
        if (vw) {
          var v1el = q(".af-v1", vw) || q(".af-v", vw);
          var v2el = q(".af-v2", vw);
          if (v1el) v = v1el.value; if (v2el) v2 = v2el.value;
        }
        // no enviar filas completamente vacías (salvo bool/choice que siempre tienen valor)
        var f = fieldByKey(config, fieldSel.value) || {};
        if ((f.type !== "bool") && String(v).trim() === "" && String(v2).trim() === "") return;
        out.push({ field: fieldSel.value, op: opSel.value, value: v, value2: v2 });
      });
      if (hiddenFilters) hiddenFilters.value = JSON.stringify(out);
      if (hiddenMatch) hiddenMatch.value = (matchSel && matchSel.value === "any") ? "any" : "all";
    });
  }

  document.addEventListener("DOMContentLoaded", function () {
    qa(".af-builder").forEach(init);
  });
})();

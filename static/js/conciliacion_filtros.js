/*
 * Conciliación de CFDI — filtros por fecha.
 *
 * - Aplica el filtro automáticamente al cambiar las fechas (sin pulsar Filtrar).
 * - Recuerda los últimos filtros en localStorage y los reaplica al volver a la
 *   página (cuando se entra sin parámetros en la URL).
 * - Selector de varios clientes con buscador (casillas name="cliente_id").
 */
(function () {
  "use strict";

  var STORAGE_KEY = "conciliacion_filtros";

  function onReady(fn) {
    if (document.readyState === "loading") {
      document.addEventListener("DOMContentLoaded", fn);
    } else {
      fn();
    }
  }

  function read() {
    try {
      return JSON.parse(localStorage.getItem(STORAGE_KEY) || "null");
    } catch (e) {
      return null;
    }
  }

  function save(ini, fin) {
    try {
      localStorage.setItem(STORAGE_KEY, JSON.stringify({ ini: ini, fin: fin }));
    } catch (e) {
      /* localStorage no disponible */
    }
  }

  function clear() {
    try {
      localStorage.removeItem(STORAGE_KEY);
    } catch (e) {
      /* noop */
    }
  }

  function initMultiSelect(root) {
    var trigger = root.querySelector("[data-conc-multi-trigger]");
    var panel = root.querySelector("[data-conc-multi-panel]");
    var search = root.querySelector("[data-conc-multi-search]");
    var summary = root.querySelector("[data-conc-multi-summary]");
    var emptyMsg = root.querySelector("[data-conc-multi-empty]");
    var items = Array.prototype.slice.call(root.querySelectorAll("[data-conc-multi-item]"));
    if (!trigger || !panel) return;

    function boxes() {
      return Array.prototype.slice.call(root.querySelectorAll('input[name="cliente_id"]'));
    }

    function updateSummary() {
      var checked = boxes().filter(function (b) { return b.checked; });
      var text;
      if (!checked.length) {
        text = summary.getAttribute("data-empty") || "";
      } else if (checked.length === 1) {
        text = checked[0].parentNode.textContent.trim();
      } else {
        text = checked.length + " clientes seleccionados";
      }
      summary.textContent = text;
      trigger.title = checked.map(function (b) {
        return b.parentNode.textContent.trim();
      }).join(", ");
    }

    function normalize(text) {
      return (text || "").toLowerCase().normalize("NFD").replace(/[̀-ͯ]/g, "");
    }

    function applySearch() {
      var q = normalize(search ? search.value : "");
      var visible = 0;
      items.forEach(function (li) {
        var show = !q || normalize(li.getAttribute("data-nombre")).indexOf(q) !== -1;
        li.hidden = !show;
        if (show) visible += 1;
      });
      if (emptyMsg) emptyMsg.hidden = visible > 0;
    }

    function open() {
      panel.hidden = false;
      trigger.setAttribute("aria-expanded", "true");
      if (search) search.focus();
    }

    function close() {
      panel.hidden = true;
      trigger.setAttribute("aria-expanded", "false");
    }

    trigger.addEventListener("click", function () {
      if (panel.hidden) { open(); } else { close(); }
    });

    root.addEventListener("change", function (e) {
      if (e.target && e.target.name === "cliente_id") updateSummary();
    });

    if (search) {
      search.addEventListener("input", applySearch);
      search.addEventListener("keydown", function (e) {
        /* Enter en el buscador no debe enviar el formulario sin querer. */
        if (e.key === "Enter") e.preventDefault();
      });
    }

    var allBtn = root.querySelector("[data-conc-multi-all]");
    if (allBtn) {
      allBtn.addEventListener("click", function () {
        items.forEach(function (li) {
          if (!li.hidden) li.querySelector("input").checked = true;
        });
        updateSummary();
      });
    }
    var noneBtn = root.querySelector("[data-conc-multi-none]");
    if (noneBtn) {
      noneBtn.addEventListener("click", function () {
        boxes().forEach(function (b) { b.checked = false; });
        updateSummary();
      });
    }

    document.addEventListener("click", function (e) {
      if (!panel.hidden && !root.contains(e.target)) close();
    });
    root.addEventListener("keydown", function (e) {
      if (e.key === "Escape" && !panel.hidden) {
        close();
        trigger.focus();
      }
    });

    updateSummary();
  }

  onReady(function () {
    var form = document.querySelector("form.conc-filters");
    if (!form) return;
    form.querySelectorAll("[data-conc-multi]").forEach(initMultiSelect);
  });

  onReady(function () {
    var form = document.querySelector("form.conc-filters");
    if (!form) return;

    var iniEl = form.querySelector('input[name="fecha_inicio"]');
    var finEl = form.querySelector('input[name="fecha_fin"]');
    if (!iniEl || !finEl) return;

    var params = new URLSearchParams(window.location.search);
    var hasUrl = params.has("fecha_inicio") || params.has("fecha_fin");
    var stored = read();

    if (hasUrl) {
      /* Recordar el filtro activo. */
      save(iniEl.value || "", finEl.value || "");
    } else if (stored && (stored.ini || stored.fin)) {
      /* Al volver a la página, reaplicar los últimos filtros. */
      iniEl.value = stored.ini || "";
      finEl.value = stored.fin || "";
      form.submit();
      return;
    }

    /* Aplicar automáticamente al cambiar una fecha. */
    function apply() {
      save(iniEl.value || "", finEl.value || "");
      form.submit();
    }
    iniEl.addEventListener("change", apply);
    finEl.addEventListener("change", apply);

    /* "Limpiar" olvida los filtros guardados. */
    var clearLink = form.querySelector(".conc-filter-clear");
    if (clearLink) {
      clearLink.addEventListener("click", function () {
        clear();
      });
    }
  });
})();

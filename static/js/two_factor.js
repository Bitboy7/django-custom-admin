/*
 * Verificación en dos pasos — comportamientos pequeños de las páginas two_factor.
 *
 * - [data-tf-copy="#sel"]: copia el texto del elemento (una línea por <li>).
 * - [data-tf-print]: imprime la página (la hoja de impresión deja solo los códigos).
 * - form[data-tf-confirm]: pide confirmación antes de enviar.
 * - form[data-tf-require-check]: el botón de envío se habilita al marcar la casilla.
 * - Campo de código: acepta solo dígitos y envía al completar 6.
 */
(function () {
  "use strict";

  function onReady(fn) {
    if (document.readyState === "loading") {
      document.addEventListener("DOMContentLoaded", fn);
    } else {
      fn();
    }
  }

  function textOf(el) {
    var items = el.querySelectorAll("li");
    if (items.length) {
      return Array.prototype.map.call(items, function (li) {
        return li.textContent.trim();
      }).join("\n");
    }
    return el.textContent.trim();
  }

  function copy(text) {
    if (navigator.clipboard && window.isSecureContext) {
      return navigator.clipboard.writeText(text);
    }
    return new Promise(function (resolve, reject) {
      var area = document.createElement("textarea");
      area.value = text;
      area.setAttribute("readonly", "");
      area.style.position = "fixed";
      area.style.opacity = "0";
      document.body.appendChild(area);
      area.select();
      try {
        document.execCommand("copy") ? resolve() : reject(new Error("copy"));
      } catch (err) {
        reject(err);
      } finally {
        document.body.removeChild(area);
      }
    });
  }

  onReady(function () {
    document.querySelectorAll("[data-tf-copy]").forEach(function (btn) {
      var label = btn.querySelector("span");
      var original = label ? label.textContent : "";
      btn.addEventListener("click", function () {
        var source = document.querySelector(btn.getAttribute("data-tf-copy"));
        if (!source) return;
        copy(textOf(source)).then(function () {
          btn.classList.add("is-copied");
          if (label) label.textContent = btn.getAttribute("data-tf-copied") || original;
          window.setTimeout(function () {
            btn.classList.remove("is-copied");
            if (label) label.textContent = original;
          }, 2000);
        }).catch(function () {
          /* Sin portapapeles: el texto sigue visible para copiarlo a mano. */
        });
      });
    });

    document.querySelectorAll("[data-tf-print]").forEach(function (btn) {
      btn.addEventListener("click", function () { window.print(); });
    });

    document.querySelectorAll("form[data-tf-confirm]").forEach(function (form) {
      form.addEventListener("submit", function (event) {
        if (!window.confirm(form.getAttribute("data-tf-confirm"))) {
          event.preventDefault();
        }
      });
    });

    document.querySelectorAll("form[data-tf-require-check]").forEach(function (form) {
      var box = form.querySelector('input[type="checkbox"]');
      var submit = form.querySelector('button[type="submit"]');
      if (!box || !submit) return;
      var sync = function () { submit.disabled = !box.checked; };
      box.addEventListener("change", sync);
      sync();
    });

    var code = document.querySelector(".tf-input--code");
    if (code) {
      code.addEventListener("input", function () {
        var digits = code.value.replace(/\D/g, "").slice(0, 6);
        if (digits !== code.value) code.value = digits;
        if (digits.length === 6 && code.form && !code.dataset.sent) {
          code.dataset.sent = "1";
          code.form.requestSubmit ? code.form.requestSubmit() : code.form.submit();
        }
      });
    }
  });
})();

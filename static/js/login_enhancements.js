/*
 * Acceso (login two_factor) — comportamientos mínimos.
 *
 * - [data-auth-reveal]: muestra u oculta la contraseña (aria-pressed).
 * - [data-auth-code]: acepta solo dígitos y envía al completar 6.
 * - .auth-field: la línea de foco se engrosa mientras se escribe (is-typing).
 * - form[data-auth-form]: marca el botón como ocupado y evita doble envío.
 *   Los botones de navegación del asistente (wizard_goto_step) no se bloquean.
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

  onReady(function () {
    document.querySelectorAll("[data-auth-reveal]").forEach(function (btn) {
      var input = document.getElementById(btn.getAttribute("aria-controls"));
      var icon = btn.querySelector("i");
      if (!input) return;
      btn.addEventListener("click", function () {
        var show = input.type === "password";
        input.type = show ? "text" : "password";
        btn.setAttribute("aria-pressed", show ? "true" : "false");
        btn.setAttribute("aria-label", btn.getAttribute(show ? "data-label-hide" : "data-label-show"));
        if (icon) icon.className = show ? "fas fa-eye-slash" : "fas fa-eye";
        input.focus();
      });
    });

    /* Halo mientras se escribe: se enciende con cada tecla y se apaga
       al dejar de escribir (la animación vive en CSS). */
    document.querySelectorAll(".auth-field input").forEach(function (input) {
      var field = input.closest(".auth-field");
      var timer = null;
      if (input.getAttribute("aria-invalid") === "true") field.classList.add("has-error");
      input.addEventListener("input", function () {
        field.classList.remove("has-error");
        field.classList.add("is-typing");
        window.clearTimeout(timer);
        timer = window.setTimeout(function () { field.classList.remove("is-typing"); }, 450);
      });
      input.addEventListener("blur", function () {
        window.clearTimeout(timer);
        field.classList.remove("is-typing");
      });
    });

    var form = document.querySelector("form[data-auth-form]");
    var primary = form && form.querySelector(".auth-btn");

    var code = document.querySelector("[data-auth-code]");
    if (code && form) {
      code.addEventListener("input", function () {
        var digits = code.value.replace(/\D/g, "").slice(0, 6);
        if (digits !== code.value) code.value = digits;
        if (digits.length === 6 && !form.dataset.sent) {
          form.requestSubmit ? form.requestSubmit(primary) : form.submit();
        }
      });
    }

    if (form && primary) {
      form.addEventListener("submit", function (event) {
        var submitter = event.submitter;
        if (submitter && submitter.name === "wizard_goto_step") return;
        if (form.dataset.sent) {
          event.preventDefault();
          return;
        }
        form.dataset.sent = "1";
        primary.setAttribute("aria-busy", "true");
        /* Si la red falla y la página no cambia, se puede reintentar. */
        window.setTimeout(function () {
          delete form.dataset.sent;
          primary.removeAttribute("aria-busy");
        }, 10000);
      });
    }
  });
})();

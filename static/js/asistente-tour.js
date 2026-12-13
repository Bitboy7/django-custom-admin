/*
 * Guía de introducción del Asistente de datos (driver.js).
 *
 * - Se abre sola la primera vez que cada usuario entra a la página
 *   (marca en localStorage por usuario y versión).
 * - Se repite con el botón [data-asistente-tour-start] o con ?guia=1.
 * - Cada paso apunta al elemento visible: si un panel está oculto
 *   (colapsado o en pantalla chica) se señala el botón que lo abre.
 */
(function (root) {
  "use strict";

  var TOUR_VERSION = "v1";

  function storageKey(app) {
    return "asistente-tour:" + TOUR_VERSION + ":" + (app.getAttribute("data-usuario") || "anon") + ":completed";
  }

  function isCompleted(app) {
    try { return root.localStorage.getItem(storageKey(app)) === "1"; } catch (e) { return false; }
  }

  function markCompleted(app) {
    try { root.localStorage.setItem(storageKey(app), "1"); } catch (e) { /* sin almacenamiento */ }
  }

  function isVisible(el) {
    if (!el || el.hidden) return false;
    var rect = el.getBoundingClientRect();
    return rect.width > 0 && rect.height > 0 && root.getComputedStyle(el).visibility !== "hidden";
  }

  /* Primer elemento visible de la lista de selectores. */
  function firstVisible(app, selectors) {
    for (var i = 0; i < selectors.length; i++) {
      var el = app.querySelector(selectors[i]);
      if (isVisible(el)) return el;
    }
    return null;
  }

  function buildSteps(app) {
    var configurado = app.getAttribute("data-configurado") === "true";
    var defs = [
      {
        targets: null,
        title: "Te presento al Asistente de datos",
        text: "Pregunta en lenguaje natural por ventas, cartera, gastos y compras. El asistente elige el reporte adecuado, consulta el ERP y te responde con las cifras y la tabla de origen. Te muestro dónde está cada cosa.",
      },
      {
        targets: [".ac-badge--readonly"],
        title: "Solo lectura",
        text: "El asistente consulta los datos, pero no puede crear, editar ni borrar nada. Puedes preguntar con confianza.",
      },
      {
        targets: ["#ac-pane-left", "[data-expand-left]", "[data-toggle-left]"],
        title: "Empieza por una sugerencia",
        text: "Aquí tienes preguntas listas por tema. Haz clic en una para enviarla, o filtra por tema o cliente. Tus conversaciones recientes aparecen abajo.",
        side: "right",
      },
      {
        targets: ["[data-composer]"],
        title: "Escribe tu pregunta",
        text: "Sé específico con periodo, cliente o cuenta, por ejemplo: «¿Cuánto nos debe cada cliente a la fecha?». <b>Enter</b> envía, <b>Shift+Enter</b> agrega una línea y <b>/</b> te trae aquí desde cualquier parte.",
        side: "top",
      },
      {
        targets: ["[data-mic]"],
        title: "Dicta por voz",
        text: "Si tu navegador lo permite, pulsa el micrófono (o <b>Alt+V</b>) y habla; el texto aparece en el cuadro antes de enviarlo.",
        side: "top",
      },
      {
        targets: ["#ac-pane-right", "[data-expand-right]", "[data-toggle-right]"],
        title: "Revisa de dónde sale cada cifra",
        text: "Cada respuesta cita las consultas que usó. Aquí ves la tabla original para comprobar los números antes de decidir (<b>Alt+D</b>).",
        side: "left",
      },
      {
        targets: ["[data-new-chat]"],
        title: "Cambia de tema",
        text: "Inicia una conversación nueva cuando cambies de asunto (<b>Alt+N</b>); así el asistente no mezcla el contexto anterior.",
      },
      {
        targets: ["[data-asistente-tour-start]"],
        title: "Vuelve a ver esta guía",
        text: configurado
          ? "Puedes repetir la introducción cuando quieras desde este botón. ¡Listo, haz tu primera pregunta!"
          : "Puedes repetir la introducción desde este botón. El asistente aún no está configurado en este servidor; avisa al administrador.",
      },
    ];

    var steps = [];
    defs.forEach(function (def) {
      var element = def.targets ? firstVisible(app, def.targets) : null;
      if (def.targets && !element) return; // p. ej. micrófono no soportado
      var step = {
        popover: {
          title: def.title,
          description: def.text,
          side: def.side || "bottom",
          align: "start",
        },
      };
      if (element) step.element = element;
      steps.push(step);
    });
    return steps;
  }

  function getDriverFactory() {
    return root.driver && root.driver.js && root.driver.js.driver;
  }

  function start(app) {
    var driverFactory = getDriverFactory();
    if (!app || typeof driverFactory !== "function") return false;

    var tour;
    var finish = function () {
      markCompleted(app);
      if (tour) tour.destroy();
    };

    var reduceMotion = root.matchMedia && root.matchMedia("(prefers-reduced-motion: reduce)").matches;
    tour = driverFactory({
      animate: !reduceMotion,
      allowClose: true,
      allowKeyboardControl: true,
      disableActiveInteraction: true,
      overlayOpacity: 0.55,
      showProgress: true,
      progressText: "{{current}} de {{total}}",
      nextBtnText: "Siguiente",
      prevBtnText: "Anterior",
      doneBtnText: "Empezar",
      popoverClass: "asistente-tour-popover",
      stagePadding: 6,
      stageRadius: 12,
      onCloseClick: finish,
      onDoneClick: finish,
      onPopoverRender: function (popover) {
        popover.closeButton.setAttribute("aria-label", "Omitir guía");
        popover.closeButton.setAttribute("title", "Omitir guía");
      },
      steps: buildSteps(app),
    });
    tour.drive();
    return true;
  }

  function init() {
    var app = root.document.getElementById("asistente-app");
    if (!app) return;

    var button = app.querySelector("[data-asistente-tour-start]");
    if (button) button.addEventListener("click", function () { start(app); });

    var force = false;
    try { force = new URLSearchParams(root.location.search).get("guia") === "1"; } catch (e) { force = false; }

    if (force || !isCompleted(app)) {
      // Espera a que asistente.js restaure el diseño de paneles.
      root.setTimeout(function () { start(app); }, 700);
    }
  }

  root.AsistenteTour = { start: function () { return start(root.document.getElementById("asistente-app")); } };

  if (root.document.readyState === "loading") {
    root.document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})(window);

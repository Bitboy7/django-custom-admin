/*
 * Guía del Centro SAT (driver.js).
 *
 * - Se abre sola la primera vez que cada usuario entra (marca en localStorage
 *   por usuario y versión); se repite con [data-csat-tour-start] o con ?guia=1.
 * - Recorre las cuatro pestañas: cada paso abre la suya justo antes de
 *   resaltarse (element como función) y al cerrar se vuelve a la pestaña
 *   en la que estaba el usuario.
 * - Depende de window.CentroSAT (centro-sat.js) para cambiar de pestaña.
 */
(function (root, factory) {
  'use strict';
  var api = factory(root);
  if (typeof module === 'object' && module.exports) module.exports = api;
  if (root) root.CentroSATTour = api;
})(typeof window !== 'undefined' ? window : globalThis, function (root) {
  'use strict';

  var TOUR_VERSION = 'v1';

  /* Cada paso: pestaña que debe estar abierta, objetivo [data-tour] y texto. */
  var PASOS = [
    {
      tab: 'descargar', target: 'head', side: 'bottom',
      title: 'Centro SAT',
      text: 'Aquí pides tus CFDI al SAT, revisas lo descargado, validas si un comprobante sigue vigente y consultas la Lista 69-B. A la derecha ves si la e.firma de la empresa está lista y cuántas descargas van en curso.'
    },
    {
      tab: 'descargar', target: 'tabs', side: 'bottom',
      title: 'Cuatro servicios',
      text: 'Descargar, Explorar CFDI, Validar estado y Lista 69-B. El número junto a Explorar es cuántos CFDI del SAT ya están guardados en el sistema.'
    },
    {
      tab: 'descargar', target: 'tipo', side: 'right',
      title: '1. Emitidos o recibidos',
      text: 'Emitidos son tus ventas, notas de crédito, anticipos y complementos de pago. Recibidos son tus compras y gastos.'
    },
    {
      tab: 'descargar', target: 'formato', side: 'right',
      title: '2. XML o solo metadatos',
      text: 'Pide <b>XML completos</b> cuando quieras importarlos al sistema. Los <b>metadatos</b> llegan más rápido e incluyen cancelados, pero solo sirven para consultar.'
    },
    {
      tab: 'descargar', target: 'periodo', side: 'right',
      title: '3. El periodo',
      text: 'Usa un atajo o escribe las fechas. Si buscas un solo comprobante, cambia arriba a <b>Un CFDI por folio fiscal</b>.'
    },
    {
      tab: 'descargar', target: 'contraparte', side: 'right',
      title: '4. Cliente o proveedor (opcional)',
      text: 'Escribe nombre o RFC y elige de la lista. El SAT filtra por RFC: los clientes extranjeros comparten <span class="csat-mono">XEXX010101000</span> y llegan todos juntos; después los separas en Explorar CFDI.'
    },
    {
      tab: 'descargar', target: 'enviar', side: 'top',
      title: '5. Revisa y solicita',
      text: 'El resumen junto al botón dice exactamente qué vas a pedir. Al enviar, la solicitud entra a la cola y puedes seguir trabajando en otra pantalla.'
    },
    {
      tab: 'descargar', target: 'cola', side: 'left',
      title: 'La cola en vivo',
      text: 'Cada solicitud avanza sola por sus estaciones: Enviada, En el SAT, Lista, Descargada e Indexada. El SAT tarda de minutos a un par de horas; si cierras la página, la descarga sigue y te avisamos en cualquier pantalla del sistema.'
    },
    {
      tab: 'explorar', target: 'filtros', side: 'bottom',
      title: 'Explora lo descargado',
      text: 'Busca por cliente, proveedor, RFC, folio, UUID o producto. <b>Faltan</b> muestra los CFDI vigentes que aún no están en el sistema. En <b>Más filtros</b> hay montos, moneda, fechas y solicitud.'
    },
    {
      tab: 'explorar', target: 'resumen', side: 'bottom',
      title: 'Totales, exportación e importación',
      text: 'Aquí ves cuántos CFDI y qué montos cumplen el filtro, y los bajas en CSV o en un ZIP de XML. Marca filas en la tabla para revisarlas e importarlas; los cancelados nunca se importan.'
    },
    {
      tab: 'validar', target: 'validar', side: 'right',
      title: 'Valida un CFDI',
      text: 'Pega el folio fiscal y consulta en el SAT si sigue vigente, si se puede cancelar y si el emisor aparece en la lista de EFOS.'
    },
    {
      tab: 'lista69b', target: 'lista69b', side: 'right',
      title: 'Lista 69-B',
      text: 'Revisa RFC sueltos o a todos tus clientes y proveedores de una vez. Hazlo antes de deducir la factura de un proveedor nuevo o de emitir a un cliente nuevo.'
    },
    {
      tab: 'descargar', target: 'ayuda', side: 'bottom',
      title: 'Vuelve cuando quieras',
      text: 'Repite esta guía desde este botón cuando la necesites.'
    }
  ];

  function storageKey(usuario) {
    return 'csat-tour:' + TOUR_VERSION + ':' + (usuario || 'anon') + ':completed';
  }

  function getStorage(storage) {
    if (storage) return storage;
    try { return root.localStorage; } catch (e) { return null; }
  }

  function isCompleted(usuario, storage) {
    var s = getStorage(storage);
    if (!s) return false;
    try { return s.getItem(storageKey(usuario)) === '1'; } catch (e) { return false; }
  }

  function markCompleted(usuario, storage) {
    var s = getStorage(storage);
    if (!s) return false;
    try { s.setItem(storageKey(usuario), '1'); return true; } catch (e) { return false; }
  }

  function isVisible(el) {
    if (!el || el.hidden || el.closest('[hidden]')) return false;
    var r = el.getBoundingClientRect();
    return r.width > 0 && r.height > 0;
  }

  /*
   * Pasos para driver.js. `abrir(tab)` cambia de pestaña; se llama al
   * resaltar cada paso (driver evalúa `element` en ese momento).
   */
  function buildSteps(raiz, abrir) {
    return PASOS.map(function (p) {
      return {
        element: function () {
          if (abrir) abrir(p.tab);
          var el = raiz.querySelector('[data-tour="' + p.target + '"]');
          return isVisible(el) ? el : undefined; // sin elemento: popover centrado
        },
        popover: { title: p.title, description: p.text, side: p.side, align: 'start' }
      };
    });
  }

  function getDriverFactory() {
    return root && root.driver && root.driver.js && root.driver.js.driver;
  }

  function start(raiz) {
    var driverFactory = getDriverFactory();
    var centro = root.CentroSAT;
    if (!raiz || typeof driverFactory !== 'function' || !centro) return false;

    var usuario = raiz.getAttribute('data-usuario');
    var tabInicial = centro.tabActual();
    var reduceMotion = root.matchMedia && root.matchMedia('(prefers-reduced-motion: reduce)').matches;
    var tour;

    raiz.classList.add('csat--tour');
    tour = driverFactory({
      animate: !reduceMotion,
      allowClose: true,
      allowKeyboardControl: true,
      disableActiveInteraction: true,
      overlayOpacity: 0.55,
      showProgress: true,
      progressText: '{{current}} de {{total}}',
      nextBtnText: 'Siguiente',
      prevBtnText: 'Anterior',
      doneBtnText: 'Entendido',
      popoverClass: 'csat-tour-popover',
      stagePadding: 6,
      stageRadius: 12,
      onPopoverRender: function (popover) {
        popover.closeButton.setAttribute('aria-label', 'Omitir guía');
        popover.closeButton.setAttribute('title', 'Omitir guía');
      },
      // Cerrar con X, Esc, clic fuera o Entendido: todo pasa por aquí.
      onDestroyStarted: function () {
        markCompleted(usuario);
        tour.destroy();
        raiz.classList.remove('csat--tour');
        centro.abrir(tabInicial);
      },
      steps: buildSteps(raiz, function (tab) {
        if (centro.tabActual() !== tab) centro.abrir(tab);
      })
    });
    tour.drive();
    return true;
  }

  function init() {
    var raiz = root.document.getElementById('csat');
    if (!raiz) return;

    var boton = raiz.querySelector('[data-csat-tour-start]');
    if (boton) boton.addEventListener('click', function () { start(raiz); });

    var forzar = false;
    try { forzar = new URLSearchParams(root.location.search).get('guia') === '1'; } catch (e) { forzar = false; }

    if (forzar || !isCompleted(raiz.getAttribute('data-usuario'))) {
      // Deja que la cola pinte su primera carga antes de medir.
      root.setTimeout(function () { start(raiz); }, 800);
    }
  }

  if (root.document && typeof root.document.addEventListener === 'function') {
    if (root.document.readyState === 'loading') root.document.addEventListener('DOMContentLoaded', init);
    else init();
  }

  return {
    TOUR_VERSION: TOUR_VERSION,
    PASOS: PASOS,
    storageKey: storageKey,
    isCompleted: isCompleted,
    markCompleted: markCompleted,
    buildSteps: buildSteps,
    start: start
  };
});

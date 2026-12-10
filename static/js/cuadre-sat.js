/* Cuadre con el SAT: mientras la simulación o aplicación corre, consulta su
 * estado y recarga la página al terminar. */
(function () {
  'use strict';
  var pagina = document.querySelector('[data-cuadre-estado]');
  if (!pagina || pagina.getAttribute('data-en-curso') !== '1') return;
  var url = pagina.getAttribute('data-cuadre-estado');
  var avance = pagina.querySelector('[data-cuadre-avance]');
  var espera = 2500;

  function consultar() {
    fetch(url, { credentials: 'same-origin', headers: { Accept: 'application/json' } })
      .then(function (r) { return r.ok ? r.json() : Promise.reject(r.status); })
      .then(function (datos) {
        if (!datos.en_curso) {
          window.location.reload();
          return;
        }
        if (avance && datos.procesados) {
          avance.textContent = datos.procesados + ' de ' + datos.total;
        }
        setTimeout(consultar, espera);
      })
      .catch(function () {
        espera = Math.min(espera * 2, 30000);
        setTimeout(consultar, espera);
      });
  }
  setTimeout(consultar, espera);
})();

/*
 * Indicador global de descargas del SAT. Vive en todas las pantallas del admin
 * (excepto el Centro SAT, que tiene su propia cola): muestra cuántas descargas
 * siguen en curso y avisa cuando el SAT las entrega. Solo consulta al servidor
 * mientras haya trabajo pendiente.
 */
(function () {
  'use strict';

  var script = document.currentScript;
  if (!script || document.getElementById('csat')) return;
  var URL_ESTADO = script.dataset.urlEstado;
  var URL_CENTRO = script.dataset.urlCentro;
  var SEGUIMIENTO = 'csat:seguimiento';
  var ESTACIONES = 5;
  var timer = null;
  var pill = null;

  function seguidas() { try { return JSON.parse(localStorage.getItem(SEGUIMIENTO) || '[]'); } catch (e) { return []; } }
  function guardar(ids) { try { localStorage.setItem(SEGUIMIENTO, JSON.stringify(ids.slice(-50))); } catch (e) { /* nada */ } }
  function esc(t) { var d = document.createElement('div'); d.textContent = t == null ? '' : String(t); return d.innerHTML; }

  function asegurarPill() {
    if (pill) return pill;
    pill = document.createElement('a');
    pill.className = 'sat-tray';
    pill.href = URL_CENTRO;
    pill.setAttribute('role', 'status');
    pill.innerHTML = '<span class="sat-tray__dot" aria-hidden="true"></span>' +
      '<span class="sat-tray__text"></span>' +
      '<span class="sat-tray__line" aria-hidden="true"><span></span></span>';
    document.body.appendChild(pill);
    return pill;
  }
  function ocultar() {
    if (!pill) return;
    pill.classList.add('is-leaving');
    var p = pill; pill = null;
    setTimeout(function () { p.remove(); }, 250);
  }

  function aviso(tono, titulo, texto) {
    var cont = document.querySelector('.sat-tray-toasts');
    if (!cont) {
      cont = document.createElement('div');
      cont.className = 'sat-tray-toasts';
      cont.setAttribute('aria-live', 'polite');
      document.body.appendChild(cont);
    }
    var el = document.createElement('div');
    el.className = 'sat-tray-toast sat-tray-toast--' + tono;
    el.setAttribute('role', tono === 'bad' ? 'alert' : 'status');
    var ico = { ok: 'fa-check', bad: 'fa-triangle-exclamation', info: 'fa-circle-info' }[tono];
    el.innerHTML = '<span class="sat-tray-toast__ico"><i class="fas ' + ico + '" aria-hidden="true"></i></span>' +
      '<div><strong>' + esc(titulo) + '</strong><p>' + esc(texto) + '</p>' +
      '<a href="' + URL_CENTRO + '?tab=' + (tono === 'ok' ? 'explorar' : 'descargar') + '">Abrir Centro SAT</a></div>' +
      '<button type="button" aria-label="Cerrar aviso"><i class="fas fa-xmark" aria-hidden="true"></i></button>';
    var cerrar = function () { el.classList.add('is-leaving'); setTimeout(function () { el.remove(); }, 230); };
    el.querySelector('button').addEventListener('click', cerrar);
    cont.appendChild(el);
    setTimeout(cerrar, 12000);
  }

  function procesar(r) {
    var seg = seguidas();
    var quedan = [];
    (r.solicitudes || []).forEach(function (s) { if (s.en_curso && seg.indexOf(s.id) === -1) seg.push(s.id); });
    seg.forEach(function (id) {
      var s = (r.solicitudes || []).filter(function (x) { return x.id === id; })[0];
      if (!s) { return; }
      if (s.en_curso || (s.estado === 'descargada' && !s.indexados)) { quedan.push(id); return; }
      if (s.estado === 'descargada') aviso('ok', 'El SAT entregó tus CFDI', s.tipo + ' · ' + s.periodo + ': ' + Number(s.indexados).toLocaleString('es-MX') + ' CFDI listos para revisar.');
      else if (s.estado === 'sin_datos') aviso('info', 'Sin CFDI en ese periodo', s.tipo + ' · ' + s.periodo + '.');
      else aviso('bad', 'Una descarga del SAT no se completó', s.mensaje || s.estado_texto);
    });
    guardar(quedan);

    var activas = (r.solicitudes || []).filter(function (s) { return s.en_curso || (s.estado === 'descargada' && !s.indexados); });
    if (!r.en_curso && !activas.length) { ocultar(); return false; }
    var p = asegurarPill();
    var masAvanzada = activas.reduce(function (m, s) { return Math.max(m, s.alcanzada); }, 0);
    p.querySelector('.sat-tray__text').innerHTML = '<strong>SAT</strong> · ' + r.en_curso + (r.en_curso === 1 ? ' descarga en curso' : ' descargas en curso');
    p.querySelector('.sat-tray__line span').style.transform = 'scaleX(' + Math.max(0.08, masAvanzada / (ESTACIONES - 1)) + ')';
    p.setAttribute('aria-label', 'Descargas del SAT en curso: ' + r.en_curso + '. Abrir Centro SAT.');
    return true;
  }

  function revisar() {
    clearTimeout(timer);
    if (document.hidden) { timer = setTimeout(revisar, 15000); return; }
    fetch(URL_ESTADO + '?limite=20', { credentials: 'same-origin', headers: { 'X-Requested-With': 'XMLHttpRequest' } })
      .then(function (res) { return (res.headers.get('content-type') || '').indexOf('json') !== -1 ? res.json() : null; })
      .then(function (r) {
        if (!r) return;
        if (procesar(r)) timer = setTimeout(revisar, 8000);
      })
      .catch(function () { if (seguidas().length) timer = setTimeout(revisar, 30000); });
  }

  // Solo pregunta si alguien siguió una descarga en este navegador o si la
  // página anterior mostró el indicador; así no hay tráfico en reposo.
  var pendiente = seguidas().length > 0;
  try { pendiente = pendiente || sessionStorage.getItem('csat:tray') === '1'; } catch (e) { /* nada */ }
  if (pendiente) revisar();
  window.addEventListener('storage', function (e) { if (e.key === SEGUIMIENTO && seguidas().length) revisar(); });
  window.addEventListener('pagehide', function () {
    try { sessionStorage.setItem('csat:tray', pill ? '1' : '0'); } catch (e) { /* nada */ }
  });
})();

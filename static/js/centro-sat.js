/*
 * Centro SAT — pestañas, solicitud al SAT, cola en vivo, explorador,
 * validación de estado y Lista 69-B. Sin dependencias.
 */
(function () {
  'use strict';

  var raiz = document.getElementById('csat');
  if (!raiz) return;

  var URL_ = {
    estado: raiz.dataset.urlEstado,
    solicitar: raiz.dataset.urlSolicitar,
    explorar: raiz.dataset.urlExplorar,
    exportar: raiz.dataset.urlExportar,
    importar: raiz.dataset.urlImportar,
    validar: raiz.dataset.urlValidar,
    lista69b: raiz.dataset.urlLista69b
  };
  var CSRF = (raiz.querySelector('input[name=csrfmiddlewaretoken]') || {}).value || '';
  var SEGUIMIENTO = 'csat:seguimiento';
  var reducido = window.matchMedia('(prefers-reduced-motion: reduce)').matches;

  // ── utilidades ──────────────────────────────────────────────────────
  function $(sel, ctx) { return (ctx || raiz).querySelector(sel); }
  function $$(sel, ctx) { return Array.prototype.slice.call((ctx || raiz).querySelectorAll(sel)); }
  function esc(t) {
    return String(t == null ? '' : t).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }
  function debounce(fn, ms) {
    var t; return function () { var a = arguments, s = this; clearTimeout(t); t = setTimeout(function () { fn.apply(s, a); }, ms); };
  }
  function hace(iso) {
    if (!iso) return '';
    var s = Math.max(0, Math.round((Date.now() - new Date(iso).getTime()) / 1000));
    if (s < 45) return 'hace un momento';
    var m = Math.round(s / 60);
    if (m < 60) return 'hace ' + m + ' min';
    var h = Math.round(m / 60);
    if (h < 24) return 'hace ' + h + ' h';
    var d = Math.round(h / 24);
    return 'hace ' + d + (d === 1 ? ' día' : ' días');
  }
  function numero(n) { return Number(n || 0).toLocaleString('es-MX'); }

  function pedir(url, opciones) {
    opciones = opciones || {};
    var cfg = { method: opciones.method || 'GET', credentials: 'same-origin', headers: { 'X-Requested-With': 'XMLHttpRequest' } };
    if (opciones.body) { cfg.body = opciones.body; cfg.headers['X-CSRFToken'] = CSRF; }
    return fetch(url, cfg).then(function (r) {
      var tipo = r.headers.get('content-type') || '';
      if (r.redirected && r.url.indexOf('/login') !== -1) throw new Error('Tu sesión expiró. Recarga la página para volver a entrar.');
      if (tipo.indexOf('application/json') === -1) {
        if (r.status === 403) throw new Error('No tienes permiso para esta acción.');
        throw new Error('El servidor respondió con un error (' + r.status + '). Intenta de nuevo en un momento.');
      }
      return r.json().then(function (data) { data._status = r.status; return data; });
    }, function () {
      throw new Error('Sin conexión con el servidor. Revisa tu red e intenta de nuevo.');
    });
  }

  function ocupado(el, si) {
    if (!el) return;
    el.classList.toggle('is-busy', !!si);
    el.setAttribute('aria-busy', si ? 'true' : 'false');
  }
  function boton(btn, si, texto) {
    if (!btn) return;
    btn.classList.toggle('is-loading', !!si);
    btn.disabled = !!si || btn.hasAttribute('data-bloqueado');
    var lbl = btn.querySelector('[data-submit-label]');
    if (lbl) {
      if (si) { lbl.dataset.original = lbl.dataset.original || lbl.textContent; lbl.textContent = texto || lbl.textContent; }
      else if (lbl.dataset.original) { lbl.textContent = lbl.dataset.original; }
    }
  }
  function limpiarErrores(form) {
    $$('[data-error]', form).forEach(function (p) { p.hidden = true; p.textContent = ''; });
    $$('[aria-invalid]', form).forEach(function (i) { i.removeAttribute('aria-invalid'); i.removeAttribute('aria-describedby'); });
  }
  function mostrarErrores(form, errores) {
    var primero = null;
    Object.keys(errores || {}).forEach(function (campo) {
      var p = $('[data-error="' + campo + '"]', form);
      if (p) { p.textContent = errores[campo]; p.hidden = false; p.id = p.id || ('err-' + form.id + '-' + campo); }
      var input = form.querySelector('[name="' + campo + '"]');
      if (input) {
        input.setAttribute('aria-invalid', 'true');
        if (p) input.setAttribute('aria-describedby', p.id);
        var det = input.closest('details'); if (det) det.open = true;
        primero = primero || input;
      }
    });
    if (primero) primero.focus();
  }

  // ── avisos ──────────────────────────────────────────────────────────
  var caja = $('[data-toasts]');
  function aviso(tono, titulo, texto, ms) {
    var ico = { ok: 'fa-check', bad: 'fa-triangle-exclamation', info: 'fa-circle-info' }[tono] || 'fa-circle-info';
    var el = document.createElement('div');
    el.className = 'csat-toast csat-toast--' + tono;
    el.setAttribute('role', tono === 'bad' ? 'alert' : 'status');
    el.innerHTML = '<span class="csat-toast-ico"><i class="fas ' + ico + '" aria-hidden="true"></i></span>' +
      '<div><strong>' + esc(titulo) + '</strong>' + (texto ? '<p>' + texto + '</p>' : '') + '</div>' +
      '<button type="button" aria-label="Cerrar aviso"><i class="fas fa-xmark" aria-hidden="true"></i></button>';
    var cerrar = function () {
      if (!el.parentNode) return;
      el.classList.add('is-leaving');
      setTimeout(function () { el.remove(); }, reducido ? 0 : 230);
    };
    el.querySelector('button').addEventListener('click', cerrar);
    caja.appendChild(el);
    setTimeout(cerrar, ms || 7000);
    return el;
  }

  // ── pestañas ────────────────────────────────────────────────────────
  var tabs = $$('[data-tab-btn]');
  var tinta = $('.csat-tabs-ink');
  var cargado = {};
  function moverTinta(btn) {
    if (!tinta || !btn) return;
    // Solo transform: la tinta mide 1px y se escala al ancho de la pestaña.
    tinta.style.transform = 'translateX(' + btn.offsetLeft + 'px) scaleX(' + btn.offsetWidth + ')';
  }
  function abrir(nombre, enfocar) {
    tabs.forEach(function (b) {
      var si = b.dataset.tabBtn === nombre;
      b.setAttribute('aria-selected', si ? 'true' : 'false');
      b.tabIndex = si ? 0 : -1;
      if (si) { moverTinta(b); if (enfocar) b.focus(); }
    });
    $$('[data-panel]').forEach(function (p) { p.hidden = p.dataset.panel !== nombre; });
    var url = new URL(window.location.href);
    url.searchParams.set('tab', nombre);
    history.replaceState(null, '', url);
    if (nombre === 'explorar' && !cargado.explorar) { cargado.explorar = true; explorar(); }
  }
  tabs.forEach(function (b, i) {
    b.addEventListener('click', function () { abrir(b.dataset.tabBtn); });
    b.addEventListener('keydown', function (e) {
      var d = { ArrowRight: 1, ArrowLeft: -1 }[e.key];
      if (e.key === 'Home') d = -i; if (e.key === 'End') d = tabs.length - 1 - i;
      if (d === undefined) return;
      e.preventDefault();
      abrir(tabs[(i + d + tabs.length) % tabs.length].dataset.tabBtn, true);
    });
  });
  raiz.addEventListener('click', function (e) {
    var go = e.target.closest('[data-go-tab]');
    if (go) { e.preventDefault(); abrir(go.dataset.goTab, true); }
  });
  window.addEventListener('resize', debounce(function () { moverTinta($('[data-tab-btn][aria-selected="true"]')); }, 120));

  // API mínima para la guía (centro-sat-tour.js).
  window.CentroSAT = {
    abrir: function (nombre) { abrir(nombre); },
    tabActual: function () {
      var b = $('[data-tab-btn][aria-selected="true"]');
      return b ? b.dataset.tabBtn : 'descargar';
    }
  };

  // ── formulario de solicitud ─────────────────────────────────────────
  var form = document.getElementById('csat-form');
  var contraparte = form.querySelector('[name=contraparte]');
  var rfcOculto = form.querySelector('[name=rfc_contraparte]');
  var RFC_RE = /^[A-ZÑ&]{3,4}\d{6}[A-Z0-9]{3}$/;
  var GENERICOS = ['XEXX010101000', 'XAXX010101000'];

  function valor(nombre) {
    var el = form.querySelector('[name="' + nombre + '"]:checked') || form.querySelector('[name="' + nombre + '"]');
    return el ? el.value : '';
  }
  function rfcDeContraparte() {
    var t = (contraparte.value || '').trim().toUpperCase();
    if (!t) return '';
    var partes = t.split('·');
    var ultimo = partes[partes.length - 1].trim();
    if (RFC_RE.test(ultimo)) return ultimo;
    return t.replace(/\s+/g, '');
  }
  function fechaBonita(iso) {
    if (!iso) return '…';
    var p = iso.split('-');
    var meses = ['ene', 'feb', 'mar', 'abr', 'may', 'jun', 'jul', 'ago', 'sep', 'oct', 'nov', 'dic'];
    return Number(p[2]) + ' ' + meses[Number(p[1]) - 1] + ' ' + p[0];
  }
  function actualizarFormulario() {
    var tipo = valor('tipo');
    var meta = valor('tipo_solicitud') === 'Metadata';
    var porUuid = valor('modo') === 'uuid';
    $$('[data-modo]', form).forEach(function (b) { b.hidden = b.dataset.modo !== (porUuid ? 'uuid' : 'periodo'); });
    $('[data-solo-metadata]', form).hidden = !meta;
    $('[data-label-contraparte]', form).textContent = tipo === 'emitidos' ? 'Cliente (receptor)' : 'Proveedor (emisor)';
    var rfc = rfcDeContraparte();
    rfcOculto.value = rfc;
    $('[data-hint-generico]', form).hidden = GENERICOS.indexOf(rfc) === -1;

    var desde = form.fecha_inicio.value, hasta = form.fecha_fin.value;
    $$('.csat-atajo', form).forEach(function (a) {
      a.setAttribute('aria-pressed', a.dataset.desde === desde && a.dataset.hasta === hasta ? 'true' : 'false');
    });

    var r = $('[data-resumen]', form);
    if (porUuid) {
      var u = form.uuid_buscado.value.trim();
      r.innerHTML = u ? 'Pediremos al SAT el ' + (meta ? 'registro' : 'XML') + ' del folio <strong class="csat-mono">' + esc(u.toUpperCase()) + '</strong>.' : '';
      return;
    }
    var comp = form.tipo_comprobante;
    var tipoTxt = comp.value ? comp.options[comp.selectedIndex].text.toLowerCase().replace(/\s*\(.*\)/, '') + 's' : 'CFDI';
    var quien = rfc ? (tipo === 'emitidos' ? ' a ' : ' de ') + '<strong>' + esc(contraparte.value.split('·')[0].trim() || rfc) + '</strong>' : '';
    var txt = (meta ? 'La lista de ' : 'Los XML de ') + 'tus <strong>' + esc(tipoTxt) + ' ' + (tipo === 'emitidos' ? 'emitidos' : 'recibidos') + '</strong>' + quien +
      ' del <strong>' + fechaBonita(desde) + '</strong> al <strong>' + fechaBonita(hasta) + '</strong>';
    if (form.complemento.value) txt += ', solo con ' + esc(form.complemento.options[form.complemento.selectedIndex].text);
    if (meta) {
      var est = form.estado_comprobante.value;
      txt += est === 'Todos' ? ', vigentes y cancelados' : (est === 'Cancelado' ? ', solo cancelados' : ', solo vigentes');
    }
    r.innerHTML = txt + '.';
  }
  $$('.csat-atajo', form).forEach(function (a) {
    a.addEventListener('click', function () {
      form.fecha_inicio.value = a.dataset.desde;
      form.fecha_fin.value = a.dataset.hasta;
      actualizarFormulario();
    });
  });
  form.addEventListener('input', actualizarFormulario);
  form.addEventListener('change', actualizarFormulario);
  // Periodo inicial: el mes en curso.
  var primero = $('.csat-atajo', form);
  if (primero) { form.fecha_inicio.value = primero.dataset.desde; form.fecha_fin.value = primero.dataset.hasta; }
  actualizarFormulario();

  var btnSolicitar = $('[data-submit]', form);
  if (btnSolicitar.disabled) btnSolicitar.setAttribute('data-bloqueado', '');

  form.addEventListener('submit', function (e) {
    e.preventDefault();
    if (btnSolicitar.disabled) return;
    limpiarErrores(form);
    actualizarFormulario();
    var rfc = rfcOculto.value;
    if (rfc && !RFC_RE.test(rfc)) {
      mostrarErrores(form, { rfc_contraparte: 'Elige un cliente de la lista o escribe un RFC válido (12 o 13 caracteres).' });
      contraparte.setAttribute('aria-invalid', 'true'); contraparte.focus();
      return;
    }
    var datos = new FormData(form);
    if (valor('modo') !== 'uuid') datos.delete('uuid_buscado');
    datos.delete('contraparte');
    ocupado(form, true);
    boton(btnSolicitar, true, 'Enviando…');
    pedir(URL_.solicitar, { method: 'POST', body: datos }).then(function (r) {
      if (!r.ok) {
        mostrarErrores(form, r.errores || { __all__: r.error || 'No se pudo crear la solicitud.' });
        if (r.solicitud) resaltar(r.solicitud);
        return;
      }
      seguir(r.solicitud.id);
      aviso('ok', 'Solicitud en cola', esc(r.mensaje), 6000);
      cola.unshift(r.solicitud);
      pintarCola(r.solicitud.id);
      programar(1500);
      if (valor('modo') === 'uuid') form.uuid_buscado.value = '';
    }).catch(function (err) {
      mostrarErrores(form, { __all__: err.message });
    }).then(function () {
      ocupado(form, false);
      boton(btnSolicitar, false);
    });
  });

  // ── cola en vivo ────────────────────────────────────────────────────
  var lista = $('[data-cola]');
  var cola = [];
  var temporizador = null;
  var ESTACIONES = ['Enviada', 'En el SAT', 'Lista', 'Descargada', 'Indexada'];

  function seguidas() { try { return JSON.parse(localStorage.getItem(SEGUIMIENTO) || '[]'); } catch (e) { return []; } }
  function guardarSeguidas(ids) { try { localStorage.setItem(SEGUIMIENTO, JSON.stringify(ids.slice(-50))); } catch (e) { /* sin almacenamiento */ } }
  function seguir(id) { var s = seguidas(); if (s.indexOf(id) === -1) { s.push(id); guardarSeguidas(s); } }

  function lineaHTML(s) {
    var avance = s.alcanzada / (ESTACIONES.length - 1);
    var clases = 'csat-linea' + (s.sello_tono === 'malo' ? ' is-failed' : '') + (!s.activa && s.sello ? ' is-stopped' : '');
    var html = '<div class="' + clases + '" style="--avance:' + avance + '" role="img" aria-label="Avance: ' +
      esc(ESTACIONES[s.alcanzada]) + (s.activa ? ' (en curso)' : '') + '">';
    ESTACIONES.forEach(function (nombre, i) {
      var c = 'csat-est';
      if (i < s.alcanzada) c += ' is-done';
      if (i === s.alcanzada) c += (s.activa ? ' is-current is-active' : (s.sello ? ' is-current' : ' is-final'));
      html += '<span class="' + c + '"><span class="csat-est-dot"></span><span class="csat-est-label">' + nombre + '</span></span>';
    });
    return html + '</div>';
  }
  var MESES = ['ene', 'feb', 'mar', 'abr', 'may', 'jun', 'jul', 'ago', 'sep', 'oct', 'nov', 'dic'];
  function fechaHTML(iso) {
    var p = iso.split('-');
    return '<time datetime="' + iso + '">' + p[2] + ' ' + MESES[Number(p[1]) - 1] + ' <small>' + p[0] + '</small></time>';
  }
  function rutaHTML(s) {
    if (!s.desde) return '<span>Un CFDI por folio fiscal</span>';
    if (s.desde === s.hasta) return fechaHTML(s.desde);
    return fechaHTML(s.desde) + '<span class="csat-ruta-flecha" aria-label="al">→</span>' + fechaHTML(s.hasta);
  }
  // El talón dice de un vistazo cómo terminó (o va) la solicitud.
  function tonoDe(s) {
    if (s.sello_tono === 'malo') return 'fallo';
    if (s.estado === 'sin_datos') return 'vacia';
    return s.activa || s.en_curso ? 'activa' : 'lista';
  }
  function talonHTML(s, tono) {
    var total = s.indexados || s.numero_cfdis;
    var dato, pie;
    if (tono === 'fallo') {
      dato = '<i class="fas fa-xmark" aria-hidden="true"></i>';
      pie = esc(s.sello);
    } else if (tono === 'vacia') {
      dato = '0';
      pie = 'sin CFDI';
    } else {
      dato = total ? numero(total) : '<span class="csat-puntos" aria-hidden="true"><i></i><i></i><i></i></span>';
      pie = tono === 'activa' ? 'en camino' : 'CFDI';
    }
    return '<div class="csat-talon"><span class="csat-talon-dato">' + dato + '</span><span class="csat-talon-pie">' + pie + '</span></div>';
  }
  function solicitudHTML(s, nueva) {
    var tono = tonoDe(s);
    var acciones = '';
    if (s.indexados) {
      acciones = '<div class="csat-sol-acciones">' +
        (s.es_metadata ? '' : '<button type="button" class="csat-accion csat-accion--fuerte" data-faltan-solicitud="' + s.id + '">Importar faltantes</button>') +
        '<button type="button" class="csat-accion" data-ver-solicitud="' + s.id + '">Ver CFDI</button>' +
        '</div>';
    }
    var cuando = s.en_curso && s.verificado ? 'Revisada ' + hace(s.verificado) : 'Creada ' + hace(s.creado);
    var msg = '';
    if (s.estado === 'sin_datos') {
      // El mensaje del SAT aquí suele ser "Solicitud Aceptada", que confunde.
      msg = '<p class="csat-sol-msg csat-sol-msg--info">El SAT no encontró comprobantes en esas fechas.</p>';
    } else if (s.mensaje && tono === 'fallo') {
      msg = '<p class="csat-sol-msg">' + esc(s.mensaje) + '</p>';
    }
    return '<li class="csat-sol csat-sol--' + tono + (nueva ? ' is-new' : '') + '" data-sol="' + s.id + '">' +
      talonHTML(s, tono) +
      '<div class="csat-boleta">' +
        '<div class="csat-sol-top"><span class="csat-sol-title"><span class="csat-sol-tipo">' + esc(s.tipo) + '</span> ' + esc(s.estado_texto) + '</span>' +
        '<span class="csat-sol-meta">' + esc(cuando) + '</span></div>' +
        '<div class="csat-ruta">' + rutaHTML(s) + '</div>' +
        (s.filtros ? '<div class="csat-sol-meta">' + esc(s.filtros) + '</div>' : '') +
        (tono === 'fallo' || tono === 'activa' ? lineaHTML(s) : '') +
        msg + acciones +
      '</div></li>';
  }
  function pintarCola(nuevaId) {
    lista.setAttribute('aria-busy', 'false');
    if (!cola.length) {
      lista.innerHTML = '<li class="csat-empty csat-empty--quiet"><i class="fas fa-satellite-dish" aria-hidden="true"></i>' +
        '<p><strong>Todavía no hay solicitudes.</strong></p><p>Elige un periodo a la izquierda y pide tus CFDI; el avance aparecerá aquí.</p></li>';
      return;
    }
    lista.innerHTML = cola.map(function (s) { return solicitudHTML(s, s.id === nuevaId); }).join('');
  }
  function resaltar(id) {
    var li = lista.querySelector('[data-sol="' + id + '"]');
    if (!li) return;
    li.classList.remove('is-new'); void li.offsetWidth; li.classList.add('is-new');
    li.scrollIntoView({ block: 'nearest', behavior: reducido ? 'auto' : 'smooth' });
  }

  var chip = $('[data-live-chip]');
  function avisarTerminadas(solicitudes) {
    var seg = seguidas();
    if (!seg.length) return;
    var quedan = [];
    seg.forEach(function (id) {
      var s = solicitudes.filter(function (x) { return x.id === id; })[0];
      if (!s) { quedan.push(id); return; }
      if (s.en_curso || (s.estado === 'descargada' && !s.indexados)) { quedan.push(id); return; }
      if (s.estado === 'descargada') {
        aviso('ok', 'El SAT entregó tus CFDI', esc(s.tipo + ' · ' + s.periodo) + ': ' + numero(s.indexados) + ' CFDI listos para revisar.', 9000);
        cargado.explorar = false;
      } else if (s.estado === 'sin_datos') {
        aviso('info', 'Sin CFDI en ese periodo', esc(s.tipo + ' · ' + s.periodo) + '. El SAT no encontró comprobantes con esos filtros.', 9000);
      } else {
        aviso('bad', 'La solicitud no se completó', esc(s.mensaje || s.estado_texto), 11000);
      }
    });
    guardarSeguidas(quedan);
  }
  function refrescar() {
    return pedir(URL_.estado).then(function (r) {
      cola = r.solicitudes || [];
      cola.filter(function (s) { return s.en_curso; }).forEach(function (s) { seguir(s.id); });
      avisarTerminadas(cola);
      pintarCola();
      chip.hidden = !r.en_curso;
      $('[data-live-count]', chip).textContent = r.en_curso;
      $('[data-live-label]', chip).textContent = r.en_curso === 1 ? 'descarga en curso' : 'descargas en curso';
      $('[data-worker]').hidden = !(r.en_curso && r.trabajando);
      $('[data-cola-sub]').textContent = r.en_curso
        ? (r.automatico ? 'Revisamos con el SAT cada pocos segundos; puedes cambiar de pantalla.' : 'El proceso automático está apagado: el cron del servidor revisará estas solicitudes.')
        : 'Sin descargas en curso. Las últimas solicitudes quedan aquí como historial.';
      var sinIndexar = cola.some(function (s) { return s.estado === 'descargada' && !s.indexados; });
      programar(r.en_curso || sinIndexar ? 5000 : 0);
    }).catch(function (err) {
      if (!cola.length) {
        lista.setAttribute('aria-busy', 'false');
        lista.innerHTML = '<li class="csat-empty csat-empty--quiet"><i class="fas fa-plug-circle-exclamation" aria-hidden="true"></i><p><strong>No pudimos leer la cola.</strong></p><p>' +
          esc(err.message) + ' <button type="button" class="csat-link-btn" data-reintentar-cola>Reintentar</button></p></li>';
      }
      programar(20000);
    });
  }
  function programar(ms) {
    clearTimeout(temporizador);
    if (ms) temporizador = setTimeout(function () { if (!document.hidden) refrescar(); else programar(ms); }, ms);
  }
  document.addEventListener('visibilitychange', function () { if (!document.hidden) refrescar(); });
  lista.addEventListener('click', function (e) {
    var ver = e.target.closest('[data-ver-solicitud]');
    var falt = e.target.closest('[data-faltan-solicitud]');
    if (e.target.closest('[data-reintentar-cola]')) { lista.setAttribute('aria-busy', 'true'); refrescar(); return; }
    if (!ver && !falt) return;
    var id = (ver || falt).dataset.verSolicitud || falt.dataset.faltanSolicitud;
    var f = filtros;
    f.reset();
    asegurarOpcion(f.solicitud, id);
    f.solicitud.value = id;
    if (falt) f.querySelector('[name=sistema][value=faltan]').checked = true;
    f.pagina.value = 1;
    cargado.explorar = true;
    abrir('explorar', true);
    explorar();
  });
  refrescar();

  // ── explorador ──────────────────────────────────────────────────────
  var filtros = document.getElementById('csat-filtros');
  var tabla = $('[data-explorar-tabla]');
  var barra = $('[data-explorar-progress]');
  var bulk = $('[data-bulk]');
  var seleccion = new Set();
  var peticion = 0;

  function asegurarOpcion(select, id) {
    if (!select.querySelector('option[value="' + id + '"]')) {
      var o = document.createElement('option'); o.value = id; o.textContent = 'Solicitud #' + id; select.appendChild(o);
    }
  }
  function parametros(extra) {
    var p = new URLSearchParams();
    new FormData(filtros).forEach(function (v, k) { if (v !== '') p.append(k, v); });
    Object.keys(extra || {}).forEach(function (k) { p.set(k, extra[k]); });
    return p;
  }
  function contarMas() {
    var n = $$('.csat-mas-grid [name]', filtros).filter(function (el) { return el.value; }).length;
    var c = $('[data-mas-count]', filtros);
    c.hidden = !n; c.textContent = n;
  }
  function explorar() {
    var id = ++peticion;
    ocupado(barra, true);
    tabla.setAttribute('aria-busy', 'true');
    contarMas();
    var p = parametros();
    $$('[data-exportar]').forEach(function (a) {
      var q = parametros({ formato: a.dataset.exportar }); q.delete('pagina');
      a.href = URL_.exportar + '?' + q.toString();
    });
    pedir(URL_.explorar + '?' + p.toString()).then(function (r) {
      if (id !== peticion) return;
      tabla.innerHTML = r.html;
      var chip = $('[data-r-cliente]');
      chip.hidden = !filtros.cliente.value;
      $('[data-r-cliente-nombre]').textContent = 'Cliente: ' + (r.cliente || 'no encontrado');
      $('[data-r-total]').textContent = numero(r.total) + (r.total === 1 ? ' CFDI' : ' CFDI');
      $('[data-r-montos]').innerHTML = Object.keys(r.totales || {}).map(function (m) {
        return '<span><b>$' + esc(r.totales[m]) + '</b> ' + esc(m) + '</span>';
      }).join('');
      var bf = $('[data-r-faltan]');
      var yaFiltrando = filtros.querySelector('[name=sistema]:checked').value === 'faltan';
      bf.hidden = !r.faltan || yaFiltrando;
      bf.innerHTML = '<i class="fas fa-circle-exclamation" aria-hidden="true"></i> ' + numero(r.faltan) + ' sin cargar al sistema';
      $$('[data-check]', tabla).forEach(function (c) {
        c.checked = seleccion.has(c.value);
        c.closest('tr').classList.toggle('is-selected', c.checked);
      });
      sincronizarTodos();
    }).catch(function (err) {
      if (id !== peticion) return;
      tabla.innerHTML = '<div class="csat-empty"><i class="fas fa-plug-circle-exclamation" aria-hidden="true"></i><p><strong>No pudimos cargar los CFDI.</strong></p><p>' +
        esc(err.message) + ' <button type="button" class="csat-link-btn" data-reintentar>Reintentar</button></p></div>';
    }).then(function () {
      if (id !== peticion) return;
      ocupado(barra, false);
      tabla.setAttribute('aria-busy', 'false');
    });
  }
  var explorarPronto = debounce(function () { filtros.pagina.value = 1; explorar(); }, 300);
  filtros.addEventListener('input', function (e) { if (e.target.matches('input[type=search], input[type=number]')) explorarPronto(); });
  filtros.addEventListener('change', function (e) {
    if (e.target.matches('input[type=search], input[type=number]')) return;
    filtros.pagina.value = 1; explorar();
  });
  filtros.addEventListener('submit', function (e) { e.preventDefault(); filtros.pagina.value = 1; explorar(); });

  function limpiar() {
    filtros.reset();
    // Un hidden no vuelve a vacío con reset() si se le asignó valor por JS.
    filtros.cliente.value = '';
    filtros.orden.value = '-fecha';
    filtros.pagina.value = 1;
    explorar();
  }
  raiz.addEventListener('click', function (e) {
    if (e.target.closest('[data-limpiar]')) { limpiar(); return; }
    if (e.target.closest('[data-r-cliente]')) {
      filtros.cliente.value = '';
      filtros.pagina.value = 1; explorar(); return;
    }
    if (e.target.closest('[data-reintentar]')) { explorar(); return; }
    if (e.target.closest('[data-r-faltan]')) {
      filtros.querySelector('[name=sistema][value=faltan]').checked = true;
      filtros.pagina.value = 1; explorar(); return;
    }
  });

  tabla.addEventListener('click', function (e) {
    var orden = e.target.closest('[data-orden]');
    if (orden) {
      var campo = orden.dataset.orden;
      filtros.orden.value = filtros.orden.value === '-' + campo ? campo : '-' + campo;
      filtros.pagina.value = 1; explorar(); return;
    }
    var pag = e.target.closest('[data-pagina]');
    if (pag && pag.dataset.pagina) {
      filtros.pagina.value = pag.dataset.pagina; explorar();
      filtros.scrollIntoView({ block: 'start', behavior: reducido ? 'auto' : 'smooth' });
      return;
    }
    var copiar = e.target.closest('[data-copiar]');
    if (copiar) {
      var texto = copiar.dataset.copiar;
      (navigator.clipboard ? navigator.clipboard.writeText(texto) : Promise.reject()).then(function () {
        aviso('ok', 'Folio fiscal copiado', '<span class="csat-mono">' + esc(texto) + '</span>', 3500);
      }, function () { window.prompt('Copia el folio fiscal:', texto); });
      return;
    }
    var val = e.target.closest('[data-validar-uuid]');
    if (val) {
      formValidar.uuid.value = val.dataset.validarUuid;
      ['rfc_emisor', 'rfc_receptor', 'total'].forEach(function (n) { formValidar[n].value = ''; });
      abrir('validar', true);
      validar();
    }
  });
  tabla.addEventListener('change', function (e) {
    if (e.target.matches('[data-check-todos]')) {
      $$('[data-check]', tabla).forEach(function (c) { c.checked = e.target.checked; marcar(c); });
    } else if (e.target.matches('[data-check]')) {
      marcar(e.target);
      sincronizarTodos();
    }
    pintarBulk();
  });
  function marcar(c) {
    if (c.checked) seleccion.add(c.value); else seleccion.delete(c.value);
    c.closest('tr').classList.toggle('is-selected', c.checked);
  }
  function sincronizarTodos() {
    var todos = $('[data-check-todos]', tabla);
    if (!todos) return;
    var cs = $$('[data-check]', tabla);
    var n = cs.filter(function (c) { return c.checked; }).length;
    todos.checked = cs.length > 0 && n === cs.length;
    todos.indeterminate = n > 0 && n < cs.length;
    pintarBulk();
  }
  function pintarBulk() {
    bulk.hidden = !seleccion.size;
    $('[data-bulk-n]').textContent = numero(seleccion.size);
  }
  $('[data-bulk-limpiar]').addEventListener('click', function () {
    seleccion.clear();
    $$('[data-check]', tabla).forEach(function (c) { c.checked = false; c.closest('tr').classList.remove('is-selected'); });
    sincronizarTodos();
  });
  $('[data-bulk-zip]').addEventListener('click', function () {
    var q = new URLSearchParams({ formato: 'zip' });
    seleccion.forEach(function (id) { q.append('id', id); });
    window.location.href = URL_.exportar + '?' + q.toString();
  });
  var btnImportar = $('[data-bulk-importar]');
  btnImportar.addEventListener('click', function () {
    var datos = new FormData();
    seleccion.forEach(function (id) { datos.append('id', id); });
    boton(btnImportar, true);
    pedir(URL_.importar, { method: 'POST', body: datos }).then(function (r) {
      if (!r.ok) { aviso('bad', 'No se pudo preparar la importación', esc(r.error || '')); return; }
      aviso('info', 'Abriendo la revisión', numero(r.total) + ' CFDI pasarán por la revisión previa antes de guardarse.', 4000);
      window.location.href = r.url;
    }).catch(function (err) { aviso('bad', 'No se pudo preparar la importación', esc(err.message)); })
      .then(function () { boton(btnImportar, false); });
  });

  // ── validar estado ──────────────────────────────────────────────────
  var formValidar = document.getElementById('csat-validar');
  var resValidar = $('[data-validar-resultado]');
  var historial = $('[data-validar-historial]');
  var HIST = 'csat:validaciones';
  function pintarHistorial() {
    var h = [];
    try { h = JSON.parse(sessionStorage.getItem(HIST) || '[]'); } catch (e) { h = []; }
    historial.innerHTML = h.map(function (x) {
      var tono = x.estado === 'Vigente' ? 'ok' : (x.estado === 'Cancelado' ? 'bad' : 'neutral');
      return '<li><button type="button" class="csat-link-btn csat-mono" data-revalidar="' + esc(x.uuid) + '">' + esc(x.uuid.slice(0, 13)) + '…</button>' +
        '<span class="csat-pill csat-pill--' + tono + '">' + esc(x.estado) + '</span></li>';
    }).join('');
  }
  historial.addEventListener('click', function (e) {
    var b = e.target.closest('[data-revalidar]');
    if (!b) return;
    formValidar.uuid.value = b.dataset.revalidar;
    validar();
  });
  function veredicto(r) {
    var malo = r.estado === 'Cancelado' || /definitivo|presunto/i.test(r.efos || '');
    var tono = r.estado === 'Vigente' && !malo ? 'ok' : (r.estado === 'Cancelado' ? 'bad' : 'warn');
    var ico = { ok: 'fa-circle-check', bad: 'fa-ban', warn: 'fa-circle-question' }[tono];
    var sub = {
      ok: 'El SAT lo reporta vigente.',
      bad: 'El SAT lo reporta cancelado; no debe registrarse como venta ni deducirse.',
      warn: r.estado === 'No Encontrado' ? 'El SAT no encontró un CFDI con esos datos; revisa RFC y total.' : 'Revisa el detalle.'
    }[tono];
    var origen = { descargados: 'datos tomados de lo descargado del SAT', sistema: 'datos tomados del sistema', captura: 'datos capturados' }[r.origen] || '';
    return '<div class="csat-res">' +
      '<div class="csat-veredicto csat-veredicto--' + tono + '"><span class="csat-veredicto-ico"><i class="fas ' + ico + '" aria-hidden="true"></i></span>' +
      '<div><strong>' + esc(r.estado) + '</strong><span>' + sub + '</span></div></div>' +
      '<dl class="csat-datos">' +
      '<dt>Folio fiscal</dt><dd class="csat-mono">' + esc(r.uuid) + '</dd>' +
      '<dt>Emisor</dt><dd class="csat-mono">' + esc(r.rfc_emisor) + '</dd>' +
      '<dt>Receptor</dt><dd class="csat-mono">' + esc(r.rfc_receptor) + '</dd>' +
      '<dt>Total</dt><dd>$' + esc(r.total) + '</dd>' +
      (r.codigo ? '<dt>Respuesta</dt><dd>' + esc(r.codigo) + '</dd>' : '') +
      (r.cancelable ? '<dt>¿Cancelable?</dt><dd>' + esc(r.cancelable) + '</dd>' : '') +
      (r.estatus_cancelacion ? '<dt>Cancelación</dt><dd>' + esc(r.estatus_cancelacion) + '</dd>' : '') +
      (r.efos ? '<dt>EFOS (69-B)</dt><dd>' + esc(r.efos) + '</dd>' : '') +
      '<dt>En el sistema</dt><dd>' + (r.en_sistema ? 'Sí, ya está registrado' : 'No') + '</dd>' +
      '<dt>Consultado</dt><dd>' + new Date(r.consultado).toLocaleString('es-MX') + (origen ? ' · ' + origen : '') + '</dd>' +
      '</dl></div>';
  }
  function validar() {
    limpiarErrores(formValidar);
    var btn = $('[data-submit]', formValidar);
    ocupado(formValidar, true);
    boton(btn, true, 'Consultando al SAT…');
    resValidar.innerHTML = '<div class="csat-res" aria-hidden="true"><span class="csat-skel csat-skel--title"></span><span class="csat-skel csat-skel--line"></span><span class="csat-skel csat-skel--line"></span></div>';
    pedir(URL_.validar, { method: 'POST', body: new FormData(formValidar) }).then(function (r) {
      if (!r.ok) {
        mostrarErrores(formValidar, r.errores || { __all__: r.error });
        resValidar.innerHTML = r.aviso
          ? '<div class="csat-empty csat-empty--quiet"><i class="fas fa-keyboard" aria-hidden="true"></i><p>' + esc(r.aviso) + '</p></div>'
          : '';
        return;
      }
      resValidar.innerHTML = veredicto(r);
      var h = [];
      try { h = JSON.parse(sessionStorage.getItem(HIST) || '[]'); } catch (e) { h = []; }
      h = [{ uuid: r.uuid, estado: r.estado }].concat(h.filter(function (x) { return x.uuid !== r.uuid; })).slice(0, 6);
      try { sessionStorage.setItem(HIST, JSON.stringify(h)); } catch (e) { /* sin almacenamiento */ }
      pintarHistorial();
    }).catch(function (err) {
      resValidar.innerHTML = '';
      mostrarErrores(formValidar, { __all__: err.message });
    }).then(function () {
      ocupado(formValidar, false);
      boton(btn, false);
    });
  }
  formValidar.addEventListener('submit', function (e) { e.preventDefault(); validar(); });
  formValidar.uuid.addEventListener('paste', function () {
    setTimeout(function () { formValidar.uuid.value = formValidar.uuid.value.trim().toUpperCase(); }, 0);
  });
  pintarHistorial();

  // ── Lista 69-B ──────────────────────────────────────────────────────
  var form69 = document.getElementById('csat-69b');
  var res69 = $('[data-69b-resultado]');
  var btnTodos = $('[data-69b-todos]', form69);
  function situacionTono(s) {
    if (!s) return 'ok';
    if (/definitivo/i.test(s)) return 'bad';
    if (/presunto/i.test(s)) return 'warn';
    return 'neutral';
  }
  function revisar69(alcance, btn) {
    limpiarErrores(form69);
    var datos = new FormData(form69);
    datos.set('alcance', alcance);
    ocupado(form69, true);
    boton(btn, true, alcance === 'contrapartes' ? 'Revisando…' : 'Revisando…');
    res69.innerHTML = '<div class="csat-res" aria-hidden="true"><span class="csat-skel csat-skel--title"></span><span class="csat-skel csat-skel--line"></span><span class="csat-skel csat-skel--line"></span><span class="csat-skel csat-skel--line"></span></div>';
    pedir(URL_.lista69b, { method: 'POST', body: datos }).then(function (r) {
      if (!r.ok) { res69.innerHTML = ''; mostrarErrores(form69, r.errores || { __all__: r.error }); return; }
      $('[data-69b-fecha]').textContent = r.actualizada ? 'Lista del SAT descargada ' + hace(r.actualizada) + '.' : '';
      var limpio = !r.en_lista;
      var html = '<div class="csat-res"><div class="csat-veredicto csat-veredicto--' + (limpio ? 'ok' : 'bad') + '">' +
        '<span class="csat-veredicto-ico"><i class="fas ' + (limpio ? 'fa-shield-halved' : 'fa-user-xmark') + '" aria-hidden="true"></i></span>' +
        '<div><strong>' + (limpio ? 'Ninguno en la lista' : numero(r.en_lista) + (r.en_lista === 1 ? ' RFC en la lista' : ' RFC en la lista')) + '</strong>' +
        '<span>' + numero(r.revisados) + ' RFC revisados contra la lista 69-B del SAT.</span></div></div>' +
        '<ul class="csat-69b-lista">';
      r.resultados.forEach(function (f) {
        var tono = situacionTono(f.situacion);
        html += '<li><span><span class="csat-mono csat-strong">' + esc(f.rfc) + '</span>' +
          '<span class="csat-sub-cell">' + esc(f.nombre_sistema || f.nombre || '') + '</span></span>' +
          '<span class="csat-pill csat-pill--' + tono + '">' + (f.situacion ? esc(f.situacion) : 'No aparece') + '</span></li>';
      });
      res69.innerHTML = html + '</ul></div>';
    }).catch(function (err) {
      res69.innerHTML = '';
      mostrarErrores(form69, { __all__: err.message });
    }).then(function () {
      ocupado(form69, false);
      boton(btn, false);
    });
  }
  form69.addEventListener('submit', function (e) { e.preventDefault(); revisar69('lista', $('[data-submit]', form69)); });
  btnTodos.addEventListener('click', function () { revisar69('contrapartes', btnTodos); });

  // ── arranque ────────────────────────────────────────────────────────
  // Enlaces desde otras pantallas (p. ej. la conciliación) llegan con filtros
  // en la URL: ?tab=explorar&sistema=faltan&cliente=3&desde=…&hasta=…
  (function filtrosDesdeUrl() {
    var p = new URLSearchParams(window.location.search);
    ['q', 'cliente', 'desde', 'hasta', 'tipo_descarga', 'subtipo', 'moneda'].forEach(function (k) {
      var campo = filtros.elements[k];
      if (p.get(k) && campo && !(campo instanceof RadioNodeList)) campo.value = p.get(k);
    });
    var sistema = filtros.querySelector('[name=sistema][value="' + (p.get('sistema') || '').replace(/[^a-z]/g, '') + '"]');
    if (p.get('sistema') && sistema) sistema.checked = true;
  })();
  abrir(raiz.dataset.tab || 'descargar');
  window.addEventListener('load', function () { moverTinta($('[data-tab-btn][aria-selected="true"]')); });
})();

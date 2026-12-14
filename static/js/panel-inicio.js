/*
 * Panel de inicio del admin (templates/admin/index.html).
 *
 * La página llega al instante con skeletons; aquí se piden las cifras
 * (fragmento HTML de app.views.panel_datos_view), se insertan y se dibujan
 * las gráficas con los colores del tema activo. Al cambiar el tema
 * (atributo data-theme en <html>) las gráficas se vuelven a pintar.
 */
(function () {
  'use strict';

  var raiz = document.getElementById('tw-dashboard');
  if (!raiz) return;

  var destino = document.getElementById('panelDatos');
  var estado = document.getElementById('panelActualizado');
  var botonRecargar = document.getElementById('panelRecargar');
  var url = raiz.getAttribute('data-url');
  var graficas = [];
  var series = null;
  var generado = null;
  var cargando = false;
  var esqueletoHTML = destino.innerHTML;

  /* ── Saludo y fecha ─────────────────────────────────────────────── */
  (function () {
    var h = new Date().getHours();
    var g = document.getElementById('dashGreeting');
    if (g) g.textContent = h < 12 ? 'Buenos días' : h < 19 ? 'Buenas tardes' : 'Buenas noches';
    var dt = document.getElementById('dashDateTime');
    if (dt) {
      dt.textContent = new Intl.DateTimeFormat('es-MX', {
        weekday: 'long', day: 'numeric', month: 'long', year: 'numeric'
      }).format(new Date());
    }
  })();

  /* ── Colores desde los tokens del tema ──────────────────────────── */
  function tokens() {
    var cs = getComputedStyle(document.documentElement);
    var v = function (n, f) { return (cs.getPropertyValue(n) || '').trim() || f; };
    return {
      ventas: v('--panel-serie-ventas', '#2f4550'),
      egresos: v('--panel-serie-egresos', '#9ac5c3'),
      balance: v('--panel-serie-balance', '#4b7260'),
      riesgo: v('--estado-riesgo', '#a4473f'),
      info: v('--estado-info', '#4d6572'),
      texto: v('--text-primary', '#000'),
      tenue: v('--text-muted', '#586f7c'),
      borde: v('--border-default', '#d8dce6'),
      tarjeta: v('--surface-card', '#fff')
    };
  }

  var moneda = new Intl.NumberFormat('es-MX', { style: 'currency', currency: 'MXN', maximumFractionDigits: 0 });
  function compacto(n) {
    var a = Math.abs(n), s = n < 0 ? '−$' : '$';
    if (a >= 1e6) return s + (a / 1e6).toFixed(a >= 1e7 ? 0 : 1) + ' M';
    if (a >= 1e3) return s + Math.round(a / 1e3) + ' k';
    return s + Math.round(a);
  }
  var sinMovimiento = window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;

  /* ── Gráficas ───────────────────────────────────────────────────── */
  function destruir() {
    graficas.forEach(function (c) { c.destroy(); });
    graficas = [];
  }

  function dibujar() {
    if (!series || typeof window.Chart === 'undefined') return;
    destruir();
    var t = tokens();
    var C = window.Chart;
    C.defaults.font.family = "'Inter','Segoe UI',system-ui,sans-serif";
    C.defaults.font.size = 11;
    C.defaults.color = t.tenue;

    var tooltip = {
      backgroundColor: t.tarjeta, titleColor: t.texto, bodyColor: t.texto,
      borderColor: t.borde, borderWidth: 1, padding: 10, boxPadding: 4,
      usePointStyle: true,
      callbacks: { label: function (ctx) { return ' ' + ctx.dataset.label + ': ' + moneda.format(ctx.raw); } }
    };

    var flujo = document.getElementById('panelFlujo');
    if (flujo) {
      var egresos = series.gastos.map(function (g, i) { return g + (series.compras[i] || 0); });
      var balance = series.ventas.map(function (v, i) { return v - egresos[i]; });
      graficas.push(new C(flujo, {
        data: {
          labels: series.meses,
          datasets: [
            { type: 'line', label: 'Balance', data: balance, order: 0,
              borderColor: t.balance, backgroundColor: t.balance, borderWidth: 2, tension: 0.3,
              pointRadius: 3, pointHoverRadius: 5,
              pointBackgroundColor: balance.map(function (b) { return b < 0 ? t.riesgo : t.balance; }),
              pointBorderColor: t.tarjeta },
            { type: 'bar', label: 'Ventas', data: series.ventas, order: 1,
              backgroundColor: t.ventas, borderRadius: 4, maxBarThickness: 28 },
            { type: 'bar', label: 'Egresos', data: egresos, order: 1,
              backgroundColor: t.egresos, borderRadius: 4, maxBarThickness: 28 }
          ]
        },
        options: {
          responsive: true, maintainAspectRatio: false,
          animation: sinMovimiento ? false : { duration: 450 },
          interaction: { mode: 'index', intersect: false },
          plugins: { legend: { display: false }, tooltip: tooltip },
          scales: {
            y: { grid: { color: t.borde, drawBorder: false }, ticks: { callback: compacto, maxTicksLimit: 6 } },
            x: { grid: { display: false } }
          }
        }
      }));
    }

    var dona = document.getElementById('panelCartera');
    if (dona) {
      graficas.push(new C(dona, {
        type: 'doughnut',
        data: {
          labels: ['Vigente', 'Vencida'],
          datasets: [{ label: 'Cartera', data: [series.vigente, series.vencida],
            backgroundColor: [t.info, t.riesgo], borderColor: t.tarjeta, borderWidth: 3, hoverOffset: 4 }]
        },
        options: {
          responsive: true, maintainAspectRatio: false, cutout: '72%',
          animation: sinMovimiento ? false : { duration: 450 },
          plugins: { legend: { display: false },
            tooltip: Object.assign({}, tooltip, { callbacks: { label: function (ctx) { return ' ' + ctx.label + ': ' + moneda.format(ctx.raw); } } }) }
        }
      }));
    }
  }

  /* ── «Actualizado hace…» ────────────────────────────────────────── */
  var relativo = new Intl.RelativeTimeFormat('es-MX', { numeric: 'auto' });
  function pintarEstado() {
    if (!generado || cargando) return;
    var min = Math.round((Date.now() - generado.getTime()) / 60000);
    estado.textContent = min < 1 ? 'Actualizado hace un momento' : 'Actualizado ' + relativo.format(-min, 'minute');
  }
  setInterval(pintarEstado, 30000);

  /* ── Carga del fragmento ────────────────────────────────────────── */
  function cargar() {
    if (cargando) return;
    cargando = true;
    destino.setAttribute('aria-busy', 'true');
    botonRecargar.disabled = true;
    botonRecargar.classList.add('is-cargando');
    estado.textContent = 'Cargando cifras…';
    if (series) { destruir(); destino.innerHTML = esqueletoHTML; }

    fetch(url, { headers: { 'X-Requested-With': 'XMLHttpRequest' }, credentials: 'same-origin' })
      .then(function (r) {
        if (!r.ok) throw new Error('HTTP ' + r.status);
        return r.text();
      })
      .then(function (html) {
        destino.innerHTML = html;
        var datos = destino.querySelector('#panelSeries');
        series = datos ? JSON.parse(datos.textContent) : null;
        var raizDatos = destino.querySelector('.panel-datos');
        generado = raizDatos ? new Date(raizDatos.getAttribute('data-generado')) : new Date();
        if (raizDatos && !sinMovimiento) raizDatos.classList.add('panel-datos--entra');
        cargando = false;
        pintarEstado();
        dibujar();
      })
      .catch(function () {
        cargando = false;
        destino.innerHTML = document.getElementById('panelError').innerHTML;
        estado.textContent = 'Sin conexión con el servidor';
      })
      .then(function () {
        destino.setAttribute('aria-busy', 'false');
        botonRecargar.disabled = false;
        botonRecargar.classList.remove('is-cargando');
      });
  }

  botonRecargar.addEventListener('click', cargar);
  destino.addEventListener('click', function (e) {
    if (e.target.closest('[data-panel-reintentar]')) cargar();
  });

  /* Tema: repinta las gráficas con los tokens nuevos. */
  new MutationObserver(function () { window.requestAnimationFrame(dibujar); })
    .observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme'] });

  /* Chart.js se carga con defer antes que este archivo; por si acaso se espera a load. */
  if (window.Chart) cargar();
  else window.addEventListener('load', cargar);
})();

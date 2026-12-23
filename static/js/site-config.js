/*
 * Ajustes del sitio: zonas para soltar archivos y vista previa en vivo.
 * La vista previa del logo muestra el archivo tal cual; el recorte y el
 * fondo transparente se aplican en el servidor al guardar.
 */
(function () {
  'use strict';

  function init() {
    var root = document.querySelector('.ajs');
    if (!root) return;

    var defaultLogin = root.getAttribute('data-default-login') || '';
    var objectUrls = {};

    function localUrl(key, file) {
      if (objectUrls[key]) URL.revokeObjectURL(objectUrls[key]);
      objectUrls[key] = file ? URL.createObjectURL(file) : '';
      return objectUrls[key];
    }

    function cssUrl(url) {
      /* encodeURIComponent no codifica ' ( ): se hace a mano. */
      return "url('" + String(url).replace(/['"()\\\s<>]/g, function (c) {
        return '%' + ('0' + c.charCodeAt(0).toString(16)).slice(-2);
      }) + "')";
    }

    var logoImg = root.querySelector('[data-preview-img="logo"]');
    var logoInicial = logoImg ? logoImg.getAttribute('src') : '';
    var loginBox = root.querySelector('[data-preview-bg="login"]');
    var loginImagen = loginBox ? loginBox.getAttribute('data-imagen') : '';
    var urlInput = root.querySelector('input[name="login_background_url"]');
    var loginFile = root.querySelector('[data-preview-input="login"]');
    var loginClear = root.querySelector('[data-clear="login"]');

    /* Misma prioridad que SiteConfiguration.login_background_css_url:
       archivo nuevo > imagen subida (si no se quita) > URL https > fondo por defecto. */
    function refreshLogin() {
      if (!loginBox) return;
      var file = loginFile && loginFile.files && loginFile.files[0];
      var url = '';
      if (file) {
        url = localUrl('login', file);
      } else if (loginImagen && !(loginClear && loginClear.checked)) {
        url = loginImagen;
      } else if (urlInput && /^https:\/\//i.test(urlInput.value.trim())) {
        url = urlInput.value.trim();
      }
      loginBox.style.setProperty('--ajs-login-bg', cssUrl(url || defaultLogin));
    }

    Array.prototype.forEach.call(root.querySelectorAll('[data-drop]'), function (zone) {
      var input = zone.querySelector('input[type="file"]');
      var badge = zone.querySelector('[data-drop-file]');
      var key = input.getAttribute('data-preview-input');

      function onChange() {
        var file = input.files && input.files[0];
        badge.hidden = !file;
        badge.textContent = file ? file.name : '';
        if (key === 'logo' && logoImg) {
          logoImg.src = file ? localUrl('logo', file) : logoInicial;
        }
        if (key === 'login') refreshLogin();
      }
      input.addEventListener('change', onChange);

      ['dragenter', 'dragover'].forEach(function (type) {
        zone.addEventListener(type, function (e) {
          e.preventDefault();
          zone.classList.add('is-over');
        });
      });
      ['dragleave', 'dragend', 'drop'].forEach(function (type) {
        zone.addEventListener(type, function () { zone.classList.remove('is-over'); });
      });
      zone.addEventListener('drop', function (e) {
        e.preventDefault();
        var files = e.dataTransfer && e.dataTransfer.files;
        if (!files || !files.length || !/^image\//.test(files[0].type)) return;
        var dt = new DataTransfer();
        dt.items.add(files[0]);
        input.files = dt.files;
        onChange();
      });
    });

    var logoClear = root.querySelector('[data-clear="logo"]');
    if (logoClear && logoImg) {
      logoClear.addEventListener('change', function () {
        var hayNuevo = root.querySelector('[data-preview-input="logo"]').files.length;
        if (!hayNuevo) logoImg.style.opacity = logoClear.checked ? '0.25' : '';
      });
    }
    if (loginClear) loginClear.addEventListener('change', refreshLogin);
    if (urlInput) urlInput.addEventListener('input', refreshLogin);
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();

"""Exige verificación en dos pasos (OTP) a toda sesión autenticada.

``CustomAdminSite`` (con ``AdminSiteOTPRequiredMixin``) nunca se conectó a las
URLs: el admin usa ``admin.site`` y las vistas propias solo exigen
``login_required``. Sin este middleware, un usuario que aún no configuró su
dispositivo inicia sesión solo con contraseña y entra a todo el sistema.

Reglas:
- Usuario anónimo o ya verificado → sin cambios.
- Rutas del flujo de 2FA, idioma, estáticos y logout → permitidas.
- Petición AJAX/JSON → 403 JSON (no se redirige un fetch).
- Usuario con dispositivo pero sesión sin verificar → cierra sesión y vuelve al
  login de two_factor para capturar el código.
- Usuario sin dispositivo → lo envía a configurar la verificación.

Se puede desactivar solo en desarrollo (``DEBUG=True`` y ``OTP_REQUIRED=False``).
"""
from django.conf import settings
from django.contrib.auth import logout
from django.contrib.auth.views import redirect_to_login
from django.http import JsonResponse
from django.shortcuts import redirect
from django.urls import Resolver404, resolve
from django_otp import user_has_device

# Vistas que un usuario sin verificar necesita para completar o salir del 2FA.
EXEMPT_VIEW_NAMES = frozenset({
    'admin:login',
    'admin:logout',
    'admin:jsi18n',
    'set_language',
    'javascript-catalog',
})
EXEMPT_NAMESPACES = frozenset({'two_factor'})


def _is_exempt(request):
    path = request.path_info
    static_url = settings.STATIC_URL or '/static/'
    if path.startswith((static_url, '/i18n/', '/favicon.ico')):
        return True
    try:
        match = resolve(path)
    except Resolver404:
        return False
    if match.view_name in EXEMPT_VIEW_NAMES:
        return True
    return bool(EXEMPT_NAMESPACES.intersection(match.namespaces))


def _wants_json(request):
    accept = request.headers.get('Accept', '')
    return (
        request.headers.get('X-Requested-With') == 'XMLHttpRequest'
        or request.headers.get('HX-Request') == 'true'
        or ('application/json' in accept and 'text/html' not in accept)
    )


class OTPRequiredMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if self._must_verify(request):
            return self._deny(request)
        return self.get_response(request)

    @staticmethod
    def _must_verify(request):
        if not getattr(settings, 'OTP_REQUIRED', True):
            return False
        user = getattr(request, 'user', None)
        if user is None or not user.is_authenticated:
            return False
        is_verified = getattr(user, 'is_verified', None)
        if callable(is_verified) and is_verified():
            return False
        return not _is_exempt(request)

    @staticmethod
    def _deny(request):
        if _wants_json(request):
            return JsonResponse(
                {
                    'error': 'requiere_2fa',
                    'mensaje': 'Completa la verificación en dos pasos para continuar.',
                },
                status=403,
            )
        if user_has_device(request.user, confirmed=True):
            logout(request)
            return redirect_to_login(request.get_full_path(), settings.LOGIN_URL)
        return redirect('two_factor:setup')

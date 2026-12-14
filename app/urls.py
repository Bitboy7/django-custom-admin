from django.contrib import admin
from django.urls import path, include
from django.conf.urls.i18n import i18n_patterns
from catalogo.views import index, data
from .views import export_full_report_to_excel, currency_conversion_api, currency_test_view, user_manual_view, custom_admin_index, profile_settings_view, panel_datos_view
from .assistant_views import asistente_view, asistente_chat_api
from ventas.views import ventas_balances
from django.conf import settings
from django.conf.urls.static import static
from django.shortcuts import redirect
from django.views.generic import RedirectView
from two_factor.urls import urlpatterns as tf_urls
from .auth_views import CaptchaLoginView

# Login de two_factor sustituido por uno con captcha (Cloudflare Turnstile);
# el resto de las rutas de 2FA se conservan en el mismo namespace.
_tf_patterns, _tf_namespace = tf_urls
tf_urls = (
    [path('account/login/', CaptchaLoginView.as_view(), name='login')]
    + [p for p in _tf_patterns if getattr(p, 'name', None) != 'login'],
    _tf_namespace,
)

# Función para redireccionar a admin
def redirect_to_admin(request):
    return redirect('admin:index')

# URLs que no necesitan prefijo de idioma
urlpatterns = [
    path('favicon.ico', RedirectView.as_view(url=f'{settings.STATIC_URL}favicon.ico', permanent=True)),
    # URL para cambiar idioma (debe estar fuera de i18n_patterns)
    path("i18n/", include("django.conf.urls.i18n")),
    # API de conversión de moneda (sin prefijo de idioma)
    path('api/currency-conversion/', currency_conversion_api, name='currency_conversion_api'),
    # 2FA: login, setup, QR, backup tokens (sin prefijo de idioma para simplificar)
    path('', include(tf_urls)),
]

if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
    urlpatterns += static(settings.STATIC_URL, document_root=settings.STATIC_ROOT)

# URLs con prefijo de idioma
urlpatterns += i18n_patterns(
    # Compatibilidad con enlaces históricos de balances y compras.
    path('balances/', ventas_balances, name='balances'),
    path(
        'compras/',
        RedirectView.as_view(
            pattern_name='admin:gastos_compra_changelist', permanent=False
        ),
        name='compras',
    ),
    path('admin/mi-perfil/', profile_settings_view, name='profile_settings'),
    path('asistente/', asistente_view, name='asistente'),
    path('asistente/api/chat/', asistente_chat_api, name='asistente_chat_api'),
    # El login propio del admin solo pide contraseña: se envía al login con 2FA.
    path(
        'admin/login/',
        RedirectView.as_view(pattern_name='two_factor:login', query_string=True),
    ),
    # Cifras del panel de inicio (fragmento; antes del catch-all del admin).
    path('admin/panel/datos/', admin.site.admin_view(panel_datos_view), name='panel_datos'),
    path("admin/", admin.site.urls),
    path("admin/dashboard/", custom_admin_index, name='custom_admin_index'),
    path('manual/', user_manual_view, name='user_manual'),
    path('export-full-report/', export_full_report_to_excel, name='export_full_report'),
    path('', include('catalogo.urls')),
    path('', include('gastos.urls')),
    path('capital-inversiones/', include('capital_inversiones.urls')),  # URLs del módulo de capital
    path('ventas/', include('ventas.urls')),  # URLs del módulo de ventas
    path('', redirect_to_admin, name='redirect_to_admin'),  # Redirige la raíz a admin
    prefix_default_language=True,  # Incluir idioma por defecto en la URL
)

from django.shortcuts import render, redirect
from django.contrib.auth.decorators import login_required, user_passes_test, permission_required
from django.contrib.auth.models import User
from django.db.models import Sum, Count
from django.utils import timezone
from django.http import JsonResponse
from django.contrib.admin.views.decorators import staff_member_required
from django.contrib import admin, messages
from datetime import datetime, timedelta
import json
import os
import requests
import logging
import calendar

from .services.excel_service import ExcelReportService
from .services.balance_service import BalanceAnalysisService
from .services.utils import UtilService
from gastos.models import Gastos, Compra
from ventas.models import Ventas, Cliente
from auditoria.models import LogActividad, UserProfile

logger = logging.getLogger(__name__)


@staff_member_required
def profile_settings_view(request):
    """Vista para que el usuario edite su propio perfil (foto, nombre, email)."""
    user = request.user
    profile, _ = UserProfile.objects.get_or_create(user=user)
    errors = {}

    if request.method == 'POST':
        first_name = request.POST.get('first_name', '').strip()
        last_name  = request.POST.get('last_name', '').strip()
        email      = request.POST.get('email', '').strip()

        # Validar unicidad de email
        if email and User.objects.filter(email=email).exclude(pk=user.pk).exists():
            errors['email'] = 'Este correo ya está en uso por otro usuario.'

        # Validar avatar
        if 'avatar' in request.FILES:
            avatar_file = request.FILES['avatar']
            if avatar_file.size > 5 * 1024 * 1024:
                errors['avatar'] = 'La imagen no debe superar 5 MB.'
            elif not avatar_file.content_type.startswith('image/'):
                errors['avatar'] = 'El archivo debe ser una imagen válida.'

        remove_avatar = request.POST.get('remove_avatar') == '1'

        if not errors:
            user.first_name = first_name
            user.last_name  = last_name
            if email:
                user.email = email
            user.save()

            if remove_avatar and profile.avatar:
                profile.avatar.delete(save=False)
                profile.avatar = None
            elif 'avatar' in request.FILES:
                if profile.avatar:
                    profile.avatar.delete(save=False)
                profile.avatar = request.FILES['avatar']

            profile.save()
            messages.success(request, 'Perfil actualizado correctamente.')
            return redirect('profile_settings')

    context = {
        **admin.site.each_context(request),
        'title': 'Mi Perfil',
        'subtitle': 'Configuración de tu cuenta',
        'profile': profile,
        'errors': errors,
        'has_permission': True,
    }
    return render(request, 'admin/profile_settings.html', context)


@user_passes_test(UtilService.is_admin)
def export_full_report_to_excel(request):
    """
    Exporta un informe completo con gastos, compras, ventas, anticipos y un balance mensual.
    """
    excel_service = ExcelReportService()
    workbook = excel_service.create_full_report()
    
    return UtilService.create_excel_response(
        workbook, 
        filename_prefix="reporte_financiero"
    )


@login_required
def user_manual_view(request):
    """
    Vista para mostrar el manual de usuario
    """
    context = {
        'title': 'Manual de Usuario',
        'site_title': 'Agrícola de la Costa San Luis',
    }
    return render(request, 'user_manual.html', context)


def _json_for_script(value):
    """JSON seguro para insertarse con ``|safe`` dentro de un ``<script>``.

    ``json.dumps`` no escapa ``<``: un nombre de categoría con
    ``</script><script>…`` rompería el bloque (XSS almacenado).
    """
    return (
        json.dumps(value)
        .replace('<', '\\u003c')
        .replace('>', '\\u003e')
        .replace('&', '\\u0026')
    )


def dashboard_callback(request, context):
    """
    Callback para el dashboard personalizado de Django Unfold
    """
    # Obtener fechas para cálculos
    now = timezone.now()
    current_month = now.month
    current_year = now.year
    last_month = current_month - 1 if current_month > 1 else 12
    last_month_year = current_year if current_month > 1 else current_year - 1
    
    # Calcular métricas principales
    try:
        # Total gastos del mes actual
        total_gastos = Gastos.objects.filter(
            fecha__month=current_month,
            fecha__year=current_year
        ).aggregate(total=Sum('monto'))['total'] or 0
        
        # Total gastos del mes anterior
        gastos_mes_anterior = Gastos.objects.filter(
            fecha__month=last_month,
            fecha__year=last_month_year
        ).aggregate(total=Sum('monto'))['total'] or 0
        
        # Calcular tendencia de gastos
        gastos_trend = 0
        if gastos_mes_anterior > 0:
            gastos_trend = ((total_gastos - gastos_mes_anterior) / gastos_mes_anterior) * 100
        
        # Total ventas del mes actual
        total_ventas = Ventas.objects.filter(
            fecha_salida_manifiesto__month=current_month,
            fecha_salida_manifiesto__year=current_year
        ).aggregate(total=Sum('monto'))['total'] or 0
        
        # Total ventas del mes anterior
        ventas_mes_anterior = Ventas.objects.filter(
            fecha_salida_manifiesto__month=last_month,
            fecha_salida_manifiesto__year=last_month_year
        ).aggregate(total=Sum('monto'))['total'] or 0
        
        # Calcular tendencia de ventas
        ventas_trend = 0
        if ventas_mes_anterior > 0:
            ventas_trend = ((total_ventas - ventas_mes_anterior) / ventas_mes_anterior) * 100
        
        # Total compras del mes actual
        total_compras = Compra.objects.filter(
            fecha_compra__month=current_month,
            fecha_compra__year=current_year
        ).aggregate(total=Sum('monto_total'))['total'] or 0
        
        # Total compras del mes anterior
        compras_mes_anterior = Compra.objects.filter(
            fecha_compra__month=last_month,
            fecha_compra__year=last_month_year
        ).aggregate(total=Sum('monto_total'))['total'] or 0
        
        # Calcular tendencia de compras
        compras_trend = 0
        if compras_mes_anterior > 0:
            compras_trend = ((total_compras - compras_mes_anterior) / compras_mes_anterior) * 100
        
        # Balance neto
        balance_neto = total_ventas - total_gastos - total_compras
        
        # Gastos por categoría para el gráfico
        gastos_por_categoria = Gastos.objects.filter(
            fecha__month=current_month,
            fecha__year=current_year
        ).values(
            'id_cat_gastos__nombre'
        ).annotate(
            total=Sum('monto')
        ).order_by('-total')[:6]
        
        gastos_categorias_labels = [item['id_cat_gastos__nombre'] for item in gastos_por_categoria]
        gastos_categorias_data = [float(item['total']) for item in gastos_por_categoria]
        
        # Datos mensuales para tendencias (últimos 6 meses)
        meses_labels = []
        gastos_mensuales = []
        ventas_mensuales = []
        compras_mensuales = []
        
        for i in range(6):
            mes = (current_month - i - 1) % 12 + 1
            año = current_year if current_month - i > 0 else current_year - 1
            
            meses_labels.insert(0, f"{mes:02d}/{año}")
            
            gastos_mes = Gastos.objects.filter(
                fecha__month=mes,
                fecha__year=año
            ).aggregate(total=Sum('monto'))['total'] or 0
            gastos_mensuales.insert(0, float(gastos_mes))
            
            ventas_mes = Ventas.objects.filter(
                fecha_salida_manifiesto__month=mes,
                fecha_salida_manifiesto__year=año
            ).aggregate(total=Sum('monto'))['total'] or 0
            ventas_mensuales.insert(0, float(ventas_mes))

            compras_mes = Compra.objects.filter(
                fecha_compra__month=mes,
                fecha_compra__year=año
            ).aggregate(total=Sum('monto_total'))['total'] or 0
            compras_mensuales.insert(0, float(compras_mes))
        
        # Actividad reciente
        _ACCION_META = {
            'login':  ('fa-right-to-bracket', '#5a7d6b', 'success'),
            'logout': ('fa-right-from-bracket', '#586f7c', 'info'),
            'create': ('fa-plus',               '#5a7d6b', 'success'),
            'update': ('fa-pen',                '#c9a227', 'warning'),
            'delete': ('fa-trash',              '#b85450', 'error'),
            'view':   ('fa-eye',                '#586f7c', 'info'),
            'other':  ('fa-circle-info',        '#586f7c', 'info'),
        }
        recent_activities = []
        try:
            activities = LogActividad.objects.order_by('-fecha_hora')[:8]
            for activity in activities:
                icon, color, status = _ACCION_META.get(
                    activity.tipo_accion, ('fa-circle-info', '#586f7c', 'info')
                )
                recent_activities.append({
                    'description': activity.descripcion,
                    'user': activity.nombre_usuario or (
                        activity.usuario.username if activity.usuario else 'Sistema'
                    ),
                    'timestamp': activity.fecha_hora,
                    'status': status,
                    'icon': icon,
                    'color': color,
                })
        except Exception:
            recent_activities = []

        # Fallback: complementar con Django admin LogEntry si hay menos de 3 entradas
        if len(recent_activities) < 3:
            try:
                from django.contrib.admin.models import LogEntry
                _LE_META = {
                    1: ('fa-plus',  '#5a7d6b', 'success'),
                    2: ('fa-pen',   '#c9a227', 'warning'),
                    3: ('fa-trash', '#b85450', 'error'),
                }
                _ACTION_LABELS = {1: 'Agregó', 2: 'Modificó', 3: 'Eliminó'}
                for entry in LogEntry.objects.select_related(
                    'user', 'content_type'
                ).order_by('-action_time')[:8]:
                    icon, color, status = _LE_META.get(
                        entry.action_flag, ('fa-circle-info', '#586f7c', 'info')
                    )
                    label = _ACTION_LABELS.get(entry.action_flag, 'Acción en')
                    ct = entry.content_type.name if entry.content_type else ''
                    recent_activities.append({
                        'description': f"{label} {ct}: {entry.object_repr}",
                        'user': (
                            entry.user.get_full_name() or entry.user.username
                            if entry.user else 'Admin'
                        ),
                        'timestamp': entry.action_time,
                        'status': status,
                        'icon': icon,
                        'color': color,
                    })
                recent_activities.sort(key=lambda x: x['timestamp'], reverse=True)
                recent_activities = recent_activities[:8]
            except Exception:
                pass

        if not recent_activities:
            recent_activities = [{
                'description': 'Sistema iniciado correctamente',
                'user': 'Sistema',
                'timestamp': now,
                'status': 'success',
                'icon': 'fa-check',
                'color': '#5a7d6b',
            }]
        
        # Conteos del mes
        gastos_count = Gastos.objects.filter(
            fecha__month=current_month, fecha__year=current_year
        ).count()
        ventas_count = Ventas.objects.filter(
            fecha_salida_manifiesto__month=current_month,
            fecha_salida_manifiesto__year=current_year
        ).count()
        compras_count = Compra.objects.filter(
            fecha_compra__month=current_month, fecha_compra__year=current_year
        ).count()

        # Cuentas por cobrar: ventas pendientes / vencidas
        ventas_vigentes = Ventas.objects.filter(
            estado_cobranza__in=['Pendiente', 'Parcial']
        ).aggregate(total=Sum('monto'))['total'] or 0
        ventas_vigentes_count = Ventas.objects.filter(
            estado_cobranza__in=['Pendiente', 'Parcial']
        ).count()
        ventas_vencidas = Ventas.objects.filter(
            estado_cobranza='Vencido'
        ).aggregate(total=Sum('monto'))['total'] or 0
        ventas_vencidas_count = Ventas.objects.filter(
            estado_cobranza='Vencido'
        ).count()

        # Clientes nuevos este mes vs mes anterior
        clientes_nuevos = Cliente.objects.filter(
            fecha_registro__month=current_month, fecha_registro__year=current_year
        ).count()
        clientes_mes_anterior = Cliente.objects.filter(
            fecha_registro__month=last_month, fecha_registro__year=last_month_year
        ).count()
        clientes_trend = 0
        if clientes_mes_anterior > 0:
            clientes_trend = ((clientes_nuevos - clientes_mes_anterior) / clientes_mes_anterior) * 100

        # Productos comprados (toneladas/unidades) este mes
        productos_mes = Compra.objects.filter(
            fecha_compra__month=current_month, fecha_compra__year=current_year
        ).aggregate(total=Sum('cantidad'))['total'] or 0
        productos_mes_anterior = Compra.objects.filter(
            fecha_compra__month=last_month, fecha_compra__year=last_month_year
        ).aggregate(total=Sum('cantidad'))['total'] or 0
        productos_trend = 0
        if productos_mes_anterior > 0:
            productos_trend = ((productos_mes - productos_mes_anterior) / productos_mes_anterior) * 100

        # Tendencia del balance neto
        balance_mes_anterior = ventas_mes_anterior - gastos_mes_anterior - compras_mes_anterior
        balance_trend = 0
        if balance_mes_anterior != 0:
            balance_trend = ((balance_neto - balance_mes_anterior) / abs(balance_mes_anterior)) * 100

        # Total de usuarios
        total_users = User.objects.count()
        total_clientes = Cliente.objects.filter(activo=True).count()

    except Exception as e:
        # En caso de error, usar valores por defecto
        total_gastos = 0
        total_ventas = 0
        total_compras = 0
        gastos_trend = 0
        ventas_trend = 0
        compras_trend = 0
        balance_neto = 0
        balance_trend = 0
        gastos_count = 0
        ventas_count = 0
        compras_count = 0
        ventas_vigentes = 0
        ventas_vigentes_count = 0
        ventas_vencidas = 0
        ventas_vencidas_count = 0
        clientes_nuevos = 0
        clientes_trend = 0
        productos_mes = 0
        productos_trend = 0
        total_clientes = 0
        gastos_categorias_labels = []
        gastos_categorias_data = []
        meses_labels = ['01/2025', '02/2025', '03/2025', '04/2025', '05/2025', '06/2025']
        gastos_mensuales = [0, 0, 0, 0, 0, 0]
        ventas_mensuales = [0, 0, 0, 0, 0, 0]
        compras_mensuales = [0, 0, 0, 0, 0, 0]
        ventas_mes_anterior = gastos_mes_anterior = compras_mes_anterior = 0
        recent_activities = []
        total_users = User.objects.count()

    # Actualizar el contexto con los datos del dashboard
    context.update({
        'total_gastos': total_gastos,
        'total_ventas': total_ventas,
        'total_compras': total_compras,
        'gastos_trend': gastos_trend,
        'ventas_trend': ventas_trend,
        'compras_trend': compras_trend,
        'balance_neto': balance_neto,
        'balance_trend': balance_trend,
        'gastos_count': gastos_count,
        'ventas_count': ventas_count,
        'compras_count': compras_count,
        'ventas_vigentes': ventas_vigentes,
        'ventas_vigentes_count': ventas_vigentes_count,
        'ventas_vencidas': ventas_vencidas,
        'ventas_vencidas_count': ventas_vencidas_count,
        'clientes_nuevos': clientes_nuevos,
        'clientes_trend': clientes_trend,
        'productos_vendidos': productos_mes,
        'productos_trend': productos_trend,
        'total_clientes': total_clientes,
        'gastos_categorias_labels': _json_for_script(gastos_categorias_labels),
        'gastos_categorias_data': _json_for_script(gastos_categorias_data),
        'meses_labels': _json_for_script(meses_labels),
        'gastos_mensuales': _json_for_script(gastos_mensuales),
        'ventas_mensuales': _json_for_script(ventas_mensuales),
        'compras_mensuales': _json_for_script(compras_mensuales),
        'ventas_mes_anterior': ventas_mes_anterior,
        'gastos_mes_anterior': gastos_mes_anterior,
        'compras_mes_anterior': compras_mes_anterior,
        'recent_activities': recent_activities,
        'total_users': total_users,
        'last_login': request.user.last_login,
        'last_update': now.date(),
        'current_year': str(current_year),
        'current_month_name': now.strftime('%B'),
        'total_categorias': len(gastos_categorias_labels)
    })

    return context


_MESES_ES = [
    'enero', 'febrero', 'marzo', 'abril', 'mayo', 'junio', 'julio',
    'agosto', 'septiembre', 'octubre', 'noviembre', 'diciembre',
]


def _variacion(actual, anterior):
    """% de cambio contra el mes anterior, o None si no hay base comparable.

    El mes en curso va a medias: si todavía no hay movimientos se devuelve
    None en lugar de un -100 % que alarma sin decir nada.
    """
    actual, anterior = float(actual or 0), float(anterior or 0)
    if anterior == 0 or actual == 0:
        return None
    return (actual - anterior) / abs(anterior) * 100


def panel_datos_view(request):
    """Fragmento con las cifras del panel de inicio (se pide por fetch).

    El índice del admin se pinta al instante con skeletons y luego pide este
    fragmento, así el primer vistazo no espera las ~40 consultas del resumen.
    Se registra con ``admin.site.admin_view`` (staff + 2FA del middleware).
    """
    context = dashboard_callback(request, {})
    now = timezone.localtime()
    mes_anterior = 12 if now.month == 1 else now.month - 1

    ventas = float(context['total_ventas'] or 0)
    gastos = float(context['total_gastos'] or 0)
    compras = float(context['total_compras'] or 0)
    balance = float(context['balance_neto'] or 0)
    vigente = float(context['ventas_vigentes'] or 0)
    vencida = float(context['ventas_vencidas'] or 0)
    cartera = vigente + vencida
    balance_anterior = (
        float(context['ventas_mes_anterior'] or 0)
        - float(context['gastos_mes_anterior'] or 0)
        - float(context['compras_mes_anterior'] or 0)
    )

    labels = json.loads(context['gastos_categorias_labels'])
    datos = json.loads(context['gastos_categorias_data'])
    total_cat = sum(datos) or 1
    maximo = max(datos) if datos else 1
    categorias = [
        {
            'nombre': nombre or 'Sin categoría',
            'monto': monto,
            'pct': monto / total_cat * 100,
            'ancho': max(monto / maximo * 100, 2),
        }
        for nombre, monto in zip(labels, datos)
    ]

    context.update({
        'mes_actual': _MESES_ES[now.month - 1],
        'mes_anterior': _MESES_ES[mes_anterior - 1],
        'egresos_mes': gastos + compras,
        'margen_pct': (balance / ventas * 100) if ventas else None,
        'morosidad_pct': (vencida / cartera * 100) if cartera else 0,
        'vigente_pct': (vigente / cartera * 100) if cartera else 0,
        'cartera_total': cartera,
        'var_ventas': _variacion(ventas, context['ventas_mes_anterior']),
        'var_gastos': _variacion(gastos, context['gastos_mes_anterior']),
        'var_compras': _variacion(compras, context['compras_mes_anterior']),
        'var_balance': _variacion(balance, balance_anterior),
        'balance_anterior': balance_anterior,
        'balance_abs': abs(balance),
        'balance_anterior_abs': abs(balance_anterior),
        'categorias': categorias,
        'generado': now,
        'panel_series': _json_for_script({
            'meses': json.loads(context['meses_labels']),
            'ventas': json.loads(context['ventas_mensuales']),
            'gastos': json.loads(context['gastos_mensuales']),
            'compras': json.loads(context['compras_mensuales']),
            'vigente': vigente,
            'vencida': vencida,
        }),
    })
    return render(request, 'admin/partials/panel_datos.html', context)


@login_required
def currency_conversion_api(request):
    """API para conversiones de moneda en tiempo real"""
    if request.method != 'POST':
        return JsonResponse({'error': 'Método no permitido'}, status=405)
    
    try:
        import json
        data = json.loads(request.body)
        amount = float(data.get('amount', 0))
        from_currency = data.get('from_currency', 'MXN')
        to_currencies = data.get('to_currencies', ['MXN', 'USD', 'EUR'])
        
        if amount <= 0:
            return JsonResponse({'error': 'Cantidad inválida'}, status=400)
        
        conversions = {}
        
        # Si tenemos API key de OpenExchangeRates
        api_key = os.getenv('OPEN_EXCHANGE_RATES_APP_ID')
        if api_key:
            try:
                # Obtener tasas de cambio de OpenExchangeRates
                url = f"https://openexchangerates.org/api/latest.json?app_id={api_key}"
                response = requests.get(url, timeout=5)
                rates_data = response.json()
                
                if 'rates' in rates_data:
                    base_rate = rates_data['rates'].get(from_currency, 1)
                    
                    for target_currency in to_currencies:
                        if target_currency in rates_data['rates']:
                            # Convertir: amount * (target_rate / base_rate)
                            target_rate = rates_data['rates'][target_currency]
                            converted_amount = amount * (target_rate / base_rate)
                            conversions[target_currency] = round(converted_amount, 2)
                        else:
                            conversions[target_currency] = amount
                            
            except Exception as e:
                logger.warning(f"Error con OpenExchangeRates: {e}")
                # Fallback a tasas fijas
                conversions = get_fallback_conversions(amount, from_currency, to_currencies)
        else:
            # Usar tasas de cambio fijas como fallback
            conversions = get_fallback_conversions(amount, from_currency, to_currencies)
        
        return JsonResponse({
            'success': True,
            'original_amount': amount,
            'original_currency': from_currency,
            'conversions': conversions
        })
        
    except Exception as e:
        logger.error(f"Error en conversión de moneda: {e}")
        return JsonResponse({'error': 'Error interno del servidor'}, status=500)


def get_fallback_conversions(amount, from_currency, to_currencies):
    """Conversiones con tasas fijas cuando no hay API disponible"""
    # Tasas aproximadas (deberían actualizarse regularmente)
    fixed_rates = {
        'MXN': {'USD': 0.056, 'EUR': 0.052, 'MXN': 1.0},
        'USD': {'MXN': 17.8, 'EUR': 0.92, 'USD': 1.0},
        'EUR': {'MXN': 19.3, 'USD': 1.09, 'EUR': 1.0},
    }
    
    conversions = {}
    
    for target_currency in to_currencies:
        if from_currency in fixed_rates and target_currency in fixed_rates[from_currency]:
            rate = fixed_rates[from_currency][target_currency]
            converted_amount = amount * rate
            conversions[target_currency] = round(converted_amount, 2)
        else:
            conversions[target_currency] = amount  # Fallback al valor original
    
    return conversions


@staff_member_required
def currency_test_view(request):
    """Vista para probar el sistema de conversiones de moneda"""
    return render(request, 'currency_conversion_test.html')


@staff_member_required
def custom_admin_index(request):
    """
    Vista personalizada del admin index que incluye datos del dashboard
    """
    from django.contrib.admin.sites import site
    from django.apps import apps
    
    # Obtener el contexto básico del admin
    app_list = []
    user = request.user
    
    for app_config in apps.get_app_configs():
        app_label = app_config.label
        
        # Obtener modelos del admin para esta app
        models = []
        for model, model_admin in site._registry.items():
            if model._meta.app_label == app_label:
                info = (app_label, model._meta.model_name)
                model_dict = {
                    'name': model._meta.verbose_name_plural.capitalize(),
                    'object_name': model._meta.object_name,
                    'perms': {
                        'add': user.has_perm(f'{app_label}.add_{model._meta.model_name}'),
                        'change': user.has_perm(f'{app_label}.change_{model._meta.model_name}'),
                        'delete': user.has_perm(f'{app_label}.delete_{model._meta.model_name}'),
                        'view': user.has_perm(f'{app_label}.view_{model._meta.model_name}'),
                    }
                }
                
                if model_dict['perms']['change'] or model_dict['perms']['view']:
                    try:
                        from django.urls import reverse
                        model_dict['admin_url'] = reverse(f'admin:{info[0]}_{info[1]}_changelist')
                    except:
                        model_dict['admin_url'] = None
                    
                    if model_dict['perms']['add']:
                        try:
                            model_dict['add_url'] = reverse(f'admin:{info[0]}_{info[1]}_add')
                        except:
                            model_dict['add_url'] = None
                    
                    models.append(model_dict)
        
        if models:
            app_list.append({
                'name': app_config.verbose_name.title(),
                'app_label': app_label,
                'app_url': f'/admin/{app_label}/',
                'has_module_perms': True,
                'models': models,
            })
    
    # Contexto básico
    context = {
        'title': 'Administración del sitio',
        'subtitle': None,
        'app_list': app_list,
        'username': user.username,
        'site_title': site.site_title,
        'site_header': site.site_header,
        'site_url': '/',
        'has_permission': user.is_active and user.is_staff,
        'available_apps': app_list,
        'is_popup': False,
    }
    
    # Agregar datos del dashboard
    context = dashboard_callback(request, context)
    
    # Renderizar con el template personalizado
    return render(request, 'admin/index.html', context)



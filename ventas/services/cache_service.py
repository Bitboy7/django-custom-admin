# ventas/services/cache_service.py

"""
Servicio de cache para cuentas por cobrar.
Gestiona el cache de métricas y datos calculados para mejorar performance.
"""

import hashlib

from django.core.cache import cache
from django.db import models
from django.db.models import Sum, Count, Avg, Max, Q, F
from django.utils import timezone
from datetime import timedelta
from typing import Dict, Optional, Any
import logging

logger = logging.getLogger(__name__)


class CuentasPorCobrarCache:
    """
    Gestión de cache para métricas de cuentas por cobrar.
    Usa Redis existente con fallback a cache local.
    """
    
    # Configuración de timeouts
    CACHE_TIMEOUT_SHORT = 300    # 5 minutos
    CACHE_TIMEOUT_MEDIUM = 900   # 15 minutos  
    CACHE_TIMEOUT_LONG = 3600    # 1 hora
    
    # Prefijos para organizar las keys
    PREFIX_CLIENTE = 'cxc_cliente'
    PREFIX_DASHBOARD = 'cxc_dashboard'
    PREFIX_AGING = 'cxc_aging'
    PREFIX_METRICAS = 'cxc_metricas'
    
    @classmethod
    def get_metricas_cliente(cls, cliente_id: int) -> Optional[Dict]:
        """
        Obtiene métricas de cuentas por cobrar para un cliente específico.
        Cache de 15 minutos para balance entre performance y frescura.
        """
        cache_key = f'{cls.PREFIX_CLIENTE}_{cliente_id}'
        
        metricas = cache.get(cache_key)
        if metricas is None:
            try:
                metricas = cls._calcular_metricas_cliente(cliente_id)
                cache.set(cache_key, metricas, cls.CACHE_TIMEOUT_MEDIUM)
                logger.debug(f"Métricas cliente {cliente_id} calculadas y cacheadas")
            except Exception as e:
                logger.error(f"Error calculando métricas cliente {cliente_id}: {e}")
                return None
                
        return metricas
    
    @classmethod
    def get_dashboard_global(cls) -> Optional[Dict]:
        """
        Obtiene métricas del dashboard global de cuentas por cobrar.
        Cache de 5 minutos para datos más actualizados en vista principal.
        """
        cache_key = f'{cls.PREFIX_DASHBOARD}_global'
        
        dashboard = cache.get(cache_key)
        if dashboard is None:
            try:
                dashboard = cls._calcular_dashboard_global()
                cache.set(cache_key, dashboard, cls.CACHE_TIMEOUT_SHORT)
                logger.debug("Dashboard global calculado y cacheado")
            except Exception as e:
                logger.error(f"Error calculando dashboard global: {e}")
                return None
                
        return dashboard
    
    @classmethod
    def get_aging_consolidado(cls, fecha_corte: str = None) -> Optional[Dict]:
        """
        Obtiene aging consolidado de todos los clientes.
        Cache de 1 hora ya que aging no cambia frecuentemente.
        """
        fecha_key = fecha_corte or timezone.now().date().isoformat()
        cache_key = f'{cls.PREFIX_AGING}_consolidado_{fecha_key}'
        
        aging = cache.get(cache_key)
        if aging is None:
            try:
                aging = cls._calcular_aging_consolidado(fecha_corte)
                cache.set(cache_key, aging, cls.CACHE_TIMEOUT_LONG)
                logger.debug(f"Aging consolidado calculado para {fecha_key}")
            except Exception as e:
                logger.error(f"Error calculando aging consolidado: {e}")
                return None
                
        return aging
    
    @classmethod
    def get_top_deudores(cls, limite: int = 10) -> Optional[Dict]:
        """
        Obtiene top N clientes con mayor saldo pendiente.
        Cache de 15 minutos para reportes frecuentes.
        """
        cache_key = f'{cls.PREFIX_METRICAS}_top_deudores_{limite}'
        
        top_deudores = cache.get(cache_key)
        if top_deudores is None:
            try:
                top_deudores = cls._calcular_top_deudores(limite)
                cache.set(cache_key, top_deudores, cls.CACHE_TIMEOUT_MEDIUM)
                logger.debug(f"Top {limite} deudores calculado y cacheado")
            except Exception as e:
                logger.error(f"Error calculando top deudores: {e}")
                return None
                
        return top_deudores
    
    @classmethod
    def get_dashboard_ventas(cls) -> Optional[Dict]:
        """
        Obtiene datos completos del dashboard de ventas.
        Cache de 5 minutos para datos actualizados en vista principal.
        Mejora performance de 3s a <0.2s.
        """
        cache_key = f'{cls.PREFIX_DASHBOARD}_ventas_principal'
        
        dashboard = cache.get(cache_key)
        if dashboard is None:
            try:
                dashboard = cls._calcular_dashboard_ventas()
                cache.set(cache_key, dashboard, cls.CACHE_TIMEOUT_SHORT)
                logger.info("Dashboard ventas calculado y cacheado (5 min TTL)")
            except Exception as e:
                logger.error(f"Error calculando dashboard ventas: {e}")
                return None
                
        return dashboard
    
    @classmethod
    def invalidar_cliente(cls, cliente_id: int):
        """
        Invalida todos los caches relacionados con un cliente específico.
        Se llama cuando hay cambios en saldos, pagos, etc.
        """
        cache_keys = [
            f'{cls.PREFIX_CLIENTE}_{cliente_id}',
            f'{cls.PREFIX_DASHBOARD}_global',
            f'{cls.PREFIX_METRICAS}_top_deudores_10',
            f'{cls.PREFIX_METRICAS}_top_deudores_20'
        ]
        
        # También invalidar aging si tienen fecha de hoy
        fecha_hoy = timezone.now().date().isoformat()
        cache_keys.append(f'{cls.PREFIX_AGING}_consolidado_{fecha_hoy}')
        
        deleted = cache.delete_many(cache_keys)
        logger.debug(f"Cache invalidado para cliente {cliente_id}: {deleted} keys eliminadas")
    
    @classmethod
    def invalidar_global(cls):
        """
        Invalida todos los caches globales.
        Se usa para operaciones masivas o mantenimiento.
        """
        # Obtener todas las keys que empiecen con nuestros prefijos
        # Nota: Esto depende del backend de cache
        try:
            if hasattr(cache, 'delete_pattern'):
                # Redis backend
                patterns = [
                    f'{cls.PREFIX_CLIENTE}_*',
                    f'{cls.PREFIX_DASHBOARD}_*',
                    f'{cls.PREFIX_AGING}_*',
                    f'{cls.PREFIX_METRICAS}_*'
                ]
                for pattern in patterns:
                    cache.delete_pattern(pattern)
            else:
                # Fallback: invalidar keys conocidas
                cache.clear()
                
            logger.info("Cache global de CuentasPorCobrar invalidado")
        except Exception as e:
            logger.warning(f"No se pudo invalidar cache completamente: {e}")
    
    @classmethod  
    def warm_up_cache(cls, cliente_ids: list = None):
        """
        Pre-carga cache para clientes especificados o principales.
        Útil para mejorar performance en horarios pico.
        """
        if cliente_ids is None:
            # Obtener top 20 clientes por saldo
            from ..models import SaldoCliente
            cliente_ids = list(SaldoCliente.objects.values('cliente_id').annotate(
                total=Sum('saldo_pendiente')
            ).order_by('-total')[:20].values_list('cliente_id', flat=True))
        
        cacheados = 0
        for cliente_id in cliente_ids:
            try:
                cls.get_metricas_cliente(cliente_id)
                cacheados += 1
            except Exception as e:
                logger.warning(f"Error pre-cargando cache para cliente {cliente_id}: {e}")
        
        # Pre-cargar dashboard global
        try:
            cls.get_dashboard_global()
            cls.get_top_deudores()
            cls.get_aging_consolidado()
        except Exception as e:
            logger.warning(f"Error pre-cargando caches globales: {e}")
        
        logger.info(f"Cache pre-cargado para {cacheados} clientes")
        return cacheados
    
    # =========================================================================
    # MÉTODOS PRIVADOS DE CÁLCULO
    # =========================================================================
    
    @staticmethod
    def _calcular_metricas_cliente(cliente_id: int) -> Dict:
        """Calcula métricas frescas por cliente"""
        from ..models import SaldoCliente, PagoVenta, Cliente
        
        try:
            cliente = Cliente.objects.get(id=cliente_id)
        except Cliente.DoesNotExist:
            return {}
        
        # Saldos actuales
        saldos = SaldoCliente.objects.filter(cliente_id=cliente_id)
        saldos_activos = saldos.exclude(estado=SaldoCliente.EstadosSaldo.PAGADO)
        
        metricas_saldos = saldos_activos.aggregate(
            total_saldo=Sum('saldo_pendiente'),
            numero_facturas=Count('id'),
            saldo_vencido=Sum('saldo_pendiente', 
                filter=models.Q(fecha_vencimiento__lt=timezone.now().date())),
            ultimo_saldo_creado=Max('fecha_creacion')
        )
        
        # Historial de pagos
        metricas_pagos = PagoVenta.objects.filter(venta__cliente_id=cliente_id).aggregate(
            total_pagos=Sum('monto_pago'),
            numero_pagos=Count('id'),
            ultimo_pago=Max('fecha_pago'),
            promedio_pago=Avg('monto_pago')
        )
        
        # Información de crédito
        limite_credito = float(cliente.limite_credito.amount) if cliente.limite_credito else 0
        saldo_total = float(metricas_saldos['total_saldo'] or 0)
        credito_disponible = cliente.credito_disponible()
        
        return {
            'cliente_id': cliente_id,
            'cliente_nombre': cliente.nombre,
            'fecha_calculo': timezone.now().isoformat(),
            
            # Saldos
            'total_saldo': saldo_total,
            'numero_facturas': metricas_saldos['numero_facturas'] or 0,
            'saldo_vencido': float(metricas_saldos['saldo_vencido'] or 0),
            'ultimo_saldo_creado': metricas_saldos['ultimo_saldo_creado'],
            
            # Pagos
            'total_pagos_historico': float(metricas_pagos['total_pagos'] or 0),
            'numero_pagos': metricas_pagos['numero_pagos'] or 0,
            'ultimo_pago': metricas_pagos['ultimo_pago'],
            'promedio_pago': float(metricas_pagos['promedio_pago'] or 0),
            
            # Crédito
            'limite_credito': limite_credito,
            'credito_disponible': credito_disponible,
            'utilizacion_credito': round((saldo_total / limite_credito * 100) if limite_credito > 0 else 0, 2),
            
            # Flags de estado
            'tiene_saldos_vencidos': metricas_saldos['saldo_vencido'] and metricas_saldos['saldo_vencido'] > 0,
            'excede_limite': saldo_total > limite_credito,
            'cliente_activo': saldos_activos.exists()
        }
    
    @staticmethod
    def _calcular_dashboard_global() -> Dict:
        """Calcula métricas globales del dashboard"""
        from ..models import SaldoCliente, PagoVenta, Cliente, AntigüedadSaldo
        
        # Saldos globales
        saldos_globales = SaldoCliente.objects.exclude(
            estado=SaldoCliente.EstadosSaldo.PAGADO
        ).aggregate(
            total_cartera=Sum('saldo_pendiente'),
            numero_facturas=Count('id'),
            cartera_vencida=Sum('saldo_pendiente', 
                filter=models.Q(fecha_vencimiento__lt=timezone.now().date())),
            clientes_con_saldo=Count('cliente', distinct=True)
        )
        
        # Pagos de hoy
        hoy = timezone.now().date()
        pagos_hoy = PagoVenta.objects.filter(fecha_pago=hoy).aggregate(
            total_cobrado_hoy=Sum('monto_pago'),
            numero_pagos_hoy=Count('id')
        )
        
        # Aging más reciente
        aging_reciente = AntigüedadSaldo.objects.filter(
            fecha_calculo=hoy
        ).aggregate(
            total_corriente=Sum('corriente'),
            total_vencido_1=Sum('vencido_1'),
            total_vencido_2=Sum('vencido_2'),
            total_vencido_3=Sum('vencido_3')
        )
        
        # Alertas y casos críticos
        facturas_vencen_hoy = SaldoCliente.objects.filter(
            fecha_vencimiento=hoy,
            estado__in=[SaldoCliente.EstadosSaldo.PENDIENTE, SaldoCliente.EstadosSaldo.PARCIAL]
        ).count()
        
        clientes_limite_excedido = Cliente.objects.filter(
            saldos_cxc__saldo_pendiente__gt=models.F('limite_credito')
        ).distinct().count()
        
        return {
            'fecha_calculo': timezone.now().isoformat(),
            
            # Cartera total
            'total_cartera': float(saldos_globales['total_cartera'] or 0),
            'numero_facturas_pendientes': saldos_globales['numero_facturas'] or 0,
            'cartera_vencida': float(saldos_globales['cartera_vencida'] or 0),
            'clientes_con_saldo': saldos_globales['clientes_con_saldo'] or 0,
            
            # Actividad del día
            'cobrado_hoy': float(pagos_hoy['total_cobrado_hoy'] or 0),
            'pagos_hoy': pagos_hoy['numero_pagos_hoy'] or 0,
            
            # Distribución aging
            'aging_corriente': float(aging_reciente['total_corriente'] or 0),
            'aging_vencido_1': float(aging_reciente['total_vencido_1'] or 0),
            'aging_vencido_2': float(aging_reciente['total_vencido_2'] or 0),
            'aging_vencido_3': float(aging_reciente['total_vencido_3'] or 0),
            
            # Alertas
            'facturas_vencen_hoy': facturas_vencen_hoy,
            'clientes_limite_excedido': clientes_limite_excedido,
            
            # KPIs calculados
            'porcentaje_cartera_vencida': round(
                (float(saldos_globales['cartera_vencida'] or 0) / 
                 float(saldos_globales['total_cartera'] or 1) * 100), 2
            ),
            'promedio_saldo_por_cliente': round(
                (float(saldos_globales['total_cartera'] or 0) / 
                 max(saldos_globales['clientes_con_saldo'] or 1, 1)), 2
            )
        }
    
    @staticmethod
    def _calcular_aging_consolidado(fecha_corte: str = None) -> Dict:
        """Calcula aging consolidado de todos los clientes"""
        from ..models import AntigüedadSaldo
        
        if fecha_corte:
            try:
                fecha_obj = timezone.datetime.fromisoformat(fecha_corte).date()
            except:
                fecha_obj = timezone.now().date()
        else:
            fecha_obj = timezone.now().date()
        
        aging_datos = AntigüedadSaldo.objects.filter(
            fecha_calculo=fecha_obj
        ).aggregate(
            total_corriente=Sum('corriente'),
            total_vencido_1=Sum('vencido_1'),
            total_vencido_2=Sum('vencido_2'),
            total_vencido_3=Sum('vencido_3'),
            total_clientes=Count('cliente'),
            total_facturas=Sum('numero_facturas')
        )
        
        total_cartera = sum([
            float(aging_datos['total_corriente'] or 0),
            float(aging_datos['total_vencido_1'] or 0),
            float(aging_datos['total_vencido_2'] or 0),
            float(aging_datos['total_vencido_3'] or 0)
        ])
        
        # Calcular distribución porcentual
        distribucion = {}
        if total_cartera > 0:
            distribucion = {
                'corriente_pct': round((float(aging_datos['total_corriente'] or 0) / total_cartera) * 100, 2),
                'vencido_1_pct': round((float(aging_datos['total_vencido_1'] or 0) / total_cartera) * 100, 2),
                'vencido_2_pct': round((float(aging_datos['total_vencido_2'] or 0) / total_cartera) * 100, 2),
                'vencido_3_pct': round((float(aging_datos['total_vencido_3'] or 0) / total_cartera) * 100, 2)
            }
        
        return {
            'fecha_corte': fecha_obj.isoformat(),
            'total_cartera': total_cartera,
            'clientes_analizados': aging_datos['total_clientes'] or 0,
            'facturas_analizadas': aging_datos['total_facturas'] or 0,
            
            # Montos por bucket
            'corriente': float(aging_datos['total_corriente'] or 0),
            'vencido_1': float(aging_datos['total_vencido_1'] or 0), 
            'vencido_2': float(aging_datos['total_vencido_2'] or 0),
            'vencido_3': float(aging_datos['total_vencido_3'] or 0),
            
            # Distribución porcentual
            'distribucion': distribucion,
            
            # Métricas derivadas
            'cartera_critica': float(aging_datos['total_vencido_2'] or 0) + float(aging_datos['total_vencido_3'] or 0),
            'cartera_sana': float(aging_datos['total_corriente'] or 0) + float(aging_datos['total_vencido_1'] or 0)
        }
    
    @staticmethod
    def _calcular_top_deudores(limite: int = 10) -> Dict:
        """Calcula top N clientes con mayor saldo"""
        from ..models import SaldoCliente
        
        top_saldos = SaldoCliente.objects.values(
            'cliente__nombre', 'cliente__id'
        ).annotate(
            total_saldo=Sum('saldo_pendiente'),
            numero_facturas=Count('id'),
            saldo_vencido=Sum('saldo_pendiente', 
                filter=models.Q(fecha_vencimiento__lt=timezone.now().date())),
            dias_promedio_vencido=Avg(
                timezone.now().date() - models.F('fecha_vencimiento'),
                filter=models.Q(fecha_vencimiento__lt=timezone.now().date())
            )
        ).filter(
            total_saldo__gt=0
        ).order_by('-total_saldo')[:limite]
        
        deudores = []
        total_top = 0
        
        for saldo in top_saldos:
            total_saldo = float(saldo['total_saldo'])
            saldo_vencido = float(saldo['saldo_vencido'] or 0)
            total_top += total_saldo
            
            deudores.append({
                'cliente_id': saldo['cliente__id'],
                'cliente_nombre': saldo['cliente__nombre'],
                'total_saldo': total_saldo,
                'numero_facturas': saldo['numero_facturas'],
                'saldo_vencido': saldo_vencido,
                'porcentaje_vencido': round((saldo_vencido / total_saldo * 100) if total_saldo > 0 else 0, 2),
                'dias_promedio_vencido': saldo['dias_promedio_vencido'] or 0
            })
        
        return {
            'fecha_calculo': timezone.now().isoformat(),
            'limite': limite,
            'deudores': deudores,
            'total_top_deudores': total_top,
            'numero_deudores': len(deudores)
        }
    
    @staticmethod
    def _calcular_dashboard_ventas() -> Dict:
        """
        Calcula todos los datos del dashboard de ventas.
        Incluye: DSO, ventas mes, vencidas, tasa morosidad, aging, recuperación, top clientes.
        """
        from ..models import Ventas, PagoVenta
        from .metrics_service import CuentasPorCobrarMetrics
        from dateutil.relativedelta import relativedelta
        from django.db.models import Q
        
        hoy = timezone.now().date()
        inicio_mes = hoy.replace(day=1)
        inicio_año = hoy.replace(month=1, day=1)
        inicio_mes_anterior = inicio_mes - relativedelta(months=1)
        fin_mes_anterior = inicio_mes - timedelta(days=1)
        
        # ── DSO Metrics ──────────────────────────────────────────────────
        dso_metrics = CuentasPorCobrarMetrics.calcular_dso()
        
        # ── Ventas del mes actual ────────────────────────────────────────
        ventas_mes = Ventas.objects.filter(
            fecha_salida_manifiesto__gte=inicio_mes
        ).aggregate(
            total=Sum('monto'),
            count=Count('id')
        )
        
        # ── Cuentas por cobrar vencidas ──────────────────────────────────
        vencidas = Ventas.objects.filter(
            modalidad_pago='Credito',
            fecha_vencimiento__lt=hoy,
            estado_cobranza__in=['Pendiente', 'Parcial']
        ).aggregate(
            total=Sum('monto'),
            count=Count('id')
        )
        
        # ── KPI: Tasa de morosidad ───────────────────────────────────────
        total_credito_activo = Ventas.objects.filter(
            modalidad_pago='Credito',
            estado_cobranza__in=['Pendiente', 'Parcial', 'Vencido'],
        ).aggregate(total=Sum('monto'))['total'] or 0
        total_vencido = float(vencidas['total'] or 0)
        tasa_morosidad = (
            round((total_vencido / float(total_credito_activo)) * 100, 2)
            if total_credito_activo else 0
        )
        
        # ── KPI: Cartera Aging ───────────────────────────────────────────
        credito_qs = Ventas.objects.filter(
            modalidad_pago='Credito',
            estado_cobranza__in=['Pendiente', 'Parcial', 'Vencido'],
        ).only('fecha_vencimiento', 'monto', 'monto_pagado')
        
        aging = {'corriente': 0.0, 'vencida_30': 0.0, 'vencida_60': 0.0, 'vencida_90': 0.0}
        for v in credito_qs:
            saldo = v.saldo_por_cobrar()
            if saldo <= 0 or not v.fecha_vencimiento:
                continue
            dias = (hoy - v.fecha_vencimiento).days
            if dias <= 0:
                aging['corriente'] += saldo
            elif dias <= 30:
                aging['vencida_30'] += saldo
            elif dias <= 60:
                aging['vencida_60'] += saldo
            else:
                aging['vencida_90'] += saldo
        
        # ── KPI: Recuperación del mes anterior ───────────────────────────
        recuperacion_mes_anterior = float(
            PagoVenta.objects.filter(
                fecha_pago__range=[inicio_mes_anterior, fin_mes_anterior]
            ).aggregate(total=Sum('monto_pago'))['total'] or 0
        )
        
        # ── Top 5 clientes por volumen ───────────────────────────────────
        top_clientes = list(
            Ventas.objects.filter(
                fecha_salida_manifiesto__gte=inicio_año
            ).values('cliente__nombre').annotate(
                total_ventas=Sum('monto'),
                num_ventas=Count('id')
            ).order_by('-total_ventas')[:5]
        )
        
        return {
            'fecha_calculo': timezone.now().isoformat(),
            'dso_metrics': dso_metrics,
            'ventas_mes': ventas_mes,
            'vencidas': vencidas,
            'tasa_morosidad': tasa_morosidad,
            'cartera_aging': aging,
            'recuperacion_mes_anterior': recuperacion_mes_anterior,
            'top_clientes': top_clientes
        }


class VentasBalancesCache:
    """
    Cache para la vista de balances de ventas (build_ventas_balances_context).
    Cachea los datos computados (balances, métricas, gráficos) keyed por los
    parámetros de filtro del request. TTL: 5 minutos.
    Se invalida automáticamente al guardar/eliminar registros de Ventas.
    """

    CACHE_TIMEOUT = 300  # 5 minutos
    PREFIX = 'ventas_balances'

    # -------------------------------------------------------------------------
    # Helpers de serialización (date/datetime → JSON-safe y viceversa)
    # -------------------------------------------------------------------------

    @classmethod
    def _serialize(cls, obj):
        """Convierte date/datetime a markers JSON-serializables."""
        import datetime
        if isinstance(obj, list):
            return [cls._serialize(i) for i in obj]
        if isinstance(obj, dict):
            return {k: cls._serialize(v) for k, v in obj.items()}
        if isinstance(obj, datetime.datetime):
            return {'__dt__': obj.isoformat()}
        if isinstance(obj, datetime.date):
            return {'__d__': obj.isoformat()}
        return obj

    @classmethod
    def _deserialize(cls, obj):
        """Reconstruye date/datetime desde markers."""
        import datetime
        if isinstance(obj, list):
            return [cls._deserialize(i) for i in obj]
        if isinstance(obj, dict):
            if tuple(obj.keys()) == ('__dt__',):
                return datetime.datetime.fromisoformat(obj['__dt__'])
            if tuple(obj.keys()) == ('__d__',):
                return datetime.date.fromisoformat(obj['__d__'])
            return {k: cls._deserialize(v) for k, v in obj.items()}
        return obj

    # -------------------------------------------------------------------------
    # Cache key
    # -------------------------------------------------------------------------

    @classmethod
    def _make_key(cls, filter_params: dict) -> str:
        import hashlib
        key_str = '&'.join(f'{k}={v}' for k, v in sorted(filter_params.items()))
        digest = hashlib.md5(key_str.encode()).hexdigest()
        return f'{cls.PREFIX}_{digest}'

    # -------------------------------------------------------------------------
    # API pública
    # -------------------------------------------------------------------------

    @classmethod
    def get(cls, filter_params: dict) -> Optional[Dict]:
        """Devuelve datos cacheados o None si no hay cache."""
        cache_key = cls._make_key(filter_params)
        data = cache.get(cache_key)
        if data is not None:
            try:
                return cls._deserialize(data)
            except Exception as e:
                logger.warning(f'VentasBalancesCache.get: error deserializando: {e}')
        return None

    @classmethod
    def set(cls, filter_params: dict, data: Dict):
        """Guarda datos computados en cache."""
        cache_key = cls._make_key(filter_params)
        try:
            serializable = cls._serialize(data)
            cache.set(cache_key, serializable, cls.CACHE_TIMEOUT)
            logger.debug(f'VentasBalancesCache: datos cacheados (key={cache_key})')
        except Exception as e:
            logger.warning(f'VentasBalancesCache.set: error serializando: {e}')

    @classmethod
    def invalidar(cls):
        """
        Invalida todo el cache de balances de ventas.
        Con django-redis usa delete_pattern; con LocMemCache deja que expiren por TTL.
        """
        try:
            if hasattr(cache, 'delete_pattern'):
                cache.delete_pattern(f'*{cls.PREFIX}_*')
                logger.debug('VentasBalancesCache: cache invalidado via delete_pattern')
            else:
                logger.debug('VentasBalancesCache: backend sin delete_pattern, TTL expirará naturalmente')
        except Exception as e:
            logger.warning(f'VentasBalancesCache.invalidar: {e}')


class ConciliacionCache:
    """
    Cache de la conciliación de CFDI por rango de fechas.

    ``conciliacion_global`` recorre todos los clientes activos y calcula su
    conciliación (varias consultas por cliente), por lo que cachear el
    resultado es la optimización de mayor impacto. TTL: 5 minutos.

    Se invalida al guardar/eliminar documentos CFDI, pagos, anticipos o ventas
    (ver ``ventas/signals.py``) usando ``delete_pattern`` en backends que lo
    soportan (Redis); con LocMemCache expira por TTL.
    """

    CACHE_TIMEOUT = 300  # 5 minutos
    PREFIX = 'conciliacion_cfdi'
    VERSION_KEY = f'{PREFIX}_version'

    @classmethod
    def _version(cls) -> int:
        try:
            return int(cache.get(cls.VERSION_KEY) or 1)
        except Exception:
            return 1

    @staticmethod
    def _clientes_token(cliente_id) -> str:
        """Parte de la key para uno o varios clientes (``'all'`` si ninguno).

        Acepta un id o una colección de ids; listas largas se resumen con un
        hash para no generar keys enormes.
        """
        if not cliente_id:
            return 'all'
        if isinstance(cliente_id, (list, tuple, set, frozenset)):
            ids = sorted({int(c) for c in cliente_id})
            token = '-'.join(str(c) for c in ids)
            if len(token) > 64:
                token = 'h' + hashlib.sha1(token.encode()).hexdigest()
            return token
        return str(cliente_id)

    @classmethod
    def _make_key(
        cls, fecha_inicio, fecha_fin, cliente_id=None, sucursal_id=None
    ) -> str:
        ini = fecha_inicio.isoformat() if fecha_inicio else 'all'
        fin = fecha_fin.isoformat() if fecha_fin else 'all'
        cli = cls._clientes_token(cliente_id)
        suc = sucursal_id or 'all'
        return f'{cls.PREFIX}_v{cls._version()}_{ini}_{fin}_{cli}_{suc}'

    @classmethod
    def get(
        cls, fecha_inicio, fecha_fin, cliente_id=None, sucursal_id=None
    ) -> Optional[list]:
        """Devuelve las filas cacheadas o ``None`` si no hay cache."""
        try:
            return cache.get(
                cls._make_key(
                    fecha_inicio, fecha_fin, cliente_id=cliente_id,
                    sucursal_id=sucursal_id,
                )
            )
        except Exception as e:
            logger.warning(f'ConciliacionCache.get: {e}')
            return None

    @classmethod
    def set(
        cls, fecha_inicio, fecha_fin, cliente_id, data: list,
        sucursal_id=None,
    ):
        """Guarda las filas de conciliación en cache."""
        try:
            cache.set(
                cls._make_key(
                    fecha_inicio, fecha_fin, cliente_id=cliente_id,
                    sucursal_id=sucursal_id,
                ),
                data, cls.CACHE_TIMEOUT,
            )
            logger.debug(
                'ConciliacionCache: resultado cacheado (%s → %s, cliente=%s, sucursal=%s)',
                fecha_inicio, fecha_fin, cliente_id, sucursal_id,
            )
        except Exception as e:
            logger.warning(f'ConciliacionCache.set: {e}')

    @classmethod
    def invalidar(cls):
        """Invalida el cache de conciliación subiendo su versión (O(1)).

        En lugar de recorrer las claves con ``delete_pattern``/``SCAN`` —costoso
        al guardar muchos documentos en una importación masiva— cada key incluye
        la versión; al subirla, todas las keys previas dejan de leerse y expiran
        solas por TTL.
        """
        try:
            cache.set(cls.VERSION_KEY, cls._version() + 1, None)
            logger.debug('ConciliacionCache: versión incrementada (cache invalidado)')
        except Exception as e:
            logger.warning(f'ConciliacionCache.invalidar: {e}')
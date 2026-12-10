"""Pantallas del cuadre automático de la conciliación contra el SAT.

Viven en ``ClienteAdmin``, junto a la conciliación:

* ``conciliacion/cuadre-sat/``: qué falta, valores por cliente y simulación.
* ``conciliacion/cuadre-sat/<id>/``: avance y resultado; desde una simulación
  terminada se aplica.
"""
from __future__ import annotations

import csv
from datetime import date

from django.conf import settings
from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.http import HttpResponse, HttpResponseRedirect, JsonResponse
from django.shortcuts import get_object_or_404
from django.template.response import TemplateResponse
from django.urls import path, reverse
from django.utils.http import urlencode

from .models import Cliente, EjecucionCuadreSAT
from .services import cuadre_importacion_service as importacion
from .services import cuadre_sat_service as cuadre

PERMISOS_APLICAR = ('ventas.add_ventas', 'ventas.add_documentocfdi', 'ventas.add_pagoventa', 'ventas.add_anticipo')
MAX_INDICE = 2 * 1024 * 1024


def _fecha(valor):
    try:
        return date.fromisoformat(valor) if valor else None
    except (TypeError, ValueError):
        return None


def _ids(valores):
    vistos = []
    for valor in valores:
        if str(valor).isdigit() and int(valor) not in vistos:
            vistos.append(int(valor))
    return vistos


def fecha_corte():
    return _fecha(getattr(settings, 'CUADRE_SAT_FECHA_CORTE', '')) or date(date.today().year, 1, 1)


class CuadreSATMixin:
    """Vistas del cuadre contra el SAT para ``ClienteAdmin``."""

    def get_urls(self):
        info = self.model._meta.app_label, self.model._meta.model_name
        vista = self.admin_site.admin_view
        return [
            path('conciliacion/cuadre-sat/', vista(self.cuadre_sat_view), name='%s_%s_cuadre_sat' % info),
            path('conciliacion/cuadre-sat/<int:pk>/', vista(self.cuadre_sat_ejecucion_view),
                 name='%s_%s_cuadre_sat_ejecucion' % info),
            path('conciliacion/cuadre-sat/<int:pk>/estado/', vista(self.cuadre_sat_estado_view),
                 name='%s_%s_cuadre_sat_estado' % info),
        ] + super().get_urls()

    # ── Permisos ──────────────────────────────────────────────────────────
    def _cuadre_exigir_vista(self, request):
        if not (self.has_view_permission(request)
                and request.user.has_perm('ventas.view_solicituddescargasat')):
            raise PermissionDenied

    @staticmethod
    def puede_aplicar_cuadre(user) -> bool:
        return user.has_perms(PERMISOS_APLICAR)

    # ── Preparar ──────────────────────────────────────────────────────────
    def cuadre_sat_view(self, request):
        self._cuadre_exigir_vista(request)
        importacion.marcar_interrumpidas()
        datos = request.POST if request.method == 'POST' else request.GET
        fecha_inicio = _fecha(datos.get('fecha_inicio')) or fecha_corte()
        fecha_fin = _fecha(datos.get('fecha_fin'))
        filtro_ids = _ids(datos.getlist('cliente_id'))

        plan = importacion.planear(fecha_inicio, fecha_fin, filtro_ids or None)
        resumen = importacion.resumen_plan(plan)
        ids = [pk for pk in resumen if pk]
        clientes = {c.pk: c for c in Cliente.objects.filter(pk__in=ids)}
        sugerido = importacion.sugerencias(ids)

        if request.method == 'POST':
            return self._cuadre_crear_simulacion(request, fecha_inicio, fecha_fin, filtro_ids, ids, plan)

        from catalogo.models import Producto, Sucursal
        from gastos.models import Cuenta

        filas = []
        for pk in sorted(ids, key=lambda k: clientes[k].nombre.upper() if k in clientes else ''):
            grupo = resumen[pk]
            filas.append({
                'cliente': clientes.get(pk),
                'total': grupo['total'],
                'por_cierre': grupo['por_cierre'],
                'por_tipo': dict(grupo['por_tipo']),
                'monedas': sorted(grupo['monedas'] or {'MXN'}),
                'sugerido': sugerido.get(pk, {}),
                'cuentas': [
                    {'moneda': m, 'id': (sugerido.get(pk, {}).get('cuentas') or {}).get(m),
                     'revisar': (m in grupo['monedas']
                                 and (sugerido.get(pk, {}).get('cuentas_origen') or {}).get(m) == 'general')}
                    for m in ('MXN', 'USD')
                ],
            })
        sin_cliente = {}
        for fila in plan:
            if not fila['cliente_id']:
                clave = (fila['rfc'], fila['receptor'])
                sin_cliente[clave] = sin_cliente.get(clave, 0) + 1
        context = dict(
            self.admin_site.each_context(request),
            title='Cuadrar con el SAT',
            opts=self.model._meta,
            fecha_inicio=fecha_inicio.isoformat(),
            fecha_fin=fecha_fin.isoformat() if fecha_fin else '',
            fecha_corte=fecha_corte().isoformat(),
            filtro_ids=filtro_ids,
            total=len(plan),
            por_cierre=sum(1 for f in plan if f['por_cierre']),
            filas=filas,
            sin_cliente=sorted(((rfc, nombre, n) for (rfc, nombre), n in sin_cliente.items()),
                               key=lambda x: -x[2]),
            cobertura=cuadre.cobertura_sat(),
            sucursales=Sucursal.objects.order_by('nombre'),
            cuentas=Cuenta.objects.select_related('id_banco').order_by('numero_cuenta'),
            productos=Producto.objects.filter(disponible=True).order_by('variedad'),
            recientes=EjecucionCuadreSAT.objects.select_related('creado_por')[:8],
            puede_aplicar=self.puede_aplicar_cuadre(request.user),
            conciliacion_url=self._cuadre_url_conciliacion(fecha_inicio, fecha_fin, filtro_ids),
        )
        return TemplateResponse(request, 'admin/ventas/cuadre_sat.html', context)

    @staticmethod
    def _cuadre_url_conciliacion(fecha_inicio, fecha_fin, cliente_ids):
        params = [('fecha_inicio', fecha_inicio.isoformat() if fecha_inicio else '')]
        if fecha_fin:
            params.append(('fecha_fin', fecha_fin.isoformat()))
        params += [('cliente_id', pk) for pk in cliente_ids or ()]
        return f"{reverse('admin:ventas_cliente_conciliacion')}?{urlencode(params)}"

    def _cuadre_crear_simulacion(self, request, fecha_inicio, fecha_fin, filtro_ids, ids, plan):
        incluidos = [pk for pk in ids if request.POST.get(f'incluir_{pk}')]
        valores = {}
        for pk in incluidos:
            valores[str(pk)] = {
                'sucursal': request.POST.get(f'sucursal_{pk}') or None,
                'producto': request.POST.get(f'producto_{pk}') or None,
                'cuentas': {m: request.POST.get(f'cuenta_{pk}_{m}') or None for m in ('MXN', 'USD')},
            }
        indice = {}
        archivo = request.FILES.get('indice')
        if archivo:
            if archivo.size > MAX_INDICE:
                messages.error(request, 'El índice CSV no debe pasar de 2 MB.')
                return HttpResponseRedirect(request.get_full_path())
            try:
                indice = importacion.leer_indice(archivo.read().decode('utf-8-sig'))
            except (UnicodeDecodeError, ValueError, csv.Error) as exc:
                messages.error(request, f'No se pudo leer el índice CSV: {exc}')
                return HttpResponseRedirect(request.get_full_path())
        if not incluidos and not indice:
            messages.error(request, 'Elige al menos un cliente para cuadrar.')
            return HttpResponseRedirect(request.get_full_path())
        excluidos = [pk for pk in ids if pk not in incluidos]
        # Los clientes que se quitaron salen del plan; los CFDI sin cliente
        # solo se listan si no hay filtro (siempre quedan en revisión).
        cliente_ids = incluidos if (excluidos or filtro_ids) else None
        ejecucion = EjecucionCuadreSAT.objects.create(
            modo=EjecucionCuadreSAT.Modo.SIMULAR,
            fecha_inicio=fecha_inicio, fecha_fin=fecha_fin,
            parametros={'cliente_ids': cliente_ids, 'clientes': valores, 'indice': indice,
                        'indice_nombre': archivo.name if archivo else ''},
            total=len(plan),
            creado_por=request.user,
        )
        importacion.lanzar(ejecucion)
        return HttpResponseRedirect(reverse('admin:ventas_cliente_cuadre_sat_ejecucion', args=[ejecucion.pk]))

    # ── Resultado ─────────────────────────────────────────────────────────
    def cuadre_sat_ejecucion_view(self, request, pk):
        self._cuadre_exigir_vista(request)
        importacion.marcar_interrumpidas()
        ejecucion = get_object_or_404(EjecucionCuadreSAT.objects.select_related('creado_por', 'origen'), pk=pk)
        if request.method == 'POST':
            return self._cuadre_aplicar(request, ejecucion)
        if request.GET.get('formato') == 'csv':
            return self._cuadre_csv(ejecucion)

        resultado = ejecucion.resultado or {}
        params = ejecucion.parametros or {}
        aplicacion = ejecucion.aplicaciones.order_by('-creado_en').first()
        context = dict(
            self.admin_site.each_context(request),
            title=f'Cuadre con el SAT · {ejecucion.get_modo_display()} #{ejecucion.pk}',
            opts=self.model._meta,
            ejecucion=ejecucion,
            resultado=resultado,
            resumen=resultado.get('resumen') or {},
            valores=self._cuadre_valores_legibles(params.get('clientes') or {}),
            indice_nombre=params.get('indice_nombre') or '',
            indice_total=len(params.get('indice') or {}),
            aplicacion=aplicacion,
            puede_aplicar=(
                ejecucion.modo == EjecucionCuadreSAT.Modo.SIMULAR
                and ejecucion.estado == EjecucionCuadreSAT.Estado.TERMINADA
                and (resultado.get('resumen') or {}).get('importados')
                and self.puede_aplicar_cuadre(request.user)
                and not (aplicacion and aplicacion.estado != EjecucionCuadreSAT.Estado.ERROR)
            ),
            estado_url=reverse('admin:ventas_cliente_cuadre_sat_estado', args=[ejecucion.pk]),
            nueva_url=self._cuadre_url_preparar(ejecucion),
            conciliacion_url=self._cuadre_url_conciliacion(
                ejecucion.fecha_inicio, ejecucion.fecha_fin, params.get('cliente_ids')),
            centro_sat_url=reverse('admin:ventas_solicituddescargasat_centro'),
        )
        return TemplateResponse(request, 'admin/ventas/cuadre_sat_ejecucion.html', context)

    @staticmethod
    def _cuadre_valores_legibles(valores: dict) -> list[dict]:
        from catalogo.models import Producto, Sucursal
        from gastos.models import Cuenta

        def nombres(modelo, ids):
            ids = {int(i) for i in ids if str(i or '').isdigit()}
            return {pk: str(obj) for pk, obj in modelo.objects.in_bulk(ids).items()}

        clientes = nombres(Cliente, valores)
        sucursales = nombres(Sucursal, [v.get('sucursal') for v in valores.values()])
        productos = nombres(Producto, [v.get('producto') for v in valores.values()])
        cuentas = nombres(Cuenta, [c for v in valores.values() for c in (v.get('cuentas') or {}).values()])

        def de(mapa, valor):
            return mapa.get(int(valor)) if str(valor or '').isdigit() else None

        return [{
            'cliente': clientes.get(int(k), f'Cliente {k}'),
            'sucursal': de(sucursales, v.get('sucursal')),
            'producto': de(productos, v.get('producto')),
            'cuentas': [(m, de(cuentas, c)) for m, c in sorted((v.get('cuentas') or {}).items())],
        } for k, v in valores.items()]

    @staticmethod
    def _cuadre_url_preparar(ejecucion):
        params = [('fecha_inicio', ejecucion.fecha_inicio.isoformat() if ejecucion.fecha_inicio else '')]
        if ejecucion.fecha_fin:
            params.append(('fecha_fin', ejecucion.fecha_fin.isoformat()))
        params += [('cliente_id', pk) for pk in (ejecucion.parametros or {}).get('cliente_ids') or ()]
        return f"{reverse('admin:ventas_cliente_cuadre_sat')}?{urlencode(params)}"

    def _cuadre_aplicar(self, request, simulacion):
        if not self.puede_aplicar_cuadre(request.user):
            raise PermissionDenied
        destino = reverse('admin:ventas_cliente_cuadre_sat_ejecucion', args=[simulacion.pk])
        if simulacion.modo != EjecucionCuadreSAT.Modo.SIMULAR or simulacion.estado != EjecucionCuadreSAT.Estado.TERMINADA:
            messages.error(request, 'Solo se aplica una simulación terminada.')
            return HttpResponseRedirect(destino)
        if simulacion.aplicaciones.exclude(estado=EjecucionCuadreSAT.Estado.ERROR).exists():
            messages.warning(request, 'Esta simulación ya se aplicó.')
            return HttpResponseRedirect(destino)
        if EjecucionCuadreSAT.objects.filter(
                modo=EjecucionCuadreSAT.Modo.APLICAR,
                estado__in=(EjecucionCuadreSAT.Estado.PENDIENTE, EjecucionCuadreSAT.Estado.EN_PROCESO)).exists():
            messages.error(request, 'Ya hay un cuadre aplicándose; espera a que termine.')
            return HttpResponseRedirect(destino)
        aplicacion = EjecucionCuadreSAT.objects.create(
            modo=EjecucionCuadreSAT.Modo.APLICAR,
            fecha_inicio=simulacion.fecha_inicio, fecha_fin=simulacion.fecha_fin,
            parametros=simulacion.parametros, total=simulacion.total,
            origen=simulacion, creado_por=request.user,
        )
        importacion.lanzar(aplicacion)
        return HttpResponseRedirect(reverse('admin:ventas_cliente_cuadre_sat_ejecucion', args=[aplicacion.pk]))

    def cuadre_sat_estado_view(self, request, pk):
        self._cuadre_exigir_vista(request)
        importacion.marcar_interrumpidas()
        ejecucion = get_object_or_404(EjecucionCuadreSAT, pk=pk)
        return JsonResponse({
            'estado': ejecucion.estado,
            'estado_label': ejecucion.get_estado_display(),
            'en_curso': ejecucion.en_curso,
            'procesados': ejecucion.procesados,
            'total': ejecucion.total,
        })

    @staticmethod
    def _cuadre_csv(ejecucion):
        respuesta = HttpResponse(content_type='text/csv; charset=utf-8')
        respuesta['Content-Disposition'] = f'attachment; filename="cuadre_sat_{ejecucion.pk}.csv"'
        respuesta.write('﻿')
        w = csv.writer(respuesta)
        w.writerow(['Resultado', 'UUID', 'Folio', 'Fecha', 'Tipo', 'Cliente', 'RFC', 'Total', 'Moneda',
                    'Motivo', 'Detalle', 'Por cierre'])
        resultado = ejecucion.resultado or {}
        for etiqueta, clave in (('Revisión', 'revision'), ('Importado', 'importados'), ('Omitido', 'omitidos')):
            for f in resultado.get(clave) or []:
                w.writerow([etiqueta, f.get('uuid'), f.get('folio'), f.get('fecha'), f.get('subtipo_label'),
                            f.get('cliente'), f.get('rfc'), f.get('total'), f.get('moneda'),
                            f.get('motivo', ''), f.get('detalle', ''), 'Sí' if f.get('por_cierre') else ''])
        return respuesta

"""Centro SAT: descarga masiva, explorador de CFDI, estado de CFDI y Lista 69-B.

Las vistas viven en un mixin que usa ``SolicitudDescargaSATAdmin``; así quedan
bajo ``/admin/ventas/solicituddescargasat/centro/`` con los permisos del modelo.
Todo lo que habla con el SAT y tarda (solicitar, verificar, descargar) lo hace
el hilo de ``sat_worker``; estas vistas solo encolan y reportan.
"""
from __future__ import annotations

import csv
import io
import re
import uuid as uuid_mod
import zipfile
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation

from django.conf import settings
from django.core.cache import cache
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db.models import Count, Q, Sum
from django.http import HttpResponse, HttpResponseRedirect, JsonResponse
from django.shortcuts import get_object_or_404
from django.template.loader import render_to_string
from django.template.response import TemplateResponse
from django.urls import path, reverse
from django.utils import timezone

from .models import CFDIDescargadoSAT, Cliente, DocumentoCFDI, SolicitudDescargaSAT
from .services import cuadre_sat_service as cuadre
from .services import sat_descarga_service as sat
from .services import sat_worker

RFC_RE = re.compile(r'^[A-ZÑ&]{3,4}\d{6}[A-Z0-9]{3}$')
UUID_RE = re.compile(r'^[0-9A-F]{8}-[0-9A-F]{4}-[0-9A-F]{4}-[0-9A-F]{4}-[0-9A-F]{12}$')
POR_PAGINA = 50
MAX_SELECCION = 2000
# Tipos que el sistema registra como ventas; nómina (N) y traslado (T) no se importan.
TIPOS_VENTA = ('I', 'E', 'P')
SESION_SELECCION = 'centro_sat_selecciones'

# Estaciones de la línea de avance de una solicitud.
ESTACIONES = ('Enviada', 'En el SAT', 'Lista', 'Descargada', 'Indexada')
SELLOS = {
    SolicitudDescargaSAT.Estado.RECHAZADA: ('Rechazada', 'malo'),
    SolicitudDescargaSAT.Estado.ERROR: ('Error', 'malo'),
    SolicitudDescargaSAT.Estado.VENCIDA: ('Vencida', 'malo'),
    SolicitudDescargaSAT.Estado.SIN_DATOS: ('Sin datos', 'neutro'),
}
SUBTIPOS = {
    'venta_exportacion': 'Factura de exportación',
    'venta_nacional': 'Factura nacional',
    'ingreso_servicio': 'Factura de servicio',
    'ingreso_mixto': 'Factura mixta',
    'remanente_anticipo': 'Anticipo',
    'nota_credito': 'Nota de crédito',
    'nota_cargo': 'Nota de cargo',
    'recibo_pago': 'REP',
}
TIPOS_COMPROBANTE = dict(SolicitudDescargaSAT.TipoComprobante.choices)
COMPLEMENTOS = (
    ('', 'Cualquiera'),
    ('pagos20', 'Pagos 2.0 (REP)'),
    ('cce20', 'Comercio exterior 2.0'),
    ('nomina12', 'Nómina 1.2'),
    ('cartaporte31', 'Carta Porte 3.1'),
    ('implocal', 'Impuestos locales'),
)


def _etapa(s: SolicitudDescargaSAT) -> dict:
    """Estación alcanzada, si está activa y el sello final de una solicitud."""
    E = SolicitudDescargaSAT.Estado
    if s.estado == E.ENVIANDO:
        alcanzada, activa = 0, True
    elif s.estado in (E.ACEPTADA, E.EN_PROCESO):
        alcanzada, activa = 1, True
    elif s.estado == E.TERMINADA:
        alcanzada, activa = 2, True
    elif s.estado == E.DESCARGADA:
        alcanzada, activa = (4, False) if s.cfdis_indexados else (3, True)
    elif s.estado == E.SIN_DATOS:
        alcanzada, activa = 2, False
    else:  # rechazada, error, vencida
        alcanzada, activa = (1 if s.id_solicitud else 0), False
    sello = SELLOS.get(s.estado)
    return {'alcanzada': alcanzada, 'activa': activa, 'sello': sello[0] if sello else '',
            'sello_tono': sello[1] if sello else ''}


def _resumen_filtros(s: SolicitudDescargaSAT) -> str:
    partes = []
    if s.uuid_buscado:
        return f'Folio fiscal {s.uuid_buscado}'
    if s.tipo_solicitud == SolicitudDescargaSAT.TipoSolicitud.METADATA:
        partes.append('metadatos')
        if s.estado_comprobante != SolicitudDescargaSAT.EstadoComprobante.VIGENTE:
            partes.append(s.get_estado_comprobante_display().lower())
    if s.tipo_comprobante:
        partes.append(TIPOS_COMPROBANTE.get(s.tipo_comprobante, s.tipo_comprobante).split(' (')[0].lower())
    if s.rfc_contraparte:
        partes.append(s.rfc_contraparte)
    if s.complemento:
        partes.append(s.complemento)
    return ' · '.join(partes)


def _periodo(s: SolicitudDescargaSAT) -> str:
    if s.uuid_buscado:
        return 'Un CFDI'
    if s.fecha_inicio == s.fecha_fin:
        return f'{s.fecha_inicio:%d %b %Y}'
    return f'{s.fecha_inicio:%d %b %Y} – {s.fecha_fin:%d %b %Y}'


def serializar_solicitud(s: SolicitudDescargaSAT) -> dict:
    paquetes = list(s.paquetes.all())
    return {
        'id': s.pk,
        'tipo': s.get_tipo_display().split(' (')[0],
        'tipo_clave': s.tipo,
        'periodo': _periodo(s),
        'desde': None if s.uuid_buscado else s.fecha_inicio.isoformat(),
        'hasta': None if s.uuid_buscado else s.fecha_fin.isoformat(),
        'filtros': _resumen_filtros(s),
        'estado': s.estado,
        'estado_texto': s.get_estado_display(),
        'mensaje': s.mensaje if s.estado not in (SolicitudDescargaSAT.Estado.DESCARGADA,) else '',
        'en_curso': s.en_curso,
        'numero_cfdis': s.numero_cfdis,
        'indexados': s.cfdis_indexados,
        'paquetes': len(paquetes),
        'paquetes_descargados': sum(1 for p in paquetes if p.descargado),
        'creado': s.creado_en.isoformat(),
        'verificado': s.ultima_verificacion.isoformat() if s.ultima_verificacion else None,
        'es_metadata': s.es_metadata,
        **_etapa(s),
    }


def _limite(valor, defecto=12, maximo=50):
    try:
        return max(1, min(int(valor), maximo))
    except (TypeError, ValueError):
        return defecto


def _decimal(valor):
    try:
        return Decimal(str(valor).replace(',', '').strip()) if str(valor or '').strip() else None
    except InvalidOperation:
        return None


def _fecha(valor):
    try:
        return date.fromisoformat((valor or '').strip()) if valor else None
    except ValueError:
        return None


def _cliente_de(valor):
    return Cliente.objects.filter(pk=int(valor)).first() if str(valor or '').isdigit() else None


class CentroSATMixin:
    """Vistas del Centro SAT para ``SolicitudDescargaSATAdmin``."""

    centro_template = 'admin/ventas/centro_sat.html'

    def get_urls(self):
        info = self.model._meta.app_label, self.model._meta.model_name
        vista = self.admin_site.admin_view
        return [
            path('centro/', vista(self.centro_view), name='%s_%s_centro' % info),
            path('centro/estado/', vista(self.centro_estado_view), name='%s_%s_centro_estado' % info),
            path('centro/solicitar/', vista(self.centro_solicitar_view), name='%s_%s_centro_solicitar' % info),
            path('centro/explorar/', vista(self.centro_explorar_view), name='%s_%s_centro_explorar' % info),
            path('centro/exportar/', vista(self.centro_exportar_view), name='%s_%s_centro_exportar' % info),
            path('centro/importar/', vista(self.centro_importar_view), name='%s_%s_centro_importar' % info),
            path('centro/xml/<int:pk>/', vista(self.centro_xml_view), name='%s_%s_centro_xml' % info),
            path('centro/validar/', vista(self.centro_validar_view), name='%s_%s_centro_validar' % info),
            path('centro/lista-69b/', vista(self.centro_69b_view), name='%s_%s_centro_69b' % info),
        ] + super().get_urls()

    # ── Permisos ──────────────────────────────────────────────────────────
    def _exigir_vista(self, request):
        if not self.has_view_permission(request):
            raise PermissionDenied

    def _exigir_alta(self, request):
        if not self.has_add_permission(request):
            raise PermissionDenied

    # ── Página ────────────────────────────────────────────────────────────
    def changelist_view(self, request, extra_context=None):
        # La lista del admin era una tabla vacía; el Centro SAT la sustituye.
        return HttpResponseRedirect(reverse('admin:ventas_solicituddescargasat_centro'))

    def centro_view(self, request):
        self._exigir_vista(request)
        sat_worker.despertar()
        firma = self._estado_firma()
        hoy = timezone.localdate()
        inicio_mes = hoy.replace(day=1)
        fin_mes_anterior = inicio_mes - timedelta(days=1)
        trimestre = date(hoy.year, 3 * ((hoy.month - 1) // 3) + 1, 1)
        indexados = CFDIDescargadoSAT.objects.all()
        en_sistema = self._en_sistema_q()
        contrapartes = self._contrapartes()
        tab = request.GET.get('tab') or 'descargar'
        context = dict(
            self.admin_site.each_context(request),
            title='Centro SAT',
            opts=self.model._meta,
            tab=tab if tab in ('descargar', 'explorar', 'validar', 'lista69b') else 'descargar',
            firma=firma,
            puede_solicitar=self.has_add_permission(request),
            hoy=hoy.isoformat(),
            atajos=[
                ('Este mes', inicio_mes, hoy),
                ('Mes anterior', fin_mes_anterior.replace(day=1), fin_mes_anterior),
                ('Trimestre', trimestre, hoy),
                ('Este año', date(hoy.year, 1, 1), hoy),
                ('Últimos 7 días', hoy - timedelta(days=6), hoy),
            ],
            tipos_comprobante=SolicitudDescargaSAT.TipoComprobante.choices,
            estados_comprobante=SolicitudDescargaSAT.EstadoComprobante.choices,
            complementos=COMPLEMENTOS,
            subtipos=SUBTIPOS,
            contrapartes=contrapartes,
            total_indexados=indexados.count(),
            total_faltan=indexados.filter(estatus='Vigente', tipo_comprobante__in=TIPOS_VENTA)
            .annotate(_en=en_sistema).filter(_en=False).exclude(archivo='').count(),
            solicitudes_en_curso=SolicitudDescargaSAT.objects.filter(
                estado__in=SolicitudDescargaSAT.ESTADOS_EN_CURSO).count(),
            solicitudes_explorables=[
                (s.pk, f'{s} · {s.get_tipo_display().split(" (")[0]}')
                for s in SolicitudDescargaSAT.objects.filter(cfdis_indexados__gt=0).order_by('-creado_en')[:30]
            ],
            urls={
                'estado': reverse('admin:ventas_solicituddescargasat_centro_estado'),
                'solicitar': reverse('admin:ventas_solicituddescargasat_centro_solicitar'),
                'explorar': reverse('admin:ventas_solicituddescargasat_centro_explorar'),
                'exportar': reverse('admin:ventas_solicituddescargasat_centro_exportar'),
                'importar': reverse('admin:ventas_solicituddescargasat_centro_importar'),
                'validar': reverse('admin:ventas_solicituddescargasat_centro_validar'),
                'lista69b': reverse('admin:ventas_solicituddescargasat_centro_69b'),
            },
        )
        return TemplateResponse(request, self.centro_template, context)

    @staticmethod
    def _estado_firma() -> dict:
        if not sat.esta_configurado():
            return {'ok': False, 'mensaje': 'Falta configurar la e.firma (variables SAT_EFIRMA_*).'}
        clave = 'sat:firma:rfc'
        rfc = cache.get(clave)
        if rfc is None:
            try:
                rfc = sat.validar_configuracion()
            except sat.ConfiguracionSATError as exc:
                return {'ok': False, 'mensaje': str(exc)}
            cache.set(clave, rfc, 600)
        return {'ok': True, 'rfc': rfc}

    @staticmethod
    def _contrapartes() -> list[dict]:
        """Clientes del sistema y contrapartes vistas en los CFDI descargados."""
        vistos = {}
        for c in Cliente.objects.exclude(rfc__isnull=True).exclude(rfc='').order_by('nombre')[:500]:
            vistos.setdefault((c.rfc.upper(), c.nombre.upper()), {'rfc': c.rfc.upper(), 'nombre': c.nombre, 'origen': 'Cliente'})
        for fila in (CFDIDescargadoSAT.objects.filter(tipo_descarga='recibidos')
                     .values('emisor_rfc', 'emisor_nombre').annotate(n=Count('id')).order_by('-n')[:300]):
            clave = (fila['emisor_rfc'].upper(), fila['emisor_nombre'].upper())
            vistos.setdefault(clave, {'rfc': fila['emisor_rfc'], 'nombre': fila['emisor_nombre'], 'origen': 'Proveedor'})
        return sorted(vistos.values(), key=lambda c: (c['origen'], c['nombre']))

    # ── Estado en vivo ────────────────────────────────────────────────────
    def centro_estado_view(self, request):
        self._exigir_vista(request)
        activo = sat_worker.despertar()
        recientes = (SolicitudDescargaSAT.objects.prefetch_related('paquetes')
                     .order_by('-creado_en')[:_limite(request.GET.get('limite'))])
        en_curso = SolicitudDescargaSAT.objects.filter(estado__in=SolicitudDescargaSAT.ESTADOS_EN_CURSO).count()
        return JsonResponse({
            'en_curso': en_curso,
            'trabajando': activo or sat_worker.activo(),
            'automatico': bool(settings.SAT_WORKER_AUTOSTART),
            'solicitudes': [serializar_solicitud(s) for s in recientes],
            'centro': reverse('admin:ventas_solicituddescargasat_centro'),
            'ahora': timezone.now().isoformat(),
        })

    # ── Solicitar ─────────────────────────────────────────────────────────
    def centro_solicitar_view(self, request):
        if request.method != 'POST':
            return JsonResponse({'ok': False, 'error': 'Método no permitido.'}, status=405)
        self._exigir_alta(request)
        datos = request.POST
        errores = {}
        tipo = datos.get('tipo') or SolicitudDescargaSAT.Tipo.EMITIDOS
        if tipo not in SolicitudDescargaSAT.Tipo.values:
            errores['tipo'] = 'Elige emitidos o recibidos.'
        tipo_solicitud = datos.get('tipo_solicitud') or SolicitudDescargaSAT.TipoSolicitud.CFDI
        if tipo_solicitud not in SolicitudDescargaSAT.TipoSolicitud.values:
            errores['tipo_solicitud'] = 'Elige XML o metadatos.'
        uuid_buscado = (datos.get('uuid_buscado') or '').strip().upper()
        if uuid_buscado and not UUID_RE.match(uuid_buscado):
            errores['uuid_buscado'] = 'El folio fiscal debe tener el formato 8-4-4-4-12 (36 caracteres).'
        hoy = timezone.localdate()
        inicio, fin = _fecha(datos.get('fecha_inicio')), _fecha(datos.get('fecha_fin'))
        if uuid_buscado:
            inicio = fin = hoy
        else:
            if not inicio:
                errores['fecha_inicio'] = 'Indica la fecha inicial.'
            if not fin:
                errores['fecha_fin'] = 'Indica la fecha final.'
            if inicio and fin:
                try:
                    sat.validar_periodo(inicio, fin)
                except ValueError as exc:
                    errores['fecha_fin'] = str(exc)
        rfc = (datos.get('rfc_contraparte') or '').strip().upper()
        if rfc and not RFC_RE.match(rfc):
            errores['rfc_contraparte'] = 'El RFC no tiene un formato válido (12 o 13 caracteres).'
        tipo_comprobante = datos.get('tipo_comprobante') or ''
        if tipo_comprobante and tipo_comprobante not in SolicitudDescargaSAT.TipoComprobante.values:
            errores['tipo_comprobante'] = 'Tipo de comprobante no válido.'
        estado_comprobante = datos.get('estado_comprobante') or SolicitudDescargaSAT.EstadoComprobante.VIGENTE
        if tipo_solicitud == SolicitudDescargaSAT.TipoSolicitud.CFDI:
            estado_comprobante = SolicitudDescargaSAT.EstadoComprobante.VIGENTE
        elif estado_comprobante not in SolicitudDescargaSAT.EstadoComprobante.values:
            errores['estado_comprobante'] = 'Estado no válido.'
        complemento = (datos.get('complemento') or '').strip()
        if complemento and complemento not in dict(COMPLEMENTOS):
            errores['complemento'] = 'Complemento no reconocido.'
        if not sat.esta_configurado():
            errores['__all__'] = 'Falta configurar la e.firma de la empresa; pide al administrador que la cargue.'
        if errores:
            return JsonResponse({'ok': False, 'errores': errores}, status=422)

        filtros = dict(tipo_solicitud=tipo_solicitud, tipo_comprobante=tipo_comprobante,
                       complemento=complemento, uuid_buscado=uuid_buscado)
        repetida = sat.solicitud_abierta(tipo, inicio, fin, rfc, **filtros)
        if repetida:
            return JsonResponse({
                'ok': False,
                'errores': {'__all__': 'Ya hay una solicitud igual en curso; sigue su avance en la cola.'},
                'solicitud': repetida.pk,
            }, status=409)
        solicitud = SolicitudDescargaSAT.objects.create(
            tipo=tipo, fecha_inicio=inicio, fecha_fin=fin, rfc_contraparte=rfc,
            estado_comprobante=estado_comprobante, estado=SolicitudDescargaSAT.Estado.ENVIANDO,
            creado_por=request.user, **filtros,
        )
        en_segundo_plano = sat_worker.despertar()
        return JsonResponse({
            'ok': True,
            'solicitud': serializar_solicitud(solicitud),
            'segundo_plano': en_segundo_plano,
            'mensaje': (
                'Solicitud en cola. Puedes seguir trabajando: te avisaremos cuando el SAT entregue los CFDI.'
                if en_segundo_plano else
                'Solicitud en cola. El proceso automático está apagado; se enviará con el cron del servidor.'
            ),
        }, status=201)

    # ── Explorar ──────────────────────────────────────────────────────────
    @staticmethod
    def _en_sistema_q():
        return cuadre.en_sistema_q()

    def _cfdis_filtrados(self, params):
        qs = CFDIDescargadoSAT.objects.annotate(en_sistema=self._en_sistema_q())
        if params.get('solicitud'):
            qs = qs.filter(paquete__solicitud_id=params.get('solicitud'))
        cliente = _cliente_de(params.get('cliente'))
        if params.get('cliente'):
            # Mismo criterio que el cuadre de la conciliación: RFC exacto, o
            # NumRegIdTrib para el RFC genérico de extranjero.
            qs = qs.filter(cuadre.filtro_receptor(cliente)) if cliente else qs.none()
        if params.get('tipo_descarga') in SolicitudDescargaSAT.Tipo.values:
            qs = qs.filter(tipo_descarga=params['tipo_descarga'])
        q = (params.get('q') or '').strip()
        if q:
            qs = qs.filter(
                Q(receptor_nombre__icontains=q) | Q(receptor_rfc__icontains=q)
                | Q(emisor_nombre__icontains=q) | Q(emisor_rfc__icontains=q)
                | Q(uuid__icontains=q) | Q(folio__icontains=q)
            )
        producto = (params.get('producto') or '').strip()
        if producto:
            for termino in producto.split():
                qs = qs.filter(Q(conceptos__icontains=termino) | Q(claves_prodserv__icontains=termino))
        subtipo = params.get('subtipo') or ''
        if subtipo in SUBTIPOS:
            qs = qs.filter(subtipo=subtipo)
        elif subtipo in TIPOS_COMPROBANTE:
            qs = qs.filter(tipo_comprobante=subtipo)
        sistema = params.get('sistema') or ''
        if sistema == 'faltan':
            qs = qs.filter(en_sistema=False, estatus='Vigente', tipo_comprobante__in=TIPOS_VENTA)
        elif sistema == 'cargados':
            qs = qs.filter(en_sistema=True)
        if params.get('estatus') in ('Vigente', 'Cancelado'):
            qs = qs.filter(estatus=params['estatus'])
        if params.get('moneda') in ('MXN', 'USD'):
            qs = qs.filter(moneda=params['moneda'])
        minimo, maximo = _decimal(params.get('monto_min')), _decimal(params.get('monto_max'))
        if minimo is not None:
            qs = qs.filter(total__gte=minimo)
        if maximo is not None:
            qs = qs.filter(total__lte=maximo)
        desde, hasta = _fecha(params.get('desde')), _fecha(params.get('hasta'))
        if desde:
            qs = qs.filter(fecha_emision__date__gte=desde)
        if hasta:
            qs = qs.filter(fecha_emision__date__lte=hasta)
        orden = {
            'fecha': 'fecha_emision', '-fecha': '-fecha_emision', 'total': 'total', '-total': '-total',
            'folio': 'folio', '-folio': '-folio', 'contraparte': 'receptor_nombre', '-contraparte': '-receptor_nombre',
        }.get(params.get('orden') or '-fecha', '-fecha_emision')
        return qs.order_by(orden, 'uuid')

    def centro_explorar_view(self, request):
        self._exigir_vista(request)
        qs = self._cfdis_filtrados(request.GET)
        # XXX es la "moneda" de los REP (total 0): no suma nada útil.
        totales = {
            fila['moneda']: fila['suma']
            for fila in qs.exclude(moneda__in=('', 'XXX')).order_by().values('moneda').annotate(suma=Sum('total'))
        }
        pagina = Paginator(qs.select_related('paquete__solicitud'), POR_PAGINA).get_page(request.GET.get('pagina'))
        html = render_to_string('admin/ventas/partials/centro_sat_cfdis.html', {
            'pagina': pagina,
            'subtipos': SUBTIPOS,
            'tipos_comprobante': TIPOS_COMPROBANTE,
            'tipos_venta': TIPOS_VENTA,
            'orden': request.GET.get('orden') or '-fecha',
        }, request=request)
        cliente = _cliente_de(request.GET.get('cliente'))
        return JsonResponse({
            'html': html,
            'cliente': cliente.nombre if cliente else '',
            'total': pagina.paginator.count,
            'faltan': qs.filter(en_sistema=False, estatus='Vigente', tipo_comprobante__in=TIPOS_VENTA)
            .exclude(archivo='').count(),
            'totales': {k: f'{v:,.2f}' for k, v in totales.items() if v is not None},
        })

    def centro_exportar_view(self, request):
        """CSV o ZIP de los CFDI filtrados (o de los seleccionados)."""
        self._exigir_vista(request)
        qs = self._cfdis_filtrados(request.GET)
        ids = [i for i in request.GET.getlist('id') if i.isdigit()]
        if ids:
            qs = qs.filter(pk__in=ids)
        formato = request.GET.get('formato') or 'csv'
        marca = timezone.localtime().strftime('%Y%m%d-%H%M')
        if formato == 'zip':
            ids_xml = list(qs.exclude(archivo='').values_list('pk', flat=True)[:MAX_SELECCION])
            buffer = io.BytesIO()
            with zipfile.ZipFile(buffer, 'w', zipfile.ZIP_DEFLATED) as zf:
                for nombre, contenido, _ in sat.archivos_de_cfdis(ids_xml):
                    zf.writestr(nombre, contenido)
            respuesta = HttpResponse(buffer.getvalue(), content_type='application/zip')
            respuesta['Content-Disposition'] = f'attachment; filename="cfdi_sat_{marca}.zip"'
            return respuesta
        respuesta = HttpResponse(content_type='text/csv; charset=utf-8')
        respuesta['Content-Disposition'] = f'attachment; filename="cfdi_sat_{marca}.csv"'
        respuesta.write('﻿')
        w = csv.writer(respuesta)
        w.writerow(['UUID', 'Tipo', 'Documento', 'Fecha', 'Serie', 'Folio', 'RFC emisor', 'Emisor',
                    'RFC receptor', 'Receptor', 'Total', 'Moneda', 'Método', 'Estatus', 'En sistema', 'Conceptos'])
        for c in qs[:20000]:
            w.writerow([c.uuid, c.get_tipo_descarga_display().split(' (')[0],
                        SUBTIPOS.get(c.subtipo) or TIPOS_COMPROBANTE.get(c.tipo_comprobante, c.tipo_comprobante),
                        timezone.localtime(c.fecha_emision).strftime('%Y-%m-%d %H:%M') if c.fecha_emision else '',
                        c.serie, c.folio, c.emisor_rfc, c.emisor_nombre, c.receptor_rfc, c.receptor_nombre,
                        f'{c.total:.2f}', c.moneda, c.metodo_pago, c.estatus,
                        ('Sí' if c.en_sistema else 'No') if c.tipo_comprobante in TIPOS_VENTA else 'No aplica',
                        c.conceptos[:500]])
        return respuesta

    def centro_xml_view(self, request, pk):
        self._exigir_vista(request)
        cfdi = get_object_or_404(CFDIDescargadoSAT.objects.select_related('paquete'), pk=pk)
        contenido = sat.xml_de_cfdi(cfdi)
        if contenido is None:
            return HttpResponse('Este CFDI viene de metadatos: el SAT no entregó su XML.', status=404,
                                content_type='text/plain; charset=utf-8')
        respuesta = HttpResponse(contenido, content_type='application/xml')
        disposicion = 'inline' if request.GET.get('ver') else 'attachment'
        respuesta['Content-Disposition'] = f'{disposicion}; filename="{cfdi.uuid}.xml"'
        return respuesta

    def centro_importar_view(self, request):
        """Manda una selección de CFDI a la pantalla de revisión de la importación masiva."""
        if request.method != 'POST':
            return HttpResponseRedirect(reverse('admin:ventas_solicituddescargasat_centro') + '?tab=explorar')
        self._exigir_vista(request)
        pedidos = [int(i) for i in request.POST.getlist('id') if i.isdigit()][:MAX_SELECCION]
        ids = list(CFDIDescargadoSAT.objects.filter(pk__in=pedidos, tipo_comprobante__in=TIPOS_VENTA)
                   .exclude(archivo='').values_list('pk', flat=True))
        if not pedidos and request.POST.get('todos_filtrados'):
            ids = list(self._cfdis_filtrados(request.POST)
                       .filter(en_sistema=False, estatus='Vigente', tipo_comprobante__in=TIPOS_VENTA)
                       .exclude(archivo='').values_list('pk', flat=True)[:MAX_SELECCION])
        if not ids:
            return JsonResponse({'ok': False, 'error': 'Selecciona al menos una factura, nota o REP con XML; la nómina y los traslados no se importan.'}, status=422)
        # En la sesión (no en caché): es del usuario y sobrevive a las limpiezas de caché.
        token = uuid_mod.uuid4().hex
        guardadas = dict(list(request.session.get(SESION_SELECCION, {}).items())[-4:])
        guardadas[token] = ids
        request.session[SESION_SELECCION] = guardadas
        return JsonResponse({
            'ok': True,
            'url': f"{reverse('admin:ventas_importar_cfdi_masivo')}?sat_seleccion={token}",
            'total': len(ids),
        })

    # ── Validar estado ────────────────────────────────────────────────────
    def centro_validar_view(self, request):
        if request.method != 'POST':
            return JsonResponse({'ok': False, 'error': 'Método no permitido.'}, status=405)
        self._exigir_vista(request)
        uuid = (request.POST.get('uuid') or '').strip().upper()
        if not UUID_RE.match(uuid):
            return JsonResponse({'ok': False, 'errores': {'uuid': 'Escribe el folio fiscal completo (36 caracteres).'}}, status=422)
        emisor = (request.POST.get('rfc_emisor') or '').strip().upper()
        receptor = (request.POST.get('rfc_receptor') or '').strip().upper()
        total = request.POST.get('total') or ''
        origen = 'captura'
        if not (emisor and receptor and total):
            conocido = CFDIDescargadoSAT.objects.filter(uuid=uuid).first()
            if conocido:
                emisor, receptor, total, origen = conocido.emisor_rfc, conocido.receptor_rfc, conocido.total, 'descargados'
            else:
                doc = DocumentoCFDI.objects.filter(uuid=uuid).select_related('cliente').first()
                firma = self._estado_firma()
                if doc and firma.get('ok') and doc.cliente and doc.cliente.rfc:
                    emisor, receptor, total, origen = firma['rfc'], doc.cliente.rfc, doc.monto.amount, 'sistema'
        faltantes = {}
        if not RFC_RE.match(emisor or ''):
            faltantes['rfc_emisor'] = 'Indica el RFC del emisor.'
        if not RFC_RE.match(receptor or ''):
            faltantes['rfc_receptor'] = 'Indica el RFC del receptor.'
        if _decimal(total) is None:
            faltantes['total'] = 'Indica el total del CFDI.'
        if faltantes:
            return JsonResponse({
                'ok': False, 'errores': faltantes,
                'aviso': 'No encontramos este UUID entre lo descargado ni en el sistema; captura los datos del CFDI.',
            }, status=422)
        try:
            resultado = sat.consultar_estado(emisor, receptor, total, uuid)
        except sat.DescargaSATError as exc:
            return JsonResponse({'ok': False, 'errores': {'__all__': str(exc)}}, status=502)
        estado = (resultado.get('Estado') or '').strip()
        if estado in ('Vigente', 'Cancelado'):
            # Lo descargado se queda al día con lo que acaba de responder el SAT.
            CFDIDescargadoSAT.objects.filter(uuid=uuid).update(estatus=estado)
        return JsonResponse({
            'ok': True,
            'uuid': uuid, 'rfc_emisor': emisor, 'rfc_receptor': receptor, 'total': f'{_decimal(total):,.2f}',
            'origen': origen,
            'estado': estado or 'Sin respuesta',
            'codigo': resultado.get('CodigoEstatus') or '',
            'cancelable': resultado.get('EsCancelable') or '',
            'estatus_cancelacion': resultado.get('EstatusCancelacion') or '',
            'efos': resultado.get('ValidacionEFOS') or '',
            'en_sistema': DocumentoCFDI.objects.filter(uuid=uuid).exists(),
            'consultado': timezone.now().isoformat(),
        })

    # ── Lista 69-B ────────────────────────────────────────────────────────
    def centro_69b_view(self, request):
        if request.method != 'POST':
            return JsonResponse({'ok': False, 'error': 'Método no permitido.'}, status=405)
        self._exigir_vista(request)
        if request.POST.get('alcance') == 'contrapartes':
            rfcs = {c['rfc'] for c in self._contrapartes() if c['rfc'] and c['rfc'] not in ('XEXX010101000', 'XAXX010101000')}
        else:
            rfcs = set(re.split(r'[\s,;]+', (request.POST.get('rfcs') or '').upper()))
        rfcs = sorted(r for r in rfcs if r)
        invalidos = [r for r in rfcs if not RFC_RE.match(r)]
        if not rfcs:
            return JsonResponse({'ok': False, 'errores': {'rfcs': 'Escribe al menos un RFC.'}}, status=422)
        if invalidos:
            return JsonResponse({'ok': False, 'errores': {'rfcs': f"RFC con formato inválido: {', '.join(invalidos[:5])}"}}, status=422)
        try:
            datos = sat.revisar_69b(rfcs[:1000])
        except sat.DescargaSATError as exc:
            return JsonResponse({'ok': False, 'errores': {'__all__': str(exc)}}, status=502)
        nombres = {c['rfc']: c['nombre'] for c in self._contrapartes()}
        for fila in datos['resultados']:
            fila['nombre_sistema'] = nombres.get(fila['rfc'], '')
        datos['resultados'].sort(key=lambda f: (not f['situacion'], f['rfc']))
        return JsonResponse({'ok': True, **datos, 'revisados': len(datos['resultados']),
                             'en_lista': sum(1 for f in datos['resultados'] if f['situacion'])})


def archivos_de_seleccion(token: str, request) -> list[tuple[str, bytes, str]]:
    """XML de una selección hecha en el Centro SAT (para la importación masiva)."""
    ids = request.session.get(SESION_SELECCION, {}).get(token)
    if not ids:
        raise sat.DescargaSATError('La selección expiró; vuelve a elegir los CFDI en el Centro SAT.')
    return sat.archivos_de_cfdis(ids)

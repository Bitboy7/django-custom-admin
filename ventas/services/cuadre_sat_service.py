"""Cuadre de la conciliación contra los CFDI emitidos que trajo el SAT.

La conciliación por cliente solo ve ``DocumentoCFDI``: lo que no se cargó al
sistema no aparece y el saldo luce correcto aunque falten facturas. Este
servicio compara por UUID el índice de la Descarga Masiva
(``CFDIDescargadoSAT``) contra el sistema y devuelve, por cliente y moneda, qué
falta y cuánto pesa.

Reglas del cuadre:

- Solo emitidos **vigentes** de ingreso, egreso y pago. La nómina y los
  traslados no son ventas.
- Facturas y notas se ubican por su fecha de emisión (hora local); los REP,
  por la ``FechaPago`` de cada pago, igual que la conciliación.
- Cada moneda se suma por separado; nunca se convierte.
- El receptor se identifica por RFC. Con RFC genérico de extranjero
  (XEXX010101000) se usa el ``NumRegIdTrib``; público en general queda sin
  cliente.

También completa el sistema con lo que ya está en los ZIP del SAT: adjunta el
XML a documentos que no lo tienen (mismo UUID). El detalle de REP se completa
después con ``backfill_cfdi_detalle_reps``, que lee ese XML.
"""
from __future__ import annotations

import logging
import re
from collections import defaultdict
from datetime import date, datetime, time
from decimal import Decimal, InvalidOperation

from django.core.files.base import ContentFile
from django.db.models import Exists, Max, Min, OuterRef, Q
from django.utils import timezone

from ..models import Anticipo, CFDIDescargadoSAT, Cliente, DocumentoCFDI, SolicitudDescargaSAT

logger = logging.getLogger(__name__)

TIPOS_CUADRE = ('I', 'E', 'P')
RFC_PUBLICO_GENERAL = Cliente.RFC_GENERICO_NACIONAL
RFC_EXTRANJERO = Cliente.RFC_GENERICO_EXTRANJERO

# Columna de la conciliación a la que afecta cada CFDI faltante.
CONCEPTOS = {
    'facturado': 'Facturado',
    'notas_cargo': 'Notas de cargo',
    'notas_credito': 'Notas de crédito',
    'anticipos': 'Anticipos',
    'rep': 'Pagos (REP)',
}
_SUBTIPO_CONCEPTO = {
    'nota_cargo': 'notas_cargo',
    'remanente_anticipo': 'anticipos',
}


def en_sistema_q():
    """El UUID ya existe como DocumentoCFDI o como CFDI de un anticipo vigente."""
    return Exists(DocumentoCFDI.objects.filter(uuid=OuterRef('uuid'))) | Exists(
        Anticipo.objects.filter(uuid_cfdi=OuterRef('uuid')).exclude(estado_anticipo='Cancelado'))


def _decimal(valor) -> Decimal:
    try:
        return Decimal(str(valor if valor not in (None, '') else '0'))
    except (InvalidOperation, TypeError, ValueError):
        return Decimal('0')


def _fecha(valor) -> date | None:
    if isinstance(valor, datetime):
        return valor.date()
    if isinstance(valor, date):
        return valor
    try:
        return date.fromisoformat(str(valor)[:10]) if valor else None
    except ValueError:
        return None


def _en_rango(fecha, inicio, fin) -> bool:
    if fecha is None:
        return not (inicio or fin)
    return not ((inicio and fecha < inicio) or (fin and fecha > fin))


def _inicio_dia(dia: date) -> datetime:
    return timezone.make_aware(datetime.combine(dia, time.min), timezone.get_default_timezone())


def _fin_dia(dia: date) -> datetime:
    return timezone.make_aware(datetime.combine(dia, time.max), timezone.get_default_timezone())


class ResolutorClientes:
    """Asigna el receptor de un CFDI a un Cliente sin adivinar.

    Un RFC (o NumRegIdTrib de extranjero) que corresponde a más de un cliente
    se trata como no resuelto: asignarlo a cualquiera inflaría a uno y
    escondería la diferencia del otro.
    """

    def __init__(self):
        por_rfc, por_id = defaultdict(set), defaultdict(set)
        for pk, rfc, id_trib in Cliente.objects.values_list('pk', 'rfc', 'numero_registro_fiscal'):
            rfc = (rfc or '').strip().upper()
            if rfc and rfc not in (RFC_PUBLICO_GENERAL, RFC_EXTRANJERO):
                por_rfc[rfc].add(pk)
            if id_trib:
                por_id[id_trib.strip().upper()].add(pk)
        self._rfc = {k: next(iter(v)) for k, v in por_rfc.items() if len(v) == 1}
        self._id = {k: next(iter(v)) for k, v in por_id.items() if len(v) == 1}

    def cliente_id(self, rfc: str, id_trib: str = '') -> int | None:
        rfc = (rfc or '').strip().upper()
        if rfc == RFC_EXTRANJERO:
            return self._id.get(re.sub(r'[^A-Z0-9]', '', (id_trib or '').upper()))
        if rfc == RFC_PUBLICO_GENERAL:
            return None
        return self._rfc.get(rfc)


def filtro_receptor(cliente: Cliente) -> Q:
    """Q sobre ``CFDIDescargadoSAT`` con los CFDI cuyo receptor es ``cliente``."""
    rfc = (cliente.rfc or '').strip().upper()
    if rfc == RFC_EXTRANJERO and cliente.numero_registro_fiscal:
        return Q(receptor_rfc=RFC_EXTRANJERO, receptor_id_trib__iexact=cliente.numero_registro_fiscal)
    if rfc and rfc not in (RFC_PUBLICO_GENERAL, RFC_EXTRANJERO):
        return Q(receptor_rfc__iexact=rfc)
    return Q(pk__in=[])


def cobertura_sat() -> dict | None:
    """Periodo cubierto por descargas de emitidos ya terminadas (XML)."""
    datos = SolicitudDescargaSAT.objects.filter(
        tipo=SolicitudDescargaSAT.Tipo.EMITIDOS,
        tipo_solicitud=SolicitudDescargaSAT.TipoSolicitud.CFDI,
        estado=SolicitudDescargaSAT.Estado.DESCARGADA,
        uuid_buscado='', rfc_contraparte='', tipo_comprobante='', complemento='',
    ).aggregate(desde=Min('fecha_inicio'), hasta=Max('fecha_fin'), ultima=Max('actualizado_en'))
    if not datos['desde']:
        return None
    return datos


def _movimientos(cfdi: CFDIDescargadoSAT, inicio, fin):
    """(concepto, moneda, monto) que el CFDI aporta dentro del periodo."""
    if cfdi.tipo_comprobante == 'P':
        for pago in (cfdi.detalle or {}).get('pagos') or []:
            if not _en_rango(_fecha(pago.get('fecha_pago')), inicio, fin):
                continue
            for docto in pago.get('doctos') or []:
                monto = _decimal(docto.get('imp_pagado'))
                if monto:
                    yield 'rep', docto.get('moneda') or pago.get('moneda') or 'MXN', monto
        return
    if not _en_rango(timezone.localtime(cfdi.fecha_emision).date() if cfdi.fecha_emision else None, inicio, fin):
        return
    concepto = 'notas_credito' if cfdi.tipo_comprobante == 'E' else _SUBTIPO_CONCEPTO.get(cfdi.subtipo, 'facturado')
    yield concepto, cfdi.moneda or 'MXN', cfdi.total


def _nuevo_grupo():
    return {'total': 0, 'por_tipo': defaultdict(int), 'montos': defaultdict(lambda: defaultdict(Decimal))}


def _cerrar_grupo(grupo) -> dict:
    return {
        'total': grupo['total'],
        'por_tipo': dict(grupo['por_tipo']),
        # {concepto: {moneda: float}} en el orden de las columnas de la conciliación.
        'montos': [
            {'concepto': clave, 'etiqueta': CONCEPTOS[clave],
             'monedas': {m: float(v) for m, v in sorted(grupo['montos'][clave].items())}}
            for clave in CONCEPTOS if grupo['montos'].get(clave)
        ],
    }


def faltantes_qs():
    """Emitidos vigentes de ingreso, egreso o pago, con XML, que no están en el sistema."""
    return (
        CFDIDescargadoSAT.objects
        .filter(tipo_descarga=SolicitudDescargaSAT.Tipo.EMITIDOS, estatus='Vigente',
                tipo_comprobante__in=TIPOS_CUADRE)
        .exclude(archivo='')
        .annotate(_en=en_sistema_q()).filter(_en=False)
    )


def faltantes(fecha_inicio=None, fecha_fin=None, cliente_ids=None, resolutor=None):
    """Recorre los CFDI faltantes del periodo: ``(cfdi, cliente_id, movimientos)``.

    ``cliente_id`` es None si el receptor no corresponde a un solo cliente;
    con ``cliente_ids`` esos se omiten.
    """
    qs = faltantes_qs().only(
        'uuid', 'tipo_comprobante', 'subtipo', 'fecha_emision', 'serie', 'folio', 'receptor_rfc',
        'receptor_nombre', 'receptor_id_trib', 'total', 'moneda', 'metodo_pago', 'detalle',
    )
    # La FechaPago de un REP nunca es posterior a su emisión, así que la fecha
    # inicial acota a todos; la final solo a facturas y notas (un REP se emite
    # hasta días después del pago que ampara).
    if fecha_inicio:
        qs = qs.filter(fecha_emision__gte=_inicio_dia(fecha_inicio))
    resolutor = resolutor or ResolutorClientes()
    filtro = set(cliente_ids or ())
    limite_final = _fin_dia(fecha_fin) if fecha_fin else None
    for cfdi in qs.order_by('fecha_emision', 'uuid').iterator(chunk_size=500):
        if limite_final and cfdi.tipo_comprobante != 'P' and cfdi.fecha_emision > limite_final:
            continue
        movimientos = list(_movimientos(cfdi, fecha_inicio, fecha_fin))
        if not movimientos:
            continue
        cliente_id = resolutor.cliente_id(cfdi.receptor_rfc, cfdi.receptor_id_trib)
        if filtro and cliente_id not in filtro:
            continue
        yield cfdi, cliente_id, movimientos


def brecha_sat(fecha_inicio=None, fecha_fin=None, cliente_ids=None) -> dict:
    """CFDI emitidos vigentes del SAT que no están en el sistema, por cliente.

    Devuelve ``{'por_cliente': {id: grupo}, 'sin_cliente': grupo | None,
    'total': n, 'cobertura': {...} | None, 'rfcs_sin_cliente': n}``. Cada grupo
    trae el número de CFDI, cuántos de cada tipo y los importes por concepto y
    moneda.
    """
    por_cliente = defaultdict(_nuevo_grupo)
    sin_cliente = _nuevo_grupo()
    rfcs_sin_cliente = set()

    for cfdi, cliente_id, movimientos in faltantes(fecha_inicio, fecha_fin, cliente_ids):
        if cliente_id is None:
            grupo = sin_cliente
            rfcs_sin_cliente.add((cfdi.receptor_rfc, cfdi.receptor_id_trib))
        else:
            grupo = por_cliente[cliente_id]
        grupo['total'] += 1
        grupo['por_tipo'][cfdi.tipo_comprobante] += 1
        for concepto, moneda, monto in movimientos:
            grupo['montos'][concepto][moneda] += monto

    clientes = {pk: _cerrar_grupo(g) for pk, g in por_cliente.items()}
    return {
        'por_cliente': clientes,
        'sin_cliente': _cerrar_grupo(sin_cliente) if sin_cliente['total'] else None,
        'rfcs_sin_cliente': len(rfcs_sin_cliente),
        'total': sum(g['total'] for g in clientes.values()) + sin_cliente['total'],
        'clientes_con_brecha': len(clientes),
        'cobertura': cobertura_sat(),
    }


# ── Completar el sistema con lo que ya trajo el SAT ──────────────────────────

def _archivo_existe(campo) -> bool:
    if not campo or not campo.name:
        return False
    try:
        return campo.storage.exists(campo.name)
    except (OSError, ValueError):
        return False


def xml_sat_por_uuid(uuids) -> dict[str, bytes]:
    """XML original de cada UUID que esté en los paquetes descargados."""
    from . import sat_descarga_service as sat

    claves = {(u or '').strip().upper() for u in uuids if u}
    if not claves:
        return {}
    filas = list(CFDIDescargadoSAT.objects.filter(uuid__in=claves).exclude(archivo='').values_list('pk', 'archivo', 'uuid'))
    por_nombre = {archivo: uuid for _pk, archivo, uuid in filas}
    resultado = {}
    for nombre, contenido, _tipo in sat.archivos_de_cfdis([pk for pk, _a, _u in filas]):
        uuid = por_nombre.get(nombre)
        if uuid:
            resultado[uuid.upper()] = contenido
    return resultado


def adjuntar_xml_sat(uuids=None, dry_run=False) -> dict:
    """Adjunta el XML del SAT a los DocumentoCFDI que no lo tienen en el storage.

    Solo por UUID exacto. Nunca reemplaza un archivo que sí existe.
    """
    documentos = DocumentoCFDI.objects.exclude(uuid__isnull=True).exclude(uuid='')
    if uuids is not None:
        documentos = documentos.filter(uuid__in=[u.upper() for u in uuids if u])
    pendientes = [d for d in documentos.only('pk', 'uuid', 'archivo_xml') if not _archivo_existe(d.archivo_xml)]
    xml = xml_sat_por_uuid(d.uuid for d in pendientes)
    conteo = {'sin_xml': len(pendientes), 'adjuntados': 0, 'no_en_sat': 0}
    for documento in pendientes:
        contenido = xml.get(documento.uuid.upper())
        if contenido is None:
            conteo['no_en_sat'] += 1
            continue
        conteo['adjuntados'] += 1
        if not dry_run:
            documento.archivo_xml.save(f'{documento.uuid.upper()}.xml', ContentFile(contenido), save=False)
            DocumentoCFDI.objects.filter(pk=documento.pk).update(archivo_xml=documento.archivo_xml.name)
    return conteo


def completar_desde_sat(uuids=None, dry_run=False, stdout=None) -> dict:
    """Adjunta XML faltantes y completa el detalle de los REP afectados."""
    import io

    from django.core.management import call_command

    conteo = adjuntar_xml_sat(uuids=uuids, dry_run=dry_run)
    salida = stdout or io.StringIO()
    opciones = {'dry_run': dry_run, 'stdout': salida}
    if uuids is not None:
        opciones['uuid'] = list(uuids)
    call_command('backfill_cfdi_detalle_reps', **opciones)
    conteo['reps'] = salida.getvalue().strip() if isinstance(salida, io.StringIO) else ''
    return conteo

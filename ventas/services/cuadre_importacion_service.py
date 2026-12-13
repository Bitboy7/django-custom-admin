"""Cuadre automático de la conciliación: importa lo que el SAT tiene y el sistema no.

Parte de la brecha de ``cuadre_sat_service`` (emitidos vigentes que no están en
el sistema) y la carga con el mismo motor que la importación masiva
(``importar_cfdi``), con estas reglas:

- **Cierre de relacionados.** Si un CFDI del periodo paga, corrige o aplica a
  otro que tampoco está en el sistema (aunque sea anterior a la fecha de
  corte), ese otro entra al lote. Sin él, el REP o la nota no tienen a qué
  aplicarse.
- **Orden de carga.** Por fecha y, el mismo día, anticipos, facturas, notas y
  REP, igual que ``importar_cfdi_lote``.
- **Solo lo inequívoco.** Se manda a revisión, con el motivo, todo lo que
  requiera una decisión: receptor sin cliente (o con más de uno), ingreso
  mixto, sin sucursal/cuenta/producto, posible duplicado de una venta capturada
  a mano, REP cuyo saldo no coincide con el ``ImpSaldoInsoluto`` del SAT, y lo
  que dependa de algo que quedó en revisión.
- **Un CFDI a la vez.** Cada CFDI se guarda en su propia transacción; un REP que
  no cuadra se revierte solo y no arrastra al resto.

La **simulación** ejecuta todo dentro de una transacción que se revierte al
final: el resultado es exactamente lo que haría la aplicación con los mismos
datos.
"""
from __future__ import annotations

import csv
import io
import logging
from collections import Counter, defaultdict
from datetime import timedelta
from decimal import Decimal

from django.core.files.base import ContentFile
from django.db import transaction
from django.db.models import Count, Exists, OuterRef
from django.utils import timezone
from djmoney.money import Money

from ..cfdi_parser import classify_subtipo, parse_cfdi
from ..models import (
    Anticipo, Cliente, DocumentoCFDI, EjecucionCuadreSAT, PagoVenta, TerminoCredito, Ventas,
)
from . import cuadre_sat_service as cuadre

logger = logging.getLogger(__name__)

CENTAVO = Decimal('0.01')
ESTADOS_REP_APLICADO = ('pagos_por_documento', 'uuid_coincidente')
ORDEN_SUBTIPO = {
    'remanente_anticipo': 0,
    'venta_nacional': 1, 'venta_exportacion': 1, 'ingreso_servicio': 1, 'ingreso_mixto': 1,
    'nota_cargo': 2, 'nota_credito': 2,
    'recibo_pago': 3,
}
SUBTIPOS_VENTA = ('venta_nacional', 'venta_exportacion', 'ingreso_servicio')
COLUMNAS_INDICE = (
    'uuid', 'cliente_id', 'sucursal_id', 'cuenta_id', 'producto_id', 'termino_credito_id',
    'subtipo', 'relacionados', 'anticipos', 'nota_ajuste',
)
MOTIVOS = {
    'sin_cliente': 'Receptor sin cliente',
    'sin_xml': 'Sin XML',
    'ingreso_mixto': 'Mezcla productos y servicios',
    'sin_sucursal': 'Falta sucursal',
    'sin_cuenta': 'Falta cuenta bancaria',
    'sin_producto': 'Falta producto',
    'posible_duplicado': 'Posible duplicado',
    'ajuste_invalido': 'Ajuste del índice inválido',
    'depende': 'Depende de otro CFDI en revisión',
    'rep_no_aplicado': 'REP sin aplicar',
    'rep_no_cuadra': 'Saldo distinto al del SAT',
    'error': 'Error al importar',
}
ETIQUETA_SUBTIPO = dict(DocumentoCFDI.SubtipoDocumento.choices)


class _Revision(Exception):
    def __init__(self, clave, detalle=''):
        super().__init__(detalle)
        self.clave = clave
        self.detalle = detalle


class _Revertir(Exception):
    """Revierte la simulación completa."""


# ── Índice CSV opcional (mismo formato que importar_cfdi_lote) ───────────────

def uuids_de(valor) -> list[str]:
    return [u.strip().upper() for u in (valor or '').replace(';', ' ').replace(',', ' ').split() if u.strip()]


def aplicar_ajustes(fila, parsed):
    """Aplica las columnas de ajuste de un índice; devuelve ``(parsed, subtipo, error)``."""
    subtipo_xml = classify_subtipo(parsed)
    subtipo = (fila.get('subtipo') or '').strip()
    relacionados = uuids_de(fila.get('relacionados'))
    anticipos = uuids_de(fila.get('anticipos'))
    nota = (fila.get('nota_ajuste') or '').strip()
    if not (subtipo or relacionados or anticipos):
        return parsed, subtipo_xml, None
    if not nota:
        return parsed, subtipo_xml, 'los ajustes manuales requieren nota_ajuste.'
    if subtipo and subtipo not in ORDEN_SUBTIPO:
        return parsed, subtipo_xml, f'subtipo {subtipo} no válido.'
    ajuste = {'nota': nota}
    parsed = dict(parsed)
    if subtipo:
        ajuste['subtipo_xml'] = subtipo_xml
    if relacionados:
        ajuste['relacionados_xml'] = [str(u) for u in (parsed.get('relacionados_cfdi')
                                                     or parsed.get('relacionados') or [])]
        parsed['relacionados_cfdi'] = relacionados
        parsed['relacionados'] = relacionados
    if anticipos:
        ajuste['anticipos'] = anticipos
        parsed['anticipos_relacionados'] = anticipos
    parsed['ajuste_manual'] = ajuste
    return parsed, subtipo or subtipo_xml, None


def leer_indice(texto: str) -> dict[str, dict]:
    """Índice CSV por UUID. Solo se conservan las columnas conocidas.

    Lanza ``ValueError`` si no trae la columna ``uuid``.
    """
    lector = csv.DictReader(io.StringIO(texto.lstrip('﻿')))
    columnas = {(c or '').strip().lower() for c in (lector.fieldnames or [])}
    if 'uuid' not in columnas:
        raise ValueError('El índice debe tener una columna "uuid".')
    indice = {}
    for fila in lector:
        fila = {(k or '').strip().lower(): (v or '').strip() for k, v in fila.items()}
        uuid = fila.get('uuid', '').upper()
        if uuid:
            indice[uuid] = {k: fila[k] for k in COLUMNAS_INDICE if fila.get(k)}
    return indice


# ── Sugerencias por cliente ───────────────────────────────────────────────

def _mas_comun(contador: Counter):
    return contador.most_common(1)[0][0] if contador else None


def sugerencias(cliente_ids, monedas=('MXN', 'USD')) -> dict[int, dict]:
    """Sucursal y cuenta por moneda que más ha usado cada cliente.

    Si el cliente no tiene historial se sugiere lo más usado en general y se
    marca como tal, para que se revise antes de aplicar.
    """
    ventas = Ventas.objects.filter(cliente_id__in=cliente_ids)
    sucursal = defaultdict(Counter)
    for fila in ventas.values('cliente_id', 'sucursal_id').annotate(n=Count('id')):
        if fila['sucursal_id']:
            sucursal[fila['cliente_id']][fila['sucursal_id']] += fila['n']
    cuenta = defaultdict(Counter)
    for fila in (PagoVenta.objects.filter(venta__cliente_id__in=cliente_ids)
                 .values('venta__cliente_id', 'monto_pago_currency', 'cuenta_destino_id').annotate(n=Count('id'))):
        if fila['cuenta_destino_id']:
            cuenta[(fila['venta__cliente_id'], fila['monto_pago_currency'])][fila['cuenta_destino_id']] += fila['n']
    for fila in ventas.values('cliente_id', 'moneda_venta', 'cuenta_id').annotate(n=Count('id')):
        if fila['cuenta_id']:
            cuenta[(fila['cliente_id'], fila['moneda_venta'])][fila['cuenta_id']] += fila['n']
    for fila in (Anticipo.objects.filter(cliente_id__in=cliente_ids)
                 .values('cliente_id', 'monto_currency', 'cuenta_id').annotate(n=Count('id'))):
        if fila['cuenta_id']:
            cuenta[(fila['cliente_id'], fila['monto_currency'])][fila['cuenta_id']] += fila['n']

    general_sucursal = Counter(dict(
        Ventas.objects.exclude(sucursal_id=None).values_list('sucursal_id').annotate(n=Count('id'))))
    general_cuenta = defaultdict(Counter)
    for fila in PagoVenta.objects.values('monto_pago_currency', 'cuenta_destino_id').annotate(n=Count('id')):
        if fila['cuenta_destino_id']:
            general_cuenta[fila['monto_pago_currency']][fila['cuenta_destino_id']] += fila['n']

    resultado = {}
    for pk in cliente_ids:
        propia = sucursal.get(pk)
        datos = {
            'sucursal': _mas_comun(propia) or _mas_comun(general_sucursal),
            'sucursal_origen': ('varias' if len(propia) > 1 else 'historial') if propia else 'general',
            'cuentas': {}, 'cuentas_origen': {},
        }
        for moneda in monedas:
            propia_cuenta = cuenta.get((pk, moneda))
            datos['cuentas'][moneda] = _mas_comun(propia_cuenta) or _mas_comun(general_cuenta.get(moneda, Counter()))
            datos['cuentas_origen'][moneda] = 'historial' if propia_cuenta else 'general'
        resultado[pk] = datos
    return resultado


# ── Plan ─────────────────────────────────────────────────────────────────

def _vinculos(detalle: dict) -> set[str]:
    uuids = {(u or '').strip().upper() for u in (detalle or {}).get('relacionados') or []}
    for pago in (detalle or {}).get('pagos') or []:
        uuids.update((d.get('uuid') or '').strip().upper() for d in pago.get('doctos') or [])
    uuids.discard('')
    return uuids


def _fila_plan(cfdi, cliente_id, por_cierre):
    return {
        'uuid': cfdi.uuid.upper(),
        'cliente_id': cliente_id,
        'tipo': cfdi.tipo_comprobante,
        'subtipo': cfdi.subtipo,
        'fecha': timezone.localtime(cfdi.fecha_emision).date().isoformat() if cfdi.fecha_emision else '',
        'folio': f'{cfdi.serie}{cfdi.folio}' or cfdi.uuid[:8],
        'receptor': cfdi.receptor_nombre,
        'rfc': cfdi.receptor_rfc,
        'total': str(cfdi.total),
        'moneda': cfdi.moneda,
        'metodo': cfdi.metodo_pago,
        'vinculos': sorted(_vinculos(cfdi.detalle)),
        'por_cierre': por_cierre,
    }


def planear(fecha_inicio=None, fecha_fin=None, cliente_ids=None) -> list[dict]:
    """CFDI a cargar: los faltantes del periodo más los relacionados que les faltan."""
    resolutor = cuadre.ResolutorClientes()
    plan = {}
    for cfdi, cliente_id, _mov in cuadre.faltantes(fecha_inicio, fecha_fin, cliente_ids, resolutor):
        plan[cfdi.uuid.upper()] = _fila_plan(cfdi, cliente_id, False)

    pendientes = {u for fila in plan.values() for u in fila['vinculos']} - set(plan)
    while pendientes:
        nuevos = cuadre.faltantes_qs().filter(uuid__in=pendientes)
        pendientes = set()
        for cfdi in nuevos:
            clave = cfdi.uuid.upper()
            if clave in plan:
                continue
            fila = _fila_plan(cfdi, resolutor.cliente_id(cfdi.receptor_rfc, cfdi.receptor_id_trib), True)
            plan[clave] = fila
            pendientes.update(set(fila['vinculos']) - set(plan))
    return sorted(plan.values(), key=lambda f: (f['fecha'], ORDEN_SUBTIPO.get(f['subtipo'], 9), f['folio']))


def resumen_plan(plan: list[dict]) -> dict:
    """Conteos por cliente para la pantalla de preparación."""
    por_cliente = defaultdict(lambda: {'total': 0, 'por_cierre': 0, 'por_tipo': Counter(), 'monedas': set()})
    for fila in plan:
        grupo = por_cliente[fila['cliente_id']]
        grupo['total'] += 1
        grupo['por_cierre'] += fila['por_cierre']
        grupo['por_tipo'][fila['tipo']] += 1
        if fila['moneda'] and fila['moneda'] != 'XXX':
            grupo['monedas'].add(fila['moneda'])
    return por_cliente


# ── Ejecución ────────────────────────────────────────────────────────────

def _cargar(modelo, pk):
    if not pk:
        return None
    try:
        return modelo.objects.filter(pk=int(pk)).first()
    except (TypeError, ValueError):
        return None


class _Corrida:
    def __init__(self, ejecucion: EjecucionCuadreSAT):
        from catalogo.models import Producto, Sucursal
        from gastos.models import Cuenta

        self.ejecucion = ejecucion
        self.modelos = {'sucursal': Sucursal, 'cuenta': Cuenta, 'producto': Producto,
                        'termino': TerminoCredito, 'cliente': Cliente}
        self.cache = {}
        params = ejecucion.parametros or {}
        self.por_cliente = {str(k): v for k, v in (params.get('clientes') or {}).items()}
        self.indice = params.get('indice') or {}
        self.excluir = {u.upper() for u in params.get('excluir') or []}
        self.importados, self.revision, self.omitidos = [], [], []
        # UUID que quedó en revisión, o cuyo saldo ya no es confiable porque
        # algo que lo paga o lo corrige quedó en revisión -> folio culpable.
        self.bloqueados = {}
        self.clientes_tocados = set()

    def obj(self, tipo, pk):
        clave = (tipo, str(pk))
        if clave not in self.cache:
            self.cache[clave] = _cargar(self.modelos[tipo], pk)
        return self.cache[clave]

    # Datos de cada CFDI ------------------------------------------------
    def _base(self, fila, **extra):
        cliente = self.obj('cliente', fila['cliente_id']) if fila.get('cliente_id') else None
        return {
            'uuid': fila['uuid'], 'folio': fila['folio'], 'fecha': fila['fecha'],
            'subtipo': fila['subtipo'], 'subtipo_label': ETIQUETA_SUBTIPO.get(fila['subtipo'], fila['subtipo']),
            'cliente_id': fila.get('cliente_id'), 'cliente': cliente.nombre if cliente else fila['receptor'],
            'rfc': fila['rfc'], 'total': fila['total'], 'moneda': fila['moneda'],
            'por_cierre': fila['por_cierre'], **extra,
        }

    def vinculos(self, fila):
        ajustes = self.indice.get(fila['uuid']) or {}
        return set(fila['vinculos']) | set(uuids_de(ajustes.get('relacionados'))) | set(uuids_de(ajustes.get('anticipos')))

    def a_revision(self, fila, clave, detalle=''):
        for uuid in {fila['uuid']} | self.vinculos(fila):
            self.bloqueados.setdefault(uuid, fila['folio'])
        self.revision.append(self._base(fila, motivo_clave=clave, motivo=MOTIVOS[clave], detalle=detalle))

    def preparar(self, fila, xml):
        """Arma los argumentos de ``importar_cfdi`` o lanza ``_Revision``."""
        ajustes = self.indice.get(fila['uuid']) or {}
        if xml is None:
            raise _Revision('sin_xml', 'El XML no está en los paquetes descargados.')
        parsed = parse_cfdi(xml)
        parsed, subtipo, error = aplicar_ajustes(ajustes, parsed)
        if error:
            raise _Revision('ajuste_invalido', error)
        fila['subtipo'] = subtipo
        cliente_id = ajustes.get('cliente_id') or fila['cliente_id']
        cliente = self.obj('cliente', cliente_id) if cliente_id else None
        if cliente is None or not cliente.activo:
            detalle = (f"El RFC {fila['rfc']} no corresponde a un solo cliente activo; "
                       'créalo o corrige su RFC (o su número de registro fiscal si es extranjero).')
            raise _Revision('sin_cliente', detalle)
        fila['cliente_id'] = cliente.pk
        if subtipo == 'ingreso_mixto':
            raise _Revision('ingreso_mixto', 'Registra cada operación a mano.')

        valores = self.por_cliente.get(str(cliente.pk)) or {}
        moneda = parsed.get('moneda_venta') or fila['moneda'] or 'MXN'
        if subtipo == 'recibo_pago':
            moneda = ((parsed.get('pagos') or [{}])[0].get('moneda')) or moneda
        sucursal = self.obj('sucursal', ajustes.get('sucursal_id') or valores.get('sucursal'))
        cuenta = self.obj('cuenta', ajustes.get('cuenta_id') or (valores.get('cuentas') or {}).get(moneda))
        producto = self.obj('producto', ajustes.get('producto_id') or valores.get('producto'))
        termino = self.obj('termino', ajustes.get('termino_credito_id'))

        if subtipo in SUBTIPOS_VENTA:
            if sucursal is None:
                raise _Revision('sin_sucursal', 'Elige la sucursal del cliente.')
            if parsed.get('modalidad_pago') != 'Credito' and cuenta is None:
                raise _Revision('sin_cuenta', f'Venta de contado: elige la cuenta en {moneda}.')
            if subtipo != 'ingreso_servicio':
                from .cfdi_import_service import match_producto
                if not ajustes.get('producto_id'):
                    producto = match_producto(parsed) or producto
                if producto is None:
                    raise _Revision('sin_producto', 'No se reconoce el producto; elige uno por omisión para el cliente.')
            monto = Decimal(str(parsed.get('monto') or 0)).quantize(CENTAVO)
            duplicada = (
                Ventas.objects.filter(cliente=cliente, moneda_venta=moneda,
                                      monto__gte=Money(monto - CENTAVO, moneda),
                                      monto__lte=Money(monto + CENTAVO, moneda))
                .annotate(_doc=Exists(DocumentoCFDI.objects.filter(venta=OuterRef('pk'))))
                .filter(_doc=False).first()
            ) if monto > 0 else None
            if duplicada:
                raise _Revision('posible_duplicado', f'La venta #{duplicada.pk} ({moneda} {monto:,.2f}) no tiene CFDI; '
                                                     'vincúlala a mano en lugar de crear otra.')
        elif subtipo == 'remanente_anticipo' and Decimal(str(parsed.get('monto') or 0)) > 0 and cuenta is None:
            raise _Revision('sin_cuenta', f'Anticipo: elige la cuenta en {moneda}.')

        # Un REP sin cuenta por omisión usa la cuenta de la venta; si tampoco
        # la tiene, importar_cfdi lo rechaza con su motivo.
        return {
            'parsed': parsed, 'cliente': cliente, 'producto': producto, 'sucursal': sucursal,
            'cuenta': cuenta, 'termino_credito': termino,
            'subtipo': subtipo if ajustes.get('subtipo') else None,
        }

    def validar_rep(self, parsed, doc):
        estado = ((doc.detalle_complemento or {}).get('vinculo_pago') or {}).get('estado', '')
        if estado not in ESTADOS_REP_APLICADO:
            raise _Revision('rep_no_aplicado', f'El pago no se pudo aplicar a sus facturas ({estado or "sin estado"}).')
        diferencias = []
        for pago in parsed.get('pagos') or []:
            for docto in pago.get('doctos') or []:
                factura = (DocumentoCFDI.objects.filter(uuid__iexact=(docto.get('uuid') or '').strip())
                           .select_related('venta').first())
                if factura is None or factura.venta is None:
                    diferencias.append(f"{(docto.get('uuid') or '')[:8]}: la factura no tiene venta en el sistema")
                    continue
                esperado = Decimal(str(docto.get('saldo_insoluto') or '0')).quantize(CENTAVO)
                factura.venta.refresh_from_db()
                sistema = Decimal(str(factura.venta.saldo_por_cobrar())).quantize(CENTAVO)
                if sistema != esperado:
                    diferencias.append(f'{factura.serie or ""}{factura.folio or ""}: sistema {sistema:,.2f} '
                                       f'vs SAT {esperado:,.2f}')
        if diferencias:
            raise _Revision('rep_no_cuadra', '; '.join(diferencias))

    def importar(self, fila, xml, guardar_archivo):
        from .cfdi_import_service import importar_cfdi

        if DocumentoCFDI.objects.filter(uuid__iexact=fila['uuid']).exists():
            self.omitidos.append(self._base(fila, detalle='Ya está en el sistema.'))
            return
        datos = self.preparar(fila, xml)
        archivo = ContentFile(xml, name=f"{fila['uuid']}.xml") if guardar_archivo else None
        try:
            with transaction.atomic():
                obj, doc, subtipo = importar_cfdi(
                    datos['parsed'], cliente=datos['cliente'], producto=datos['producto'],
                    sucursal=datos['sucursal'], cuenta=datos['cuenta'],
                    termino_credito=datos['termino_credito'], archivo_xml=archivo, subtipo=datos['subtipo'],
                )
                if subtipo == 'recibo_pago':
                    self.validar_rep(datos['parsed'], doc)
        except ValueError as exc:
            if 'ya está registrado como anticipo' in str(exc):
                self.omitidos.append(self._base(fila, detalle=str(exc)))
                return
            raise _Revision('error', str(exc)) from exc
        self.clientes_tocados.add(datos['cliente'].pk)
        self.importados.append(self._base(fila, subtipo=subtipo,
                                          subtipo_label=ETIQUETA_SUBTIPO.get(subtipo, subtipo),
                                          doc_id=doc.pk if guardar_archivo else None))

    def recorrer(self, plan, xmls, guardar_archivo, al_avanzar=None):
        for n, fila in enumerate(plan, 1):
            if fila['uuid'] in self.excluir:
                self.omitidos.append(self._base(fila, detalle='Excluido a mano.'))
            else:
                try:
                    self.importar(fila, xmls.get(fila['uuid']), guardar_archivo)
                except _Revision as rev:
                    clave, detalle = rev.clave, rev.detalle
                    bloqueo = next((u for u in sorted(self.vinculos(fila)) if u in self.bloqueados), None)
                    if bloqueo and clave not in ('sin_cliente', 'sin_xml', 'ajuste_invalido'):
                        # Falla porque algo de lo que depende quedó en revisión:
                        # se señala la causa, no el síntoma.
                        clave, detalle = 'depende', (f'Depende de {self.bloqueados[bloqueo]}, que quedó en '
                                                     f'revisión. {detalle}')
                    self.a_revision(fila, clave, detalle)
                except Exception as exc:  # noqa: BLE001 - un CFDI no detiene el lote
                    logger.exception('Cuadre SAT: falló %s', fila['uuid'])
                    self.a_revision(fila, 'error', f'Error inesperado: {exc}')
            if al_avanzar:
                al_avanzar(n)


def _saldos(cliente_ids) -> dict[tuple[int, str], dict]:
    """Por cobrar y anticipos disponibles por cliente y moneda (sin convertir)."""
    saldos = defaultdict(lambda: {'por_cobrar': Decimal('0'), 'anticipos': Decimal('0')})
    for venta in Ventas.objects.filter(cliente_id__in=cliente_ids):
        saldos[(venta.cliente_id, venta.moneda_venta)]['por_cobrar'] += Decimal(str(venta.saldo_por_cobrar()))
    for anticipo in Anticipo.objects.filter(cliente_id__in=cliente_ids).exclude(estado_anticipo='Cancelado'):
        saldos[(anticipo.cliente_id, str(anticipo.monto.currency))]['anticipos'] += Decimal(str(anticipo.saldo_disponible()))
    return saldos


def _comparar_saldos(antes, despues, nombres) -> list[dict]:
    filas = []
    for clave in sorted(set(antes) | set(despues), key=lambda c: (nombres.get(c[0], ''), c[1])):
        a, d = antes.get(clave) or {}, despues.get(clave) or {}
        valores = {k: (a.get(k, Decimal('0')).quantize(CENTAVO), d.get(k, Decimal('0')).quantize(CENTAVO))
                   for k in ('por_cobrar', 'anticipos')}
        if any(x != y for x, y in valores.values()):
            filas.append({
                'cliente_id': clave[0], 'cliente': nombres.get(clave[0], ''), 'moneda': clave[1],
                **{f'{k}_antes': str(x) for k, (x, _y) in valores.items()},
                **{f'{k}_despues': str(y) for k, (_x, y) in valores.items()},
            })
    return filas


def ejecutar(ejecucion_id: int) -> EjecucionCuadreSAT:
    """Simula o aplica un cuadre. Nunca lanza: los errores quedan en la ejecución."""
    ejecucion = EjecucionCuadreSAT.objects.get(pk=ejecucion_id)
    if ejecucion.estado != EjecucionCuadreSAT.Estado.PENDIENTE:
        return ejecucion
    EjecucionCuadreSAT.objects.filter(pk=ejecucion.pk).update(
        estado=EjecucionCuadreSAT.Estado.EN_PROCESO, actualizado_en=timezone.now())
    aplicar = ejecucion.modo == EjecucionCuadreSAT.Modo.APLICAR
    try:
        params = ejecucion.parametros or {}
        plan = planear(ejecucion.fecha_inicio, ejecucion.fecha_fin, params.get('cliente_ids') or None)
        EjecucionCuadreSAT.objects.filter(pk=ejecucion.pk).update(total=len(plan), actualizado_en=timezone.now())
        xmls = cuadre.xml_sat_por_uuid(f['uuid'] for f in plan)
        corrida = _Corrida(ejecucion)
        ids = {f['cliente_id'] for f in plan if f['cliente_id']}
        ids.update(int(v['cliente_id']) for v in corrida.indice.values() if str(v.get('cliente_id', '')).isdigit())

        def avance(n):
            if aplicar and (n % 10 == 0 or n == len(plan)):
                EjecucionCuadreSAT.objects.filter(pk=ejecucion.pk).update(procesados=n, actualizado_en=timezone.now())

        nombres = dict(Cliente.objects.filter(pk__in=ids).values_list('pk', 'nombre'))
        antes = _saldos(ids)
        saldos = []
        if aplicar:
            # Cada CFDI se guarda en su propia transacción.
            corrida.recorrer(plan, xmls, guardar_archivo=True, al_avanzar=avance)
            saldos = _comparar_saldos(antes, _saldos(ids), nombres)
        else:
            try:
                with transaction.atomic():
                    corrida.recorrer(plan, xmls, guardar_archivo=False)
                    saldos = _comparar_saldos(antes, _saldos(ids), nombres)
                    raise _Revertir
            except _Revertir:
                pass

        ejecucion.refresh_from_db()
        ejecucion.resultado = {
            'importados': corrida.importados,
            'revision': corrida.revision,
            'omitidos': corrida.omitidos,
            'saldos': saldos,
            'resumen': {
                'plan': len(plan),
                'por_cierre': sum(1 for f in plan if f['por_cierre']),
                'importados': len(corrida.importados),
                'revision': len(corrida.revision),
                'omitidos': len(corrida.omitidos),
                'por_subtipo': dict(Counter(f['subtipo_label'] for f in corrida.importados)),
                'por_motivo': dict(Counter(f['motivo'] for f in corrida.revision)),
            },
        }
        ejecucion.procesados = len(plan)
        ejecucion.estado = EjecucionCuadreSAT.Estado.TERMINADA
    except Exception as exc:  # noqa: BLE001 - se registra en la ejecución
        logger.exception('Cuadre SAT #%s falló', ejecucion_id)
        ejecucion.refresh_from_db()
        ejecucion.estado = EjecucionCuadreSAT.Estado.ERROR
        ejecucion.mensaje = str(exc)[:2000]
    ejecucion.terminado_en = timezone.now()
    ejecucion.save()
    return ejecucion


# ── Lanzamiento en segundo plano ──────────────────────────────────────────

MINUTOS_SIN_AVANCE = 30


def marcar_interrumpidas() -> int:
    """Da por perdidas las corridas sin avance (p. ej. se reinició el servidor)."""
    limite = timezone.now() - timedelta(minutes=MINUTOS_SIN_AVANCE)
    return EjecucionCuadreSAT.objects.filter(
        estado__in=(EjecucionCuadreSAT.Estado.PENDIENTE, EjecucionCuadreSAT.Estado.EN_PROCESO),
        actualizado_en__lt=limite,
    ).update(estado=EjecucionCuadreSAT.Estado.ERROR, terminado_en=timezone.now(),
             mensaje='Se interrumpió (posible reinicio del servidor). Lánzala de nuevo: '
                     'lo que ya se importó no se duplica.')


def lanzar(ejecucion: EjecucionCuadreSAT) -> None:
    """Corre la ejecución en un hilo cuando se confirme la transacción actual."""
    import threading

    from django.conf import settings
    from django.db import close_old_connections

    pk = ejecucion.pk
    if not getattr(settings, 'CUADRE_SAT_EN_HILO', True):
        transaction.on_commit(lambda: ejecutar(pk))
        return

    def correr():
        close_old_connections()
        try:
            ejecutar(pk)
        finally:
            close_old_connections()

    transaction.on_commit(
        lambda: threading.Thread(target=correr, name=f'cuadre-sat-{pk}', daemon=True).start())

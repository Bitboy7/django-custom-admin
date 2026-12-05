"""Importa un lote de CFDI (XML del SAT) validando los saldos contra los REP.

El índice CSV indica, por UUID, a qué cliente, sucursal y cuenta pertenece cada
CFDI (columnas: ``uuid, cliente_id, sucursal_id, cuenta_id`` y opcionales
``producto_id, termino_credito_id``). Los XML se buscan en las carpetas o ZIP
indicados con ``--xml``.

Columnas opcionales de ajuste, para CFDI que el emisor relacionó mal (exigen
``nota_ajuste`` con el motivo, que queda guardado en el documento junto con lo
que decía el XML):

* ``subtipo``: clasificación a usar (p. ej. ``venta_exportacion``).
* ``relacionados``: UUID que sustituyen a los del bloque CfdiRelacionados.
* ``anticipos``: UUID de los anticipos que consume una nota de crédito con
  TipoRelacion 07 cuando su factura no los relaciona.

Orden de carga: cronológico y, el mismo día, anticipos, facturas (las de
TipoRelacion 07 consumen el anticipo relacionado), notas y REP. Después
de cada REP se compara el saldo de cada factura en el sistema con el
``ImpSaldoInsoluto`` que declara el SAT; una sola diferencia de un centavo
revierte todo el lote.

Por defecto es una prueba en seco (no guarda nada). Con ``--confirmar`` vuelve a
validar en seco y, si todo cuadra, guarda el lote con sus XML.

    python manage.py importar_cfdi_lote --indice lote.csv --xml C:/ruta/cfdi
    python manage.py importar_cfdi_lote --indice lote.csv --xml C:/ruta/cfdi --confirmar
"""
import csv
import io
import zipfile
from collections import Counter
from decimal import Decimal
from pathlib import Path

from django.core.files.base import ContentFile
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from catalogo.models import Producto, Sucursal
from gastos.models import Cuenta
from ventas.cfdi_parser import classify_subtipo, parse_cfdi
from ventas.models import Cliente, DocumentoCFDI, TerminoCredito
from ventas.services.cfdi_import_service import importar_cfdi

CENTAVO = Decimal('0.01')
ESTADOS_REP_APLICADO = ('pagos_por_documento', 'uuid_coincidente')
ORDEN_SUBTIPO = {
    'remanente_anticipo': 0,
    'venta_nacional': 1, 'venta_exportacion': 1, 'ingreso_servicio': 1, 'ingreso_mixto': 1,
    'nota_cargo': 2, 'nota_credito': 2,
    'recibo_pago': 3,
}


class LoteInvalido(Exception):
    """Error que revierte el lote completo."""


class Command(BaseCommand):
    help = 'Importa un lote de CFDI validando saldos contra el ImpSaldoInsoluto de los REP.'

    def add_arguments(self, parser):
        parser.add_argument('--indice', required=True, help='CSV con uuid, cliente_id, sucursal_id, cuenta_id.')
        parser.add_argument('--xml', action='append', required=True,
                            help='Carpeta o ZIP con los XML (se puede repetir).')
        parser.add_argument('--producto', type=int, help='Producto por defecto si el CFDI no se reconoce.')
        parser.add_argument('--confirmar', action='store_true', help='Guarda el lote (por defecto solo valida).')

    def handle(self, *args, **options):
        filas = self._leer_indice(options['indice'])
        xmls = self._leer_xmls(options['xml'])
        lote = self._preparar(filas, xmls, options.get('producto'))

        resultado = self._ejecutar(lote, guardar_archivos=False)
        self._reportar(resultado)
        if resultado['fallos']:
            raise CommandError(
                f"El lote NO cuadra ({len(resultado['fallos'])} problema(s)); no se guardó nada."
            )
        if not options['confirmar']:
            self.stdout.write(self.style.SUCCESS(
                'Prueba en seco: todo cuadra. Ejecuta de nuevo con --confirmar para guardar.'
            ))
            return

        resultado = self._ejecutar(lote, guardar_archivos=True, confirmar=True)
        if resultado['fallos']:  # pragma: no cover - la prueba en seco ya pasó
            self._reportar(resultado)
            raise CommandError('El lote dejó de cuadrar al guardarlo; no se guardó nada.')
        self.stdout.write(self.style.SUCCESS(
            f"Lote guardado: {sum(resultado['importados'].values())} CFDI importados."
        ))

    # ── Entrada ──────────────────────────────────────────────────────────
    def _leer_indice(self, ruta):
        try:
            with open(ruta, newline='', encoding='utf-8-sig') as fh:
                filas = list(csv.DictReader(fh))
        except OSError as exc:
            raise CommandError(f'No se pudo leer el índice: {exc}') from exc
        faltantes = {'uuid', 'cliente_id', 'sucursal_id', 'cuenta_id'} - set(filas[0] if filas else {})
        if faltantes:
            raise CommandError(f"Al índice le faltan columnas: {', '.join(sorted(faltantes))}.")
        return filas

    def _leer_xmls(self, rutas):
        contenidos = []
        for ruta in map(Path, rutas):
            if not ruta.exists():
                raise CommandError(f'No existe {ruta}.')
            archivos = [ruta] if ruta.is_file() else sorted(p for p in ruta.rglob('*') if p.is_file())
            for archivo in archivos:
                nombre = archivo.name.lower()
                if nombre.endswith('.xml'):
                    contenidos.append(archivo.read_bytes())
                elif nombre.endswith('.zip'):
                    with zipfile.ZipFile(archivo) as zf:
                        contenidos += [zf.read(i) for i in zf.infolist()
                                       if i.filename.lower().endswith('.xml')]
        xmls = {}
        for contenido in contenidos:
            try:
                parsed = parse_cfdi(contenido)
            except Exception:
                continue
            uuid = (parsed.get('uuid') or '').strip().upper()
            if uuid:
                xmls[uuid] = (contenido, parsed)
        return xmls

    def _preparar(self, filas, xmls, producto_default):
        lote, errores = [], []
        cache = {}

        def obtener(modelo, pk, etiqueta, uuid):
            if not pk:
                return None
            clave = (modelo, str(pk))
            if clave not in cache:
                cache[clave] = modelo.objects.filter(pk=pk).first()
            if cache[clave] is None:
                errores.append(f'{uuid}: {etiqueta} {pk} no existe.')
            return cache[clave]

        for fila in filas:
            uuid = (fila.get('uuid') or '').strip().upper()
            if uuid not in xmls:
                errores.append(f'{uuid}: no se encontró su XML.')
                continue
            contenido, parsed = xmls[uuid]
            parsed, subtipo, error = self._aplicar_ajustes(fila, parsed)
            if error:
                errores.append(f'{uuid}: {error}')
                continue
            lote.append({
                'uuid': uuid,
                'xml': contenido,
                'parsed': parsed,
                'folio': parsed.get('folio_factura') or uuid[:8],
                'subtipo': subtipo,
                'subtipo_forzado': bool((fila.get('subtipo') or '').strip()),
                'fecha': str(parsed.get('fecha_emision_cfdi') or ''),
                'timbrado': str(parsed.get('fecha_timbrado') or ''),
                'cliente': obtener(Cliente, fila.get('cliente_id'), 'cliente', uuid),
                'sucursal': obtener(Sucursal, fila.get('sucursal_id'), 'sucursal', uuid),
                'cuenta': obtener(Cuenta, fila.get('cuenta_id'), 'cuenta', uuid),
                'producto': obtener(Producto, fila.get('producto_id') or producto_default, 'producto', uuid),
                'termino': obtener(TerminoCredito, fila.get('termino_credito_id'), 'término de crédito', uuid),
            })
        if errores:
            raise CommandError('Índice inválido:\n  ' + '\n  '.join(errores))
        lote.sort(key=lambda c: (c['fecha'], ORDEN_SUBTIPO.get(c['subtipo'], 9), c['timbrado'], c['folio']))
        return lote

    @staticmethod
    def _uuids(valor):
        return [u.strip().upper() for u in (valor or '').replace(';', ' ').replace(',', ' ').split() if u.strip()]

    def _aplicar_ajustes(self, fila, parsed):
        """Aplica las columnas de ajuste del índice; devuelve (parsed, subtipo, error)."""
        subtipo_xml = classify_subtipo(parsed)
        subtipo = (fila.get('subtipo') or '').strip()
        relacionados = self._uuids(fila.get('relacionados'))
        anticipos = self._uuids(fila.get('anticipos'))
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

    # ── Ejecución ────────────────────────────────────────────────────────
    def _ejecutar(self, lote, *, guardar_archivos, confirmar=False):
        resultado = {'importados': Counter(), 'omitidos': [], 'fallos': [], 'pagos': 0,
                     'anticipo_aplicado': Decimal('0'), 'saldos': {}, 'saldos_favor': {}}
        clientes = {c['cliente'].pk: c['cliente'] for c in lote}
        try:
            with transaction.atomic():
                antes = {pk: self._saldo_cliente(c) for pk, c in clientes.items()}
                favor_antes = {pk: self._saldo_favor(c) for pk, c in clientes.items()}
                for cfdi in lote:
                    self._importar_uno(cfdi, resultado, guardar_archivos)
                resultado['saldos'] = {
                    clientes[pk].nombre: (antes[pk], self._saldo_cliente(clientes[pk])) for pk in clientes
                }
                resultado['saldos_favor'] = {
                    clientes[pk].nombre: (favor_antes[pk], self._saldo_favor(clientes[pk])) for pk in clientes
                }
                if resultado['fallos'] or not confirmar:
                    raise LoteInvalido
        except LoteInvalido:
            pass
        return resultado

    def _importar_uno(self, cfdi, resultado, guardar_archivos):
        uuid, folio = cfdi['uuid'], cfdi['folio']
        if DocumentoCFDI.objects.filter(uuid__iexact=uuid).exists():
            resultado['omitidos'].append(f'{folio}: ya está en el sistema.')
            return
        archivo = ContentFile(cfdi['xml'], name=f'{uuid}.xml') if guardar_archivos else None
        try:
            with transaction.atomic():
                obj, doc, subtipo = importar_cfdi(
                    cfdi['parsed'], cliente=cfdi['cliente'], producto=cfdi['producto'],
                    sucursal=cfdi['sucursal'], cuenta=cfdi['cuenta'],
                    termino_credito=cfdi['termino'], archivo_xml=archivo,
                    subtipo=cfdi['subtipo'] if cfdi['subtipo_forzado'] else None,
                )
        except ValueError as exc:
            if 'ya está registrado como anticipo' in str(exc):
                resultado['omitidos'].append(f'{folio}: {exc}')
            else:
                resultado['fallos'].append(f'{folio}: {exc}')
            return
        resultado['importados'][subtipo] += 1
        for aplicado in (doc.detalle_complemento or {}).get('anticipos_aplicados') or []:
            resultado['anticipo_aplicado'] += Decimal(aplicado['monto'])
        if subtipo == 'recibo_pago':
            self._validar_rep(cfdi, obj, doc, resultado)

    def _validar_rep(self, cfdi, obj, doc, resultado):
        folio = cfdi['folio']
        estado = ((doc.detalle_complemento or {}).get('vinculo_pago') or {}).get('estado', '')
        if estado not in ESTADOS_REP_APLICADO:
            resultado['fallos'].append(f'{folio} (REP): el pago no se aplicó ({estado}).')
            return
        resultado['pagos'] += len(obj) if isinstance(obj, list) else 1
        for pago in cfdi['parsed'].get('pagos') or []:
            for docto in pago.get('doctos') or []:
                factura = DocumentoCFDI.objects.filter(
                    uuid__iexact=(docto.get('uuid') or '').strip()
                ).select_related('venta').first()
                etiqueta = f"{folio} -> {factura.serie or ''}{factura.folio or ''}" if factura else folio
                if factura is None or factura.venta is None:
                    resultado['fallos'].append(f'{etiqueta}: la factura pagada no tiene venta en el sistema.')
                    continue
                esperado = Decimal(str(docto.get('saldo_insoluto') or '0')).quantize(CENTAVO)
                factura.venta.refresh_from_db()
                sistema = Decimal(str(factura.venta.saldo_por_cobrar())).quantize(CENTAVO)
                if sistema != esperado:
                    resultado['fallos'].append(
                        f'{etiqueta}: saldo en sistema {sistema:,.2f} vs SAT {esperado:,.2f} '
                        f'(diferencia {sistema - esperado:,.2f}).'
                    )

    @staticmethod
    def _saldo_cliente(cliente):
        return sum(
            (Decimal(str(v.saldo_por_cobrar())) for v in cliente.ventas_set.all()), Decimal('0')
        ).quantize(CENTAVO)

    @staticmethod
    def _saldo_favor(cliente):
        return sum(
            (Decimal(str(a.saldo_disponible()))
             for a in cliente.anticipo_set.exclude(estado_anticipo='Cancelado')),
            Decimal('0'),
        ).quantize(CENTAVO)

    # ── Salida ───────────────────────────────────────────────────────────
    def _reportar(self, r):
        self.stdout.write('Importados: ' + (', '.join(f'{k} {v}' for k, v in sorted(r['importados'].items())) or 'ninguno'))
        self.stdout.write(f"Pagos registrados desde REP: {r['pagos']}")
        self.stdout.write(f"Anticipo aplicado por facturas con relación 07: {r['anticipo_aplicado']:,.2f}")
        for nombre, (antes, despues) in r['saldos'].items():
            self.stdout.write(f'Saldo por cobrar {nombre}: {antes:,.2f} -> {despues:,.2f}')
        for nombre, (antes, despues) in r['saldos_favor'].items():
            self.stdout.write(f'Anticipos disponibles {nombre}: {antes:,.2f} -> {despues:,.2f}')
        for linea in r['omitidos']:
            self.stdout.write(self.style.WARNING(f'  Omitido  {linea}'))
        for linea in r['fallos']:
            self.stdout.write(self.style.ERROR(f'  NO CUADRA  {linea}'))

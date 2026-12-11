"""Cuadre de la conciliación contra los CFDI emitidos que trajo el SAT.

Cubre el detalle de pagos en el índice, la brecha por cliente (ventana por
fecha de emisión y por FechaPago), la asignación del receptor a un cliente, el
completado de XML y REP desde los paquetes, y la pantalla de conciliación.
"""
from datetime import date
from io import StringIO

from django.core.management import call_command
from django.test import SimpleTestCase
from djmoney.money import Money

from catalogo.models import Pais
from ventas.models import CFDIDescargadoSAT, Cliente, DocumentoCFDI, PaqueteDescargaSAT, SolicitudDescargaSAT
from ventas.services import cuadre_sat_service as cuadre
from ventas.services import sat_descarga_service as sat
from ventas.services.conciliacion_service import filtrar_filas_conciliacion
from ventas.tests_centro_sat import _AdminBase, _Base
from ventas.tests_cfdi_parser import XML_40_INGRESO, XML_RECIBO_PAGO_20
from ventas.tests_sat_descarga import SATFalso, _zip

UUID_INGRESO = '11111111-1111-1111-1111-111111111111'
UUID_REP = '10BEF933-60EF-45B5-AB78-40C7D9A6246D'


class _Datos:
    def _clientes(self):
        pais = Pais.objects.create(siglas='CQS', nombre='Cuadre País', moneda='MXN')
        self.panorama = Cliente.objects.create(
            nombre='Panorama', pais=pais, rfc=Cliente.RFC_GENERICO_EXTRANJERO,
            residencia_fiscal='CAN', numero_registro_fiscal='834911224',
        )
        self.emsega = Cliente.objects.create(nombre='Emsega', pais=pais, rfc='EMA220607QL9')

    def _descargar(self, archivos=None, id_paquete='P1', id_solicitud='sol-1'):
        s = self._solicitud_aceptada(estado=SolicitudDescargaSAT.Estado.DESCARGADA, id_solicitud=id_solicitud)
        p = PaqueteDescargaSAT.objects.create(solicitud=s, id_paquete=id_paquete)
        archivos = archivos or {'venta.xml': XML_40_INGRESO, 'rep.xml': XML_RECIBO_PAGO_20}
        sat.descargar_paquete(p, SATFalso(paquetes={id_paquete: _zip(archivos)}))
        return p

    def _documento(self, uuid, cliente, **kw):
        datos = dict(
            cliente=cliente, tipo=DocumentoCFDI.TipoDocumento.INGRESO,
            subtipo=DocumentoCFDI.SubtipoDocumento.VENTA_NACIONAL,
            monto=Money('13125.00', 'MXN'), uuid=uuid, fecha_emision=date(2026, 4, 3),
        )
        datos.update(kw)
        return DocumentoCFDI.objects.create(**datos)


class IndiceDetalleTests(_Datos, _Base):
    def test_guarda_pagos_por_factura_del_rep_y_registro_extranjero(self):
        self._descargar()
        rep = CFDIDescargadoSAT.objects.get(uuid=UUID_REP)
        pago = rep.detalle['pagos'][0]
        self.assertEqual(pago['fecha_pago'][:10], '2026-07-16')
        self.assertEqual(pago['doctos'][0]['uuid'].upper(), '28C06FD3-D87D-45C5-8C4D-D4927FCD3A64')
        self.assertEqual(pago['doctos'][0]['imp_pagado'], '162480.00')
        self.assertEqual(rep.total, 0)  # el total de un REP no dice lo cobrado
        ingreso = CFDIDescargadoSAT.objects.get(uuid=UUID_INGRESO)
        self.assertEqual(ingreso.receptor_id_trib, '834911224')
        self.assertNotIn('pagos', ingreso.detalle)


class BrechaTests(_Datos, _Base):
    def setUp(self):
        super().setUp()
        self._clientes()
        self._descargar()

    def test_faltantes_por_cliente_y_concepto(self):
        brecha = cuadre.brecha_sat()
        self.assertEqual(brecha['total'], 2)
        panorama = brecha['por_cliente'][self.panorama.pk]  # por NumRegIdTrib
        self.assertEqual(panorama['por_tipo'], {'I': 1})
        self.assertEqual(panorama['montos'], [
            {'concepto': 'facturado', 'etiqueta': 'Facturado', 'monedas': {'MXN': 13125.0}},
        ])
        emsega = brecha['por_cliente'][self.emsega.pk]
        self.assertEqual(emsega['montos'][0]['concepto'], 'rep')
        self.assertEqual(emsega['montos'][0]['monedas'], {'MXN': 162480.0})
        self.assertIsNone(brecha['sin_cliente'])
        self.assertEqual(brecha['cobertura']['desde'], date(2026, 3, 1))

    def test_lo_ya_cargado_no_cuenta(self):
        self._documento(UUID_INGRESO, self.panorama)
        brecha = cuadre.brecha_sat()
        self.assertNotIn(self.panorama.pk, brecha['por_cliente'])
        self.assertEqual(brecha['total'], 1)

    def test_rep_se_ubica_por_fecha_de_pago_no_de_emision(self):
        # Pagado el 16/07, emitido el 18/07.
        self.assertIn(self.emsega.pk, cuadre.brecha_sat(fecha_fin=date(2026, 7, 16))['por_cliente'])
        self.assertNotIn(self.emsega.pk, cuadre.brecha_sat(fecha_inicio=date(2026, 7, 17))['por_cliente'])
        # La factura (03/04) queda fuera de un periodo que empieza después.
        self.assertNotIn(self.panorama.pk, cuadre.brecha_sat(fecha_inicio=date(2026, 4, 4))['por_cliente'])

    def test_filtro_de_clientes(self):
        brecha = cuadre.brecha_sat(cliente_ids=[self.emsega.pk])
        self.assertEqual(list(brecha['por_cliente']), [self.emsega.pk])

    def test_receptor_sin_cliente_o_ambiguo_no_se_adivina(self):
        Cliente.objects.create(
            nombre='Panorama duplicado', pais=self.panorama.pais, rfc=Cliente.RFC_GENERICO_EXTRANJERO,
            residencia_fiscal='USA', numero_registro_fiscal='834911224',
        )
        self.emsega.rfc = 'OTR010101AAA'
        self.emsega.save()
        brecha = cuadre.brecha_sat()
        self.assertEqual(brecha['por_cliente'], {})
        self.assertEqual(brecha['sin_cliente']['total'], 2)
        self.assertEqual(brecha['rfcs_sin_cliente'], 2)


class CompletarDesdeSATTests(_Datos, _Base):
    def setUp(self):
        super().setUp()
        self._clientes()

    def test_al_descargar_adjunta_el_xml_a_documentos_del_sistema(self):
        doc = self._documento(UUID_INGRESO, self.panorama)
        self._descargar()
        doc.refresh_from_db()
        self.assertTrue(doc.archivo_xml)
        with doc.archivo_xml.open('rb') as fh:
            self.assertIn(UUID_INGRESO.encode(), fh.read())

    def test_adjuntar_en_seco_no_guarda_y_nunca_reemplaza(self):
        self._descargar()
        doc = self._documento(UUID_INGRESO, self.panorama)
        self.assertEqual(cuadre.adjuntar_xml_sat(dry_run=True)['adjuntados'], 1)
        doc.refresh_from_db()
        self.assertFalse(doc.archivo_xml)
        cuadre.adjuntar_xml_sat()
        doc.refresh_from_db()
        nombre = doc.archivo_xml.name
        self.assertEqual(cuadre.adjuntar_xml_sat()['sin_xml'], 0)
        doc.refresh_from_db()
        self.assertEqual(doc.archivo_xml.name, nombre)

    def test_backfill_de_rep_usa_el_xml_del_sat(self):
        self._descargar()
        rep = self._documento(
            UUID_REP, self.emsega, tipo=DocumentoCFDI.TipoDocumento.PAGO,
            subtipo=DocumentoCFDI.SubtipoDocumento.RECIBO_PAGO, monto=Money('0', 'MXN'),
        )
        salida = StringIO()
        call_command('backfill_cfdi_detalle_reps', stdout=salida)
        rep.refresh_from_db()
        self.assertIn('1 XML tomados del SAT', salida.getvalue())
        self.assertEqual(rep.detalle_complemento['pagos'][0]['doctos'][0]['imp_pagado'], '162480.00')

    def test_comando_completar(self):
        self._descargar()
        self._documento(UUID_INGRESO, self.panorama)
        salida = StringIO()
        call_command('sat_descarga', 'completar', '--dry-run', stdout=salida)
        self.assertIn('DRY-RUN: 1 documentos sin XML; 1 con XML del SAT', salida.getvalue())


class FiltroIncidenciaTests(_Base):
    def test_incidencia_falta_sat(self):
        filas = [
            {'cliente': 1, 'saldo_por_moneda': {}, 'detalle': {}, 'sat': {'total': 2}},
            {'cliente': 2, 'saldo_por_moneda': {}, 'detalle': {}, 'sat': None},
        ]
        self.assertEqual([f['cliente'] for f in filtrar_filas_conciliacion(filas, incidencia='falta_sat')], [1])
        self.assertEqual([f['cliente'] for f in filtrar_filas_conciliacion(filas, incidencia='any')], [1])


class PantallasTests(_Datos, _AdminBase):
    def setUp(self):
        super().setUp()
        self._clientes()

    def test_conciliacion_sin_descargas_lo_dice(self):
        resp = self.client.get('/es/admin/ventas/cliente/conciliacion/')
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'Todavía no se puede cuadrar contra el SAT')

    def test_conciliacion_muestra_faltantes_y_filtra(self):
        self._descargar()
        resp = self.client.get('/es/admin/ventas/cliente/conciliacion/')
        self.assertContains(resp, 'SAT sin cargar')
        self.assertContains(resp, 'El SAT tiene 2 CFDI emitidos vigentes que no')
        self.assertContains(resp, f'cliente={self.panorama.pk}')
        resp = self.client.get('/es/admin/ventas/cliente/conciliacion/', {'incidencia': 'falta_sat'})
        self.assertEqual(
            {f['cliente'].pk for f in resp.context_data['filas']}, {self.panorama.pk, self.emsega.pk}
        )

    def test_conciliacion_cuadrada(self):
        self._descargar(archivos={'venta.xml': XML_40_INGRESO})
        self._documento(UUID_INGRESO, self.panorama)
        resp = self.client.get('/es/admin/ventas/cliente/conciliacion/')
        self.assertContains(resp, 'Cuadra con el SAT')

    def test_explorar_por_cliente(self):
        self._descargar()

        def total(**params):
            return self.client.get(self.url('centro_explorar'), params).json()

        r = total(cliente=self.panorama.pk)
        self.assertEqual((r['total'], r['cliente']), (1, 'Panorama'))
        self.assertEqual(total(cliente=self.emsega.pk)['total'], 1)
        self.assertEqual(total(cliente=999999)['total'], 0)


class OrdenTotalesConciliacionTests(SimpleTestCase):
    """Totales, clientes sin movimiento y orden de la tabla de conciliación."""

    def setUp(self):
        from types import SimpleNamespace as NS
        self.NS = NS

    def _fila(self, nombre, saldo, facturado, sat=0, docs=1):
        return {
            'cliente': self.NS(nombre=nombre), 'saldo_por_moneda': {'MXN': saldo},
            'detalle': {'facturado': {'MXN': facturado}}, 'total_documentos': docs,
            'pagos_mxn': 0, 'documentos_sin_venta': 0, 'sat': {'total': sat} if sat else None,
        }

    def test_orden_por_saldo_y_sentido_inverso(self):
        from ventas.services.conciliacion_service import ordenar_filas_conciliacion as ordenar
        filas = [self._fila('b', 100, 5), self._fila('A', 900, 1), self._fila('d', -50, 7)]
        nombres = lambda orden: [f['cliente'].nombre for f in ordenar(filas, orden)]
        self.assertEqual(nombres('saldo'), ['A', 'b', 'd'])
        self.assertEqual(nombres('-saldo'), ['d', 'b', 'A'])
        self.assertEqual(nombres(''), ['A', 'b', 'd'])
        self.assertEqual(nombres('inventado'), ['A', 'b', 'd'])
        self.assertEqual(nombres('facturado'), ['d', 'b', 'A'])

    def test_orden_por_faltantes_sat(self):
        from ventas.services.conciliacion_service import ordenar_filas_conciliacion as ordenar
        filas = [self._fila('a', 0, 1, sat=2), self._fila('b', 0, 1, sat=9), self._fila('c', 0, 1)]
        self.assertEqual([f['cliente'].nombre for f in ordenar(filas, 'sat')], ['b', 'a', 'c'])

    def test_cliente_sin_movimiento(self):
        from ventas.services.conciliacion_service import fila_tiene_movimiento as mov
        self.assertFalse(mov(self._fila('c', 0, 0, docs=0)))
        self.assertTrue(mov(self._fila('c', 0, 0, sat=1, docs=0)))
        self.assertTrue(mov(self._fila('c', 10, 0, docs=0)))

    def test_totales_suman_por_moneda(self):
        from ventas.services.conciliacion_service import totales_conciliacion as totales
        t = totales([self._fila('a', 100.5, 10, sat=2), self._fila('b', -20.25, 5, sat=3)])
        self.assertEqual(t['facturado'], {'MXN': 15.0})
        self.assertEqual(t['saldo'], {'MXN': 80.25})
        self.assertEqual((t['sat'], t['clientes']), (5, 2))

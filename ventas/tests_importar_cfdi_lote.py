"""REP que pagan varias facturas y comando ``importar_cfdi_lote``."""
import csv
import tempfile
from decimal import Decimal
from io import StringIO
from pathlib import Path

from django.core.management import call_command
from django.core.management.base import CommandError
from djmoney.money import Money

from ventas.cfdi_parser import classify_subtipo, parse_cfdi
from ventas.models import Anticipo, DocumentoCFDI, PagoVenta, Ventas
from ventas.services.cfdi_import_service import importar_cfdi
from ventas.tests import ReporteCobranzaBaseTest

UUID_F1 = '11111111-AAAA-4AAA-8AAA-000000000001'
UUID_F2 = '11111111-AAAA-4AAA-8AAA-000000000002'
UUID_REP = '22222222-BBBB-4BBB-8BBB-000000000001'
UUID_A1 = '33333333-CCCC-4CCC-8CCC-000000000001'
UUID_A2 = '33333333-CCCC-4CCC-8CCC-000000000002'

FACTURA = """<?xml version="1.0" encoding="UTF-8"?>
<cfdi:Comprobante xmlns:cfdi="http://www.sat.gob.mx/cfd/4"
    xmlns:tfd="http://www.sat.gob.mx/TimbreFiscalDigital"
    Serie="A" Folio="{folio}" Fecha="2026-03-0{dia}T10:00:00" TipoDeComprobante="I"
    Moneda="MXN" SubTotal="{subtotal}"{descuento} Total="{total}" MetodoPago="{metodo}" Exportacion="01">{relacionados}
  <cfdi:Receptor Rfc="XAXX010101000" Nombre="Cliente Lote" UsoCFDI="G01"/>
  <cfdi:Conceptos>
    <cfdi:Concepto ClaveProdServ="50300000" Cantidad="100" ClaveUnidad="H87"
      Descripcion="Mango fresco" ValorUnitario="{unitario}" Importe="{subtotal}"/>
  </cfdi:Conceptos>
  <cfdi:Complemento>
    <tfd:TimbreFiscalDigital UUID="{uuid}" FechaTimbrado="2026-03-0{dia}T10:01:00"/>
  </cfdi:Complemento>
</cfdi:Comprobante>
"""

DOCTO = """
        <pago20:DoctoRelacionado IdDocumento="{uuid}" Serie="A" Folio="{folio}"
          MonedaDR="MXN" NumParcialidad="1" ImpSaldoAnt="{ant}" ImpPagado="{pagado}"
          ImpSaldoInsoluto="{insoluto}"/>"""

REP = """<?xml version="1.0" encoding="UTF-8"?>
<cfdi:Comprobante xmlns:cfdi="http://www.sat.gob.mx/cfd/4"
    xmlns:tfd="http://www.sat.gob.mx/TimbreFiscalDigital"
    xmlns:pago20="http://www.sat.gob.mx/Pagos20"
    Serie="A" Folio="900" Fecha="2026-03-10T10:00:00" TipoDeComprobante="P"
    Moneda="XXX" SubTotal="0" Total="0" Exportacion="01">
  <cfdi:Receptor Rfc="XAXX010101000" Nombre="Cliente Lote"/>
  <cfdi:Conceptos>
    <cfdi:Concepto ClaveProdServ="84111506" Cantidad="1" ClaveUnidad="ACT"
      Descripcion="Pago" ValorUnitario="0" Importe="0"/>
  </cfdi:Conceptos>
  <cfdi:Complemento>
    <pago20:Pagos Version="2.0">
      <pago20:Pago FechaPago="2026-03-10T12:00:00" FormaDePagoP="03"
          MonedaP="MXN" TipoCambioP="1" Monto="{monto}">{doctos}
      </pago20:Pago>
    </pago20:Pagos>
    <tfd:TimbreFiscalDigital UUID="{uuid}" FechaTimbrado="2026-03-10T10:01:00"/>
  </cfdi:Complemento>
</cfdi:Comprobante>
"""


ANTICIPO = """<?xml version="1.0" encoding="UTF-8"?>
<cfdi:Comprobante xmlns:cfdi="http://www.sat.gob.mx/cfd/4"
    xmlns:tfd="http://www.sat.gob.mx/TimbreFiscalDigital"
    Serie="B" Folio="{folio}" Fecha="2026-02-1{dia}T10:00:00" TipoDeComprobante="I"
    Moneda="MXN" SubTotal="{total}" Total="{total}" MetodoPago="PUE" Exportacion="01">
  <cfdi:Receptor Rfc="XAXX010101000" Nombre="Cliente Lote" UsoCFDI="G01"/>
  <cfdi:Conceptos>
    <cfdi:Concepto ClaveProdServ="84111506" Cantidad="1" ClaveUnidad="ACT"
      Descripcion="{descripcion}" ValorUnitario="{total}" Importe="{total}"/>
  </cfdi:Conceptos>
  <cfdi:Complemento>
    <tfd:TimbreFiscalDigital UUID="{uuid}" FechaTimbrado="2026-02-1{dia}T10:01:00"/>
  </cfdi:Complemento>
</cfdi:Comprobante>
"""


NOTA = """<?xml version="1.0" encoding="UTF-8"?>
<cfdi:Comprobante xmlns:cfdi="http://www.sat.gob.mx/cfd/4"
    xmlns:tfd="http://www.sat.gob.mx/TimbreFiscalDigital"
    Serie="B" Folio="{folio}" Fecha="2026-03-05T10:00:00" TipoDeComprobante="E"
    Moneda="MXN" SubTotal="{total}" Total="{total}" MetodoPago="PUE" Exportacion="01">
  <cfdi:CfdiRelacionados TipoRelacion="{relacion}"><cfdi:CfdiRelacionado UUID="{relacionado}"/></cfdi:CfdiRelacionados>
  <cfdi:Receptor Rfc="XAXX010101000" Nombre="Cliente Lote" UsoCFDI="G01"/>
  <cfdi:Conceptos>
    <cfdi:Concepto ClaveProdServ="84111506" Cantidad="1" ClaveUnidad="ACT"
      Descripcion="Aplicación de anticipo" ValorUnitario="{total}" Importe="{total}"/>
  </cfdi:Conceptos>
  <cfdi:Complemento>
    <tfd:TimbreFiscalDigital UUID="{uuid}" FechaTimbrado="2026-03-05T10:01:00"/>
  </cfdi:Complemento>
</cfdi:Comprobante>
"""


def factura_xml(uuid, folio, total, dia=1, descuento='0', anticipos=(), metodo='PPD'):
    """Factura de mango; con ``anticipos`` aplica el anticipo por descuento (relación 07)."""
    subtotal = Decimal(total) + Decimal(descuento)
    relacionados = ''
    if anticipos:
        relacionados = (
            '\n  <cfdi:CfdiRelacionados TipoRelacion="07">'
            + ''.join(f'<cfdi:CfdiRelacionado UUID="{u}"/>' for u in anticipos)
            + '</cfdi:CfdiRelacionados>'
        )
    return FACTURA.format(
        uuid=uuid, folio=folio, total=total, dia=dia, subtotal=subtotal, metodo=metodo,
        descuento=f' Descuento="{descuento}"' if Decimal(descuento) else '',
        relacionados=relacionados,
        unitario=(subtotal / 100).quantize(Decimal('0.01')),
    )


def anticipo_xml(uuid, folio, total, dia=1, descripcion='Anticipo del bien o servicio'):
    return ANTICIPO.format(uuid=uuid, folio=folio, total=total, dia=dia, descripcion=descripcion)


def rep_xml(doctos, uuid=UUID_REP):
    cuerpo = ''.join(DOCTO.format(**d) for d in doctos)
    monto = sum(Decimal(d['pagado']) for d in doctos)
    return REP.format(doctos=cuerpo, monto=monto, uuid=uuid)


class RepVariasFacturasTest(ReporteCobranzaBaseTest):
    def _venta_con_documento(self, cliente, uuid, monto):
        venta = self._venta_credito(cliente, monto)
        DocumentoCFDI.objects.create(
            cliente=cliente, tipo=DocumentoCFDI.TipoDocumento.INGRESO,
            subtipo=DocumentoCFDI.SubtipoDocumento.VENTA_NACIONAL,
            uuid=uuid, monto=Money(monto, 'MXN'), venta=venta,
        )
        return venta

    def test_crea_un_pago_por_factura_con_el_importe_exacto(self):
        cliente = self._cliente('Cliente REP varias facturas')
        v1 = self._venta_con_documento(cliente, UUID_F1, '1000.00')
        v2 = self._venta_con_documento(cliente, UUID_F2, '500.00')
        parsed = parse_cfdi(rep_xml([
            dict(uuid=UUID_F1, folio=1, ant='1000.00', pagado='1000.00', insoluto='0'),
            dict(uuid=UUID_F2, folio=2, ant='500.00', pagado='200.00', insoluto='300.00'),
        ]).encode())

        pagos, doc, _ = importar_cfdi(parsed, cliente=cliente, cuenta=self.cuenta)

        self.assertEqual(len(pagos), 2)
        self.assertEqual(doc.detalle_complemento['vinculo_pago']['estado'], 'pagos_por_documento')
        v1.refresh_from_db(); v2.refresh_from_db()
        self.assertEqual(Decimal(str(v1.saldo_por_cobrar())), Decimal('0'))
        self.assertEqual(Decimal(str(v2.saldo_por_cobrar())), Decimal('300'))
        self.assertEqual(v1.estado_cobranza, Ventas.EstadoCobranza.PAGADO)
        self.assertTrue(all(p.uuid_rep == UUID_REP for p in pagos))

    def test_no_carga_el_rep_completo_a_una_venta_si_otra_factura_no_tiene_venta(self):
        """Antes el REP completo se topaba al saldo de la única venta resuelta."""
        cliente = self._cliente('Cliente REP con factura sin venta')
        venta = self._venta_con_documento(cliente, UUID_F1, '1000.00')
        DocumentoCFDI.objects.create(
            cliente=cliente, tipo=DocumentoCFDI.TipoDocumento.INGRESO,
            subtipo=DocumentoCFDI.SubtipoDocumento.REMANENTE_ANTICIPO,
            uuid=UUID_F2, monto=Money('500.00', 'MXN'),
        )
        parsed = parse_cfdi(rep_xml([
            dict(uuid=UUID_F1, folio=1, ant='1000.00', pagado='400.00', insoluto='600.00'),
            dict(uuid=UUID_F2, folio=2, ant='500.00', pagado='500.00', insoluto='0'),
        ]).encode())

        pago, doc, _ = importar_cfdi(parsed, cliente=cliente, cuenta=self.cuenta)

        self.assertIsNone(pago)
        self.assertEqual(doc.detalle_complemento['vinculo_pago']['estado'], 'documento_sin_venta')
        self.assertFalse(PagoVenta.objects.filter(venta=venta).exists())

    def test_importe_mayor_al_saldo_queda_en_revision_sin_topar(self):
        cliente = self._cliente('Cliente REP excede saldo')
        v1 = self._venta_con_documento(cliente, UUID_F1, '1000.00')
        self._venta_con_documento(cliente, UUID_F2, '500.00')
        parsed = parse_cfdi(rep_xml([
            dict(uuid=UUID_F1, folio=1, ant='1000.00', pagado='1000.00', insoluto='0'),
            dict(uuid=UUID_F2, folio=2, ant='900.00', pagado='900.00', insoluto='0'),
        ]).encode())

        pago, doc, _ = importar_cfdi(parsed, cliente=cliente, cuenta=self.cuenta)

        self.assertIsNone(pago)
        self.assertEqual(doc.detalle_complemento['vinculo_pago']['estado'], 'monto_excede_saldo')
        self.assertFalse(PagoVenta.objects.filter(venta=v1).exists())


class AplicacionAnticipoTest(ReporteCobranzaBaseTest):
    """Facturas con TipoRelacion 07: la venta aplica el anticipo por descuento."""

    def setUp(self):
        self.cliente = self._cliente('Cliente Anticipo')

    def _anticipo_cfdi(self, uuid, folio, total):
        anticipo, _doc, subtipo = importar_cfdi(
            parse_cfdi(anticipo_xml(uuid, folio, total).encode()),
            cliente=self.cliente, cuenta=self.cuenta,
        )
        self.assertEqual(subtipo, 'remanente_anticipo')
        return anticipo

    def _venta(self, uuid, folio, total, descuento, anticipos):
        return importar_cfdi(
            parse_cfdi(factura_xml(uuid, folio, total, descuento=descuento, anticipos=anticipos).encode()),
            cliente=self.cliente, producto=self.producto, sucursal=self.sucursal, cuenta=self.cuenta,
        )

    def test_relacion_07_es_venta_y_no_anticipo(self):
        parsed = parse_cfdi(factura_xml(UUID_F1, 1, '500.00', descuento='1000.00', anticipos=[UUID_A1]).encode())

        self.assertEqual(classify_subtipo(parsed), 'venta_nacional')
        self.assertEqual(parsed['descuento'], Decimal('1000.00'))

    def test_anticipo_se_reconoce_por_clave_sat_y_texto_largo(self):
        texto = 'Transferencia del 10 de marzo. ' + 'x' * 150 + ' Por el remanente se emite este CFDI por anticipo.'
        parsed = parse_cfdi(anticipo_xml(UUID_A1, 1980, '500.00', descripcion=texto).encode())

        self.assertEqual(classify_subtipo(parsed), 'remanente_anticipo')

    def test_venta_por_el_total_y_consume_el_descuento_del_anticipo(self):
        anticipo = self._anticipo_cfdi(UUID_A1, 10, '1000.00')

        venta, doc, subtipo = self._venta(UUID_F1, 1, '500.00', '1000.00', [UUID_A1])

        self.assertEqual(subtipo, 'venta_nacional')
        self.assertEqual(venta.monto, Money('500.00', 'MXN'))
        self.assertEqual(Decimal(str(venta.saldo_por_cobrar())), Decimal('500'))
        self.assertEqual(venta.anticipo_id, anticipo.pk)
        anticipo.refresh_from_db()
        self.assertEqual(anticipo.saldo_disponible(), 0)
        self.assertEqual(anticipo.estado_anticipo, Anticipo.Estado_anticipo.Aplicado)
        self.assertEqual(doc.detalle_complemento['anticipos_aplicados'],
                         [{'anticipo_id': anticipo.pk, 'uuid': UUID_A1, 'monto': '1000.00'}])
        self.assertFalse(PagoVenta.objects.filter(venta=venta).exists())

    def test_anticipo_compartido_entre_ventas_y_venta_en_cero(self):
        anticipo = self._anticipo_cfdi(UUID_A1, 10, '1000.00')

        self._venta(UUID_F1, 1, '200.00', '600.00', [UUID_A1])
        objeto, doc, _ = self._venta(UUID_F2, 2, '0.00', '400.00', [UUID_A1])

        # Cubierta por completo: no queda venta por cobrar, solo el documento.
        self.assertEqual(objeto, doc)
        self.assertIsNone(doc.venta_id)
        anticipo.refresh_from_db()
        self.assertEqual(anticipo.saldo_disponible(), 0)
        self.assertEqual(Ventas.objects.filter(cliente=self.cliente).count(), 1)

    def test_varios_anticipos_se_consumen_en_orden(self):
        a1 = self._anticipo_cfdi(UUID_A1, 10, '300.00')
        a2 = self._anticipo_cfdi(UUID_A2, 11, '1000.00')

        self._venta(UUID_F1, 1, '100.00', '800.00', [UUID_A1, UUID_A2])

        a1.refresh_from_db(); a2.refresh_from_db()
        self.assertEqual(a1.saldo_disponible(), 0)
        self.assertEqual(a2.saldo_disponible(), 500.0)

    def test_anticipo_faltante_o_insuficiente_no_registra_nada(self):
        self._anticipo_cfdi(UUID_A1, 10, '300.00')

        with self.assertRaisesMessage(ValueError, 'solo tienen 300.00 disponible'):
            self._venta(UUID_F1, 1, '100.00', '800.00', [UUID_A1, UUID_A2])

        self.assertFalse(Ventas.objects.filter(cliente=self.cliente).exists())
        self.assertFalse(DocumentoCFDI.objects.filter(uuid=UUID_F1).exists())
        self.assertEqual(Anticipo.objects.get(uuid_cfdi=UUID_A1).saldo_disponible(), 300.0)


    def test_nota_de_credito_con_relacion_07_consume_el_anticipo_de_la_venta(self):
        """Otra forma del SAT: venta por el total y nota de crédito que aplica el anticipo."""
        anticipo = self._anticipo_cfdi(UUID_A1, 10, '1000.00')
        venta, _, _ = self._venta(UUID_F1, 1, '1500.00', '0', [UUID_A1])
        anticipo.refresh_from_db()
        self.assertEqual(anticipo.saldo_disponible(), 1000.0)

        _, nota, subtipo = importar_cfdi(
            parse_cfdi(NOTA.format(folio=20, total='600.00', relacion='07',
                                   relacionado=UUID_F1, uuid=UUID_F2).encode()),
            cliente=self.cliente,
        )

        self.assertEqual(subtipo, 'nota_credito')
        self.assertEqual(nota.venta_id, venta.pk)
        self.assertEqual(Decimal(str(venta.saldo_por_cobrar())), Decimal('900'))
        anticipo.refresh_from_db()
        self.assertEqual(anticipo.saldo_disponible(), 400.0)

    def test_nota_de_credito_con_relacion_07_sin_anticipo_no_se_registra(self):
        self._venta(UUID_F1, 1, '1500.00', '0', [])

        with self.assertRaisesMessage(ValueError, 'solo tienen 0.00 disponible'):
            importar_cfdi(
                parse_cfdi(NOTA.format(folio=20, total='600.00', relacion='07',
                                       relacionado=UUID_F1, uuid=UUID_F2).encode()),
                cliente=self.cliente,
            )
        self.assertFalse(DocumentoCFDI.objects.filter(uuid=UUID_F2).exists())


class ImportarCfdiLoteTest(ReporteCobranzaBaseTest):
    def setUp(self):
        self.cliente = self._cliente('Cliente Lote')
        self.dir = Path(tempfile.mkdtemp())
        self.indice = self.dir / 'lote.csv'

    def _escribir(self, xmls, ajustes=None):
        carpeta = self.dir / 'xml'
        carpeta.mkdir(exist_ok=True)
        uuids = []
        for i, (uuid, contenido) in enumerate(xmls):
            (carpeta / f'{i}.xml').write_text(contenido, encoding='utf-8')
            uuids.append(uuid)
        columnas_ajuste = ['subtipo', 'relacionados', 'anticipos', 'nota_ajuste']
        with open(self.indice, 'w', newline='', encoding='utf-8') as fh:
            w = csv.writer(fh)
            w.writerow(['uuid', 'cliente_id', 'sucursal_id', 'cuenta_id', 'producto_id'] + columnas_ajuste)
            for uuid in uuids:
                ajuste = (ajustes or {}).get(uuid, {})
                w.writerow([uuid, self.cliente.pk, self.sucursal.pk, self.cuenta.pk, self.producto.pk]
                           + [ajuste.get(c, '') for c in columnas_ajuste])
        return carpeta

    def _lote(self, insoluto_f2='300.00'):
        return self._escribir([
            # El REP va primero en disco: el comando debe ordenarlo al final.
            (UUID_REP, rep_xml([
                dict(uuid=UUID_F1, folio=1, ant='1000.00', pagado='1000.00', insoluto='0'),
                dict(uuid=UUID_F2, folio=2, ant='500.00', pagado='200.00', insoluto=insoluto_f2),
            ])),
            (UUID_F1, factura_xml(UUID_F1, 1, '1000.00', dia=1)),
            (UUID_F2, factura_xml(UUID_F2, 2, '500.00', dia=2)),
        ])

    def _ejecutar(self, carpeta, *args):
        salida = StringIO()
        call_command('importar_cfdi_lote', '--indice', str(self.indice), '--xml', str(carpeta),
                     *args, stdout=salida)
        return salida.getvalue()

    def test_prueba_en_seco_no_guarda(self):
        salida = self._ejecutar(self._lote())

        self.assertIn('Prueba en seco: todo cuadra', salida)
        self.assertFalse(DocumentoCFDI.objects.filter(cliente=self.cliente).exists())

    def test_confirmar_guarda_y_cuadra_con_el_sat(self):
        salida = self._ejecutar(self._lote(), '--confirmar')

        self.assertIn('Lote guardado: 3 CFDI', salida)
        self.assertEqual(PagoVenta.objects.filter(venta__cliente=self.cliente).count(), 2)
        saldo = sum(Decimal(str(v.saldo_por_cobrar())) for v in self.cliente.ventas_set.all())
        self.assertEqual(saldo, Decimal('300'))

    def test_un_centavo_de_diferencia_revierte_todo(self):
        with self.assertRaises(CommandError):
            self._ejecutar(self._lote(insoluto_f2='300.01'), '--confirmar')

        self.assertFalse(DocumentoCFDI.objects.filter(cliente=self.cliente).exists())
        self.assertFalse(Ventas.objects.filter(cliente=self.cliente).exists())

    def test_cfdi_ya_importado_se_omite(self):
        carpeta = self._lote()
        self._ejecutar(carpeta, '--confirmar')

        salida = self._ejecutar(carpeta)

        self.assertIn('ya está en el sistema', salida)
        self.assertEqual(DocumentoCFDI.objects.filter(cliente=self.cliente).count(), 3)

    def test_xml_faltante_detiene_el_lote(self):
        carpeta = self._lote()
        (carpeta / '0.xml').unlink()

        with self.assertRaises(CommandError):
            self._ejecutar(carpeta)

    def test_lote_con_anticipo_venta_relacion_07_y_rep(self):
        carpeta = self._escribir([
            (UUID_REP, rep_xml([dict(uuid=UUID_F1, folio=1, ant='500.00', pagado='500.00', insoluto='0')])),
            (UUID_F1, factura_xml(UUID_F1, 1, '500.00', descuento='1000.00', anticipos=[UUID_A1])),
            (UUID_A1, anticipo_xml(UUID_A1, 10, '1200.00')),
        ])

        salida = self._ejecutar(carpeta, '--confirmar')

        self.assertIn('Anticipo aplicado por facturas con relación 07: 1,000.00', salida)
        self.assertIn('Anticipos disponibles Cliente Lote: 0.00 -> 200.00', salida)
        venta = Ventas.objects.get(cliente=self.cliente)
        self.assertEqual(Decimal(str(venta.saldo_por_cobrar())), Decimal('0'))

    def test_ajuste_relacionados_aplica_la_nota_a_otra_factura(self):
        carpeta = self._escribir([
            (UUID_F1, factura_xml(UUID_F1, 1, '1000.00', dia=1)),
            (UUID_F2, factura_xml(UUID_F2, 2, '500.00', dia=2)),
            (UUID_A2, NOTA.format(folio=20, total='100.00', relacion='01',
                                  relacionado=UUID_F1, uuid=UUID_A2)),
        ], ajustes={UUID_A2: {'relacionados': UUID_F2, 'nota_ajuste': 'El REP la refleja en F2.'}})

        self._ejecutar(carpeta, '--confirmar')

        nota = DocumentoCFDI.objects.get(uuid=UUID_A2)
        self.assertEqual(nota.venta_id, DocumentoCFDI.objects.get(uuid=UUID_F2).venta_id)
        ajuste = nota.detalle_complemento['ajuste_manual']
        self.assertEqual(ajuste['relacionados_xml'], [UUID_F1])
        self.assertEqual(ajuste['nota'], 'El REP la refleja en F2.')

    def test_ajuste_anticipos_para_nota_de_credito_relacion_07(self):
        carpeta = self._escribir([
            (UUID_A1, anticipo_xml(UUID_A1, 10, '1000.00')),
            (UUID_F1, factura_xml(UUID_F1, 1, '1500.00', dia=1)),
            (UUID_F2, NOTA.format(folio=20, total='600.00', relacion='07',
                                  relacionado=UUID_F1, uuid=UUID_F2)),
        ], ajustes={UUID_F2: {'anticipos': UUID_A1, 'nota_ajuste': 'Aplica el remanente A1.'}})

        salida = self._ejecutar(carpeta, '--confirmar')

        self.assertIn('Anticipos disponibles Cliente Lote: 0.00 -> 400.00', salida)
        venta = Ventas.objects.get(cliente=self.cliente)
        self.assertEqual(Decimal(str(venta.saldo_por_cobrar())), Decimal('900'))

    def test_ajuste_sin_nota_detiene_el_lote(self):
        carpeta = self._escribir(
            [(UUID_F1, factura_xml(UUID_F1, 1, '1000.00'))],
            ajustes={UUID_F1: {'subtipo': 'venta_nacional'}},
        )

        with self.assertRaisesMessage(CommandError, 'requieren nota_ajuste'):
            self._ejecutar(carpeta)

"""Cuadre automático: carga a la conciliación lo que el SAT tiene y el sistema no.

Escenario: en el SAT hay una venta de contado a Panorama (extranjero, por
NumRegIdTrib), un REP de Emsega del periodo y la factura que ese REP paga,
emitida antes de la fecha de corte. Nada está en el sistema.
"""
from datetime import date, timedelta
from unittest import mock

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.urls import reverse
from django.utils import timezone
from djmoney.money import Money

from catalogo.models import Estado, Pais, Producto, Sucursal
from gastos.models import Banco, Cuenta
from ventas.models import (
    CFDIDescargadoSAT, Cliente, DocumentoCFDI, EjecucionCuadreSAT, PagoVenta, PaqueteDescargaSAT,
    SolicitudDescargaSAT, Ventas,
)
from ventas.services import cuadre_importacion_service as importacion
from ventas.services import sat_descarga_service as sat
from ventas.tests_centro_sat import _AdminBase, _Base
from ventas.tests_cfdi_parser import XML_40_INGRESO, XML_RECIBO_PAGO_20
from ventas.tests_sat_descarga import SATFalso, _zip
from app.tests.otp_helpers import login_verificado

UUID_VENTA = '11111111-1111-1111-1111-111111111111'
UUID_REP = '10BEF933-60EF-45B5-AB78-40C7D9A6246D'
UUID_FACTURA = '28C06FD3-D87D-45C5-8C4D-D4927FCD3A64'
CORTE = date(2026, 1, 1)

FACTURA_EMSEGA = """<?xml version="1.0" encoding="UTF-8"?>
<cfdi:Comprobante xmlns:cfdi="http://www.sat.gob.mx/cfd/4"
    xmlns:tfd="http://www.sat.gob.mx/TimbreFiscalDigital"
    Serie="B" Folio="2318" Fecha="2025-12-20T10:00:00" TipoDeComprobante="I"
    Moneda="MXN" SubTotal="162480.00" Total="162480.00" MetodoPago="PPD" Exportacion="01">
  <cfdi:Receptor Rfc="EMA220607QL9" Nombre="EMSEGA MARKET" UsoCFDI="G01"/>
  <cfdi:Conceptos>
    <cfdi:Concepto ClaveProdServ="01010101" Cantidad="1000" ClaveUnidad="KGM"
      Descripcion="Mango Manila" ValorUnitario="162.48" Importe="162480.00"/>
  </cfdi:Conceptos>
  <cfdi:Complemento>
    <tfd:TimbreFiscalDigital UUID="28C06FD3-D87D-45C5-8C4D-D4927FCD3A64" FechaTimbrado="2025-12-20T10:01:00"/>
  </cfdi:Complemento>
</cfdi:Comprobante>
"""


class _Escenario:
    def _preparar(self):
        pais = Pais.objects.create(siglas='CQI', nombre='Cuadre Imp', moneda='MXN')
        estado = Estado.objects.create(id='CQI_E', nombre='Cuadre Estado', pais=pais)
        self.sucursal = Sucursal.objects.create(nombre='Cuadre Sucursal', id_estado=estado)
        self.otra_sucursal = Sucursal.objects.create(nombre='Cuadre Otra', id_estado=estado)
        banco = Banco.objects.create(nombre='Banco Cuadre')
        self.cuenta = Cuenta.objects.create(id_banco=banco, id_sucursal=self.sucursal, numero_cuenta='CQ-1')
        self.producto = Producto.objects.create(nombre='Mango', variedad='Manila', disponible=True)
        self.panorama = Cliente.objects.create(
            nombre='Panorama', pais=pais, rfc=Cliente.RFC_GENERICO_EXTRANJERO,
            residencia_fiscal='CAN', numero_registro_fiscal='834911224',
        )
        self.emsega = Cliente.objects.create(nombre='Emsega', pais=pais, rfc='EMA220607QL9')
        s = self._solicitud_aceptada(estado=SolicitudDescargaSAT.Estado.DESCARGADA,
                                     fecha_inicio=date(2025, 12, 1), fecha_fin=date(2026, 7, 31))
        p = PaqueteDescargaSAT.objects.create(solicitud=s, id_paquete='P1')
        sat.descargar_paquete(p, SATFalso(paquetes={'P1': _zip({
            'venta.xml': XML_40_INGRESO, 'rep.xml': XML_RECIBO_PAGO_20, 'factura.xml': FACTURA_EMSEGA,
        })}))

    def _valores(self, **cambios):
        valores = {
            str(self.panorama.pk): {'sucursal': self.sucursal.pk, 'cuentas': {'MXN': self.cuenta.pk}},
            str(self.emsega.pk): {'sucursal': self.sucursal.pk, 'cuentas': {'MXN': self.cuenta.pk}},
        }
        for pk, datos in cambios.items():
            valores[str(pk)].update(datos)
        return valores

    def _correr(self, modo=EjecucionCuadreSAT.Modo.SIMULAR, **parametros):
        parametros.setdefault('clientes', self._valores())
        ejecucion = EjecucionCuadreSAT.objects.create(modo=modo, fecha_inicio=CORTE, parametros=parametros)
        return importacion.ejecutar(ejecucion.pk)

    @staticmethod
    def _motivos(ejecucion):
        return {f['uuid']: f['motivo_clave'] for f in ejecucion.resultado['revision']}


class PlanTests(_Escenario, _Base):
    def setUp(self):
        super().setUp()
        self._preparar()

    def test_entran_los_relacionados_anteriores_al_corte(self):
        plan = importacion.planear(CORTE)
        self.assertEqual([f['uuid'] for f in plan], [UUID_FACTURA, UUID_VENTA, UUID_REP])
        por_uuid = {f['uuid']: f for f in plan}
        self.assertTrue(por_uuid[UUID_FACTURA]['por_cierre'])  # 2025: solo por el REP
        self.assertFalse(por_uuid[UUID_REP]['por_cierre'])
        self.assertEqual(por_uuid[UUID_VENTA]['cliente_id'], self.panorama.pk)

    def test_filtro_de_clientes(self):
        plan = importacion.planear(CORTE, None, [self.panorama.pk])
        self.assertEqual([f['uuid'] for f in plan], [UUID_VENTA])

    def test_sugerencias_salen_del_historial_o_de_lo_general(self):
        Ventas.objects.create(
            cliente=self.emsega, sucursal_id=self.otra_sucursal, cuenta=self.cuenta, monto=Money('1', 'MXN'),
            moneda_venta='MXN', modalidad_pago='Contado', cantidad=1, fecha_salida_manifiesto=date(2026, 2, 1), producto=self.producto,
        )
        sugerido = importacion.sugerencias([self.emsega.pk, self.panorama.pk])
        self.assertEqual(sugerido[self.emsega.pk]['sucursal'], self.otra_sucursal.pk)
        self.assertEqual(sugerido[self.emsega.pk]['sucursal_origen'], 'historial')
        self.assertEqual(sugerido[self.emsega.pk]['cuentas']['MXN'], self.cuenta.pk)
        self.assertEqual(sugerido[self.panorama.pk]['sucursal_origen'], 'general')


class EjecucionTests(_Escenario, _Base):
    def setUp(self):
        super().setUp()
        self._preparar()

    def test_simulacion_no_guarda_nada(self):
        ejecucion = self._correr()
        self.assertEqual(ejecucion.estado, EjecucionCuadreSAT.Estado.TERMINADA, ejecucion.mensaje)
        resumen = ejecucion.resultado['resumen']
        self.assertEqual((resumen['importados'], resumen['revision']), (3, 0), ejecucion.resultado['revision'])
        self.assertEqual(resumen['por_cierre'], 1)
        self.assertFalse(DocumentoCFDI.objects.exists())
        self.assertFalse(Ventas.objects.exists())
        self.assertFalse(PagoVenta.objects.exists())

    def test_aplicar_carga_con_xml_y_el_rep_cuadra(self):
        ejecucion = self._correr(EjecucionCuadreSAT.Modo.APLICAR)
        self.assertEqual(ejecucion.resultado['resumen']['importados'], 3, ejecucion.resultado['revision'])
        factura = DocumentoCFDI.objects.get(uuid__iexact=UUID_FACTURA)
        self.assertTrue(factura.archivo_xml)
        self.assertEqual(factura.venta.sucursal_id, self.sucursal)
        self.assertEqual(factura.venta.saldo_por_cobrar(), 0)  # el REP la saldó
        self.assertTrue(PagoVenta.objects.filter(uuid_rep__iexact=UUID_REP).exists())
        self.assertEqual(ejecucion.procesados, 3)
        self.assertEqual(importacion.planear(CORTE), [])
        # Volver a correr no duplica.
        otra = self._correr(EjecucionCuadreSAT.Modo.APLICAR)
        self.assertEqual(otra.resultado['resumen']['plan'], 0)

    def test_lo_que_falta_va_a_revision_y_arrastra_lo_que_depende(self):
        ejecucion = self._correr(clientes=self._valores(**{
            str(self.panorama.pk): {'cuentas': {}},           # contado sin cuenta
            str(self.emsega.pk): {'sucursal': None},          # factura sin sucursal
        }))
        self.assertEqual(self._motivos(ejecucion), {
            UUID_VENTA: 'sin_cuenta', UUID_FACTURA: 'sin_sucursal', UUID_REP: 'depende',
        })
        rep = next(f for f in ejecucion.resultado['revision'] if f['uuid'] == UUID_REP)
        self.assertIn('B2318', rep['detalle'])  # señala la causa, no el síntoma

    def test_posible_duplicado_de_una_venta_capturada_a_mano(self):
        manual = Ventas.objects.create(
            cliente=self.panorama, sucursal_id=self.sucursal, cuenta=self.cuenta,
            monto=Money('13125.00', 'MXN'), moneda_venta='MXN', modalidad_pago='Contado', cantidad=1, fecha_salida_manifiesto=date(2026, 2, 1), producto=self.producto,
        )
        ejecucion = self._correr()
        self.assertEqual(self._motivos(ejecucion)[UUID_VENTA], 'posible_duplicado')
        self.assertIn(f'#{manual.pk}', ejecucion.resultado['revision'][0]['detalle'])

    def test_receptor_sin_cliente(self):
        self.emsega.rfc = 'OTRO010101AAA'
        self.emsega.save(update_fields=['rfc'])
        ejecucion = self._correr(clientes=self._valores())
        self.assertEqual(self._motivos(ejecucion)[UUID_REP], 'sin_cliente')
        self.assertEqual(self._motivos(ejecucion)[UUID_FACTURA], 'sin_cliente')

    def test_rep_con_saldo_distinto_al_del_sat_se_revierte_solo(self):
        with mock.patch.object(Ventas, 'saldo_por_cobrar', return_value=1):
            ejecucion = self._correr(EjecucionCuadreSAT.Modo.APLICAR)
        self.assertEqual(self._motivos(ejecucion), {UUID_REP: 'rep_no_cuadra'})
        self.assertFalse(DocumentoCFDI.objects.filter(uuid__iexact=UUID_REP).exists())
        self.assertTrue(DocumentoCFDI.objects.filter(uuid__iexact=UUID_FACTURA).exists())

    def test_indice_csv_manda_sobre_los_valores_del_cliente(self):
        indice = importacion.leer_indice(
            f'﻿uuid,sucursal_id,folio\n{UUID_FACTURA.lower()},{self.otra_sucursal.pk},B2318\n')
        self.assertEqual(indice, {UUID_FACTURA: {'uuid': UUID_FACTURA.lower(), 'sucursal_id': str(self.otra_sucursal.pk)}})
        self._correr(EjecucionCuadreSAT.Modo.APLICAR, indice=indice)
        self.assertEqual(DocumentoCFDI.objects.get(uuid__iexact=UUID_FACTURA).venta.sucursal_id, self.otra_sucursal)
        self.assertEqual(DocumentoCFDI.objects.get(uuid__iexact=UUID_VENTA).venta.sucursal_id, self.sucursal)

    def test_indice_sin_columna_uuid(self):
        with self.assertRaises(ValueError):
            importacion.leer_indice('folio\nB1\n')

    def test_excluidos_a_mano(self):
        ejecucion = self._correr(excluir=[UUID_VENTA])
        self.assertEqual([f['uuid'] for f in ejecucion.resultado['omitidos']], [UUID_VENTA])

    def test_corridas_sin_avance_se_marcan_interrumpidas(self):
        vieja = EjecucionCuadreSAT.objects.create(estado=EjecucionCuadreSAT.Estado.EN_PROCESO)
        EjecucionCuadreSAT.objects.filter(pk=vieja.pk).update(actualizado_en=timezone.now() - timedelta(hours=2))
        self.assertEqual(importacion.marcar_interrumpidas(), 1)
        vieja.refresh_from_db()
        self.assertEqual(vieja.estado, EjecucionCuadreSAT.Estado.ERROR)


class PantallasCuadreTests(_Escenario, _AdminBase):
    def setUp(self):
        super().setUp()
        self._preparar()
        self.preparar_url = reverse('admin:ventas_cliente_cuadre_sat')

    def _simular(self):
        datos = {'fecha_inicio': '2026-01-01'}
        for c in (self.panorama, self.emsega):
            datos.update({f'incluir_{c.pk}': '1', f'sucursal_{c.pk}': self.sucursal.pk,
                          f'cuenta_{c.pk}_MXN': self.cuenta.pk})
        with self.captureOnCommitCallbacks(execute=True):
            r = self.client.post(self.preparar_url, datos)
        self.assertEqual(r.status_code, 302)
        return EjecucionCuadreSAT.objects.latest('pk')

    def test_conciliacion_ofrece_cuadrar(self):
        r = self.client.get(reverse('admin:ventas_cliente_conciliacion'))
        self.assertContains(r, 'Cuadrar con el SAT')
        self.assertContains(r, 'Cuadrar este cliente')

    def test_preparar_muestra_clientes_y_relacionados(self):
        r = self.client.get(self.preparar_url)
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, 'Panorama')
        self.assertContains(r, 'Emsega')
        self.assertEqual(r.context['total'], 3)
        self.assertEqual(r.context['por_cierre'], 1)
        self.assertEqual(r.context['fecha_inicio'], '2026-01-01')

    def test_simular_y_aplicar(self):
        simulacion = self._simular()
        self.assertEqual(simulacion.estado, EjecucionCuadreSAT.Estado.TERMINADA, simulacion.mensaje)
        url = reverse('admin:ventas_cliente_cuadre_sat_ejecucion', args=[simulacion.pk])
        r = self.client.get(url)
        self.assertContains(r, 'Aplicar: importar 3 CFDI')
        self.assertFalse(DocumentoCFDI.objects.exists())
        estado = self.client.get(reverse('admin:ventas_cliente_cuadre_sat_estado', args=[simulacion.pk])).json()
        self.assertFalse(estado['en_curso'])

        with self.captureOnCommitCallbacks(execute=True):
            r = self.client.post(url)
        aplicacion = EjecucionCuadreSAT.objects.latest('pk')
        self.assertRedirects(r, reverse('admin:ventas_cliente_cuadre_sat_ejecucion', args=[aplicacion.pk]))
        self.assertEqual(aplicacion.origen, simulacion)
        self.assertEqual(DocumentoCFDI.objects.count(), 3)
        # Una simulación se aplica una sola vez.
        self.client.post(url)
        self.assertEqual(EjecucionCuadreSAT.objects.filter(modo='aplicar').count(), 1)

        csv = self.client.get(reverse('admin:ventas_cliente_cuadre_sat_ejecucion', args=[aplicacion.pk]),
                              {'formato': 'csv'})
        self.assertIn(UUID_REP, csv.content.decode('utf-8'))

    def test_aplicar_exige_permisos_de_alta(self):
        simulacion = self._simular()
        limitado = get_user_model().objects.create_user('lector', 'l@example.com', 'x', is_staff=True)
        limitado.user_permissions.add(*Permission.objects.filter(
            codename__in=['view_cliente', 'view_solicituddescargasat']))
        login_verificado(self.client, limitado)
        url = reverse('admin:ventas_cliente_cuadre_sat_ejecucion', args=[simulacion.pk])
        self.assertNotContains(self.client.get(url), 'Aplicar: importar')
        self.assertEqual(self.client.post(url).status_code, 403)
        self.assertFalse(EjecucionCuadreSAT.objects.filter(modo='aplicar').exists())

    def test_sin_permiso_del_centro_sat_no_entra(self):
        limitado = get_user_model().objects.create_user('ventas', 'v@example.com', 'x', is_staff=True)
        limitado.user_permissions.add(Permission.objects.get(codename='view_cliente'))
        login_verificado(self.client, limitado)
        self.assertEqual(self.client.get(self.preparar_url).status_code, 403)

    def test_sin_clientes_elegidos_no_simula(self):
        r = self.client.post(self.preparar_url, {'fecha_inicio': '2026-01-01'})
        self.assertEqual(r.status_code, 302)
        self.assertFalse(EjecucionCuadreSAT.objects.exists())
